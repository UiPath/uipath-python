import asyncio
import json
import mimetypes
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Union

from tenacity import retry_if_exception
from typing_extensions import Unpack
from uipath.core.tracing import traced

from ..common._base_service import BaseService
from ..common._config import UiPathApiConfig
from ..common._execution_context import UiPathExecutionContext
from ..common._folder_context import FolderContext, header_folder
from ..common._job_context import header_job_key
from ..common._models import Endpoint, RequestSpec
from ..common.retry import is_retryable_unless_read_timeout
from ..errors import (
    DocumentsProblem,
    EnrichedException,
    FolderNotFoundException,
    OperationFailedException,
    OperationNotCompleteException,
    SummarizationNotEnabledError,
    SummarizationTimeoutError,
)
from ..orchestrator._folder_service import FolderService
from .summarization import (
    SummarizationRun,
    SummarizeArguments,
    Summary,
    SummaryCitation,
    SummaryFormat,
    UploadedDocument,
)

# Every Documents API route but /openapi.json needs it; a missing or unknown
# version is refused with `api-version-invalid`.
DOCUMENTS_API_VERSION = "1.0"
_API_VERSION = {"api-version": DOCUMENTS_API_VERSION}

CAPABILITY_DISABLED = "capability-disabled-for-tenant"
SUMMARIZE_CAPABILITY = "Summarize"

DEFAULT_TIMEOUT = 600.0
DEFAULT_POLL_INTERVAL = 5.0

_RUN_NAME = "Summarize run"

# Refusals that come before the API takes a run, so sending the request again
# cannot start a second one. A 5xx may come after the run was accepted.
_START_RETRYABLE_STATUS_CODES = frozenset({408, 429})


def _is_retryable_start_error(exception: BaseException) -> bool:
    """Retry a request that starts a run only when the API cannot have taken it.

    A read timeout, or a 502, 503, 504, or 524 from a gateway, can follow a run
    the API accepted; sending the request again would start a second run.
    """
    if isinstance(exception, EnrichedException):
        return exception.status_code in _START_RETRYABLE_STATUS_CODES
    return is_retryable_unless_read_timeout(exception)


# The retries of `BaseService.request`, narrowed to the failures above.
_request_starting_a_run = BaseService.request.retry_with(  # type: ignore[attr-defined]
    retry=retry_if_exception(_is_retryable_start_error)
)
_request_starting_a_run_async = BaseService.request_async.retry_with(  # type: ignore[attr-defined]
    retry=retry_if_exception(_is_retryable_start_error)
)


def _documents_url(path: str) -> Endpoint:
    return Endpoint(f"/documents_/{path}")


def _run_url(run_id: str) -> Endpoint:
    # The route only takes a GUID; checking it here also keeps a run id from
    # changing the path.
    try:
        canonical = str(uuid.UUID(str(run_id)))
    except ValueError:
        raise ValueError(f"Invalid run id: {run_id!r}") from None
    return _documents_url(f"runs/{canonical}")


def _schema_object(
    output_schema: Union[str, Mapping[str, Any], None],
) -> Optional[Dict[str, Any]]:
    if output_schema is None:
        return None
    if isinstance(output_schema, str):
        try:
            parsed = json.loads(output_schema)
        except ValueError as e:
            raise ValueError("output_schema is not valid JSON.") from e
    else:
        parsed = dict(output_schema)
    if not isinstance(parsed, dict):
        raise ValueError("output_schema must be a JSON object.")
    return parsed


def _check_start_arguments(
    source_path: Optional[str],
    document_id: Optional[str],
    attachment_id: Optional[Union[str, uuid.UUID]],
    output_format: SummaryFormat,
    output_schema: Union[str, Mapping[str, Any], None],
) -> None:
    given = [x for x in (source_path, document_id, attachment_id) if x is not None]
    if len(given) != 1:
        raise ValueError(
            "Provide exactly one of source_path, document_id, or attachment_id."
        )
    if output_schema is not None and output_format != SummaryFormat.JSON:
        raise ValueError("output_schema needs output_format=SummaryFormat.JSON.")


def _not_enabled(error: EnrichedException) -> Optional[SummarizationNotEnabledError]:
    """Read a refusal to start a run as Summarize being off for the tenant.

    The Documents API answers 403 `capability-disabled-for-tenant` when the
    feature behind a capability is off; `GET /runs` never does.
    """
    problem = DocumentsProblem.from_exception(error)
    if problem is not None and problem.code == CAPABILITY_DISABLED:
        return SummarizationNotEnabledError(problem.detail)
    return None


def _to_summary(run: SummarizationRun) -> Summary:
    """Map a succeeded Summarize run's inline `Result` onto a `Summary`.

    The result holds the summary as `Summary`, its `MimeType`, and
    `Citations`: markers in number order, then JSON Pointers in the summary's
    order, as the API sorts them.
    """
    if run.capability is not None and run.capability != SUMMARIZE_CAPABILITY:
        raise ValueError(
            f"Run '{run.run_id}' is a {run.capability} run, not a Summarize run."
        )
    body = run.result if isinstance(run.result, dict) else {}
    raw = body.get("Citations")
    citations = (
        [SummaryCitation.model_validate(item) for item in raw if isinstance(item, dict)]
        if isinstance(raw, list)
        else []
    )
    mime_type = body.get("MimeType")
    return Summary(
        run_id=run.run_id,
        status=run.status,
        mime_type=mime_type if isinstance(mime_type, str) else None,
        summary=body.get("Summary"),
        citations=citations,
    )


def _require_successful(run: SummarizationRun, operation_name: str = _RUN_NAME) -> None:
    if run.is_successful:
        return
    if run.is_finished:
        raise OperationFailedException(
            operation_id=run.run_id,
            status=run.status,
            error=run.failure_reason or "The Documents API gave no reason.",
            operation_name=operation_name,
        )
    raise OperationNotCompleteException(
        operation_id=run.run_id, status=run.status, operation_name=operation_name
    )


class SummarizationService(FolderContext, BaseService):
    """Service for summarizing documents with UiPath Summarize.

    Summarize writes a summary of a document from a prompt, citing every claim
    with the pages and regions it comes from. A summary is Markdown, HTML, or
    text with `[n]` markers, or JSON (optionally following a JSON Schema) that
    cites each field by its JSON Pointer.

    Runs go through the UiPath Documents API (`documents_`) in an
    Orchestrator folder, or, when no folder is given or set in the
    environment, in the signed-in user's Personal Workspace. A robot or an
    app has no Personal Workspace, so it must name a folder. Give a local
    file and the service uploads it first, or give a document you uploaded
    with `upload`, or an Orchestrator attachment. Every call to `start` or `summarize` starts a new run. A run
    keeps going on the server after the SDK stops waiting for it, so read a
    run that is still running with `wait` or `retrieve_result`, never by
    starting it again.

    Summarize has to be turned on for the tenant; when it is not, starting a
    run raises `SummarizationNotEnabledError`. Other refusals raise
    `EnrichedException`; read the API's code, retry hint, and pointer from it
    with `DocumentsProblem.from_exception`.

    !!! warning "Preview"
        Summarize is in preview, and this service may change.
    """

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: FolderService,
        polling_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        self._folders_service = folders_service
        self.polling_interval = polling_interval
        super().__init__(config=config, execution_context=execution_context)

    # --- Folder ---

    @staticmethod
    def _check_folder_arguments(
        folder_key: Optional[str], folder_path: Optional[str]
    ) -> None:
        if folder_key is not None and folder_path is not None:
            raise ValueError("Provide folder_key or folder_path, not both.")

    def _resolve_folder_key(
        self, folder_key: Optional[str], folder_path: Optional[str]
    ) -> Optional[str]:
        self._check_folder_arguments(folder_key, folder_path)
        if folder_key is None:
            if folder_path is not None:
                folder_key = self._folders_service.retrieve_key(folder_path=folder_path)
            elif self._folder_key is not None:
                folder_key = self._folder_key
            elif self._folder_path is not None:
                folder_path = self._folder_path
                folder_key = self._folders_service.retrieve_key(folder_path=folder_path)
        return self._known_folder_key(folder_key, folder_path)

    async def _resolve_folder_key_async(
        self, folder_key: Optional[str], folder_path: Optional[str]
    ) -> Optional[str]:
        self._check_folder_arguments(folder_key, folder_path)
        if folder_key is None:
            if folder_path is not None:
                folder_key = await self._folders_service.retrieve_key_async(
                    folder_path=folder_path
                )
            elif self._folder_key is not None:
                folder_key = self._folder_key
            elif self._folder_path is not None:
                folder_path = self._folder_path
                folder_key = await self._folders_service.retrieve_key_async(
                    folder_path=folder_path
                )
        return self._known_folder_key(folder_key, folder_path)

    @staticmethod
    def _known_folder_key(
        folder_key: Optional[str], folder_path: Optional[str]
    ) -> Optional[str]:
        # No folder at all is fine: the API then uses the signed-in user's
        # Personal Workspace. A folder path that resolves to nothing is not.
        if folder_key:
            return folder_key
        if folder_path is not None:
            raise FolderNotFoundException(folder_path)
        return None

    @staticmethod
    def _headers(folder_key: Optional[str]) -> Dict[str, str]:
        return {**header_folder(folder_key, None), **header_job_key()}

    # --- Request specs ---

    def _summarize_spec(
        self,
        *,
        folder_key: Optional[str],
        document_id: Optional[str],
        attachment_id: Optional[str],
        prompt: str,
        output_format: SummaryFormat,
        output_schema: Optional[Dict[str, Any]],
        page_range: Optional[str],
    ) -> RequestSpec:
        document: Dict[str, Any] = (
            {"DocumentId": document_id}
            if document_id is not None
            else {"AttachmentId": attachment_id}
        )
        if page_range is not None:
            document["PageRange"] = page_range
        config: Dict[str, Any] = {
            "Prompt": prompt,
            "Format": SummaryFormat(output_format).value,
        }
        if output_schema is not None:
            config["OutputSchema"] = output_schema
        return self._start_spec(
            "summarize", {"Document": document, "Config": config}, folder_key
        )

    def _start_spec(
        self, path: str, body: Dict[str, Any], folder_key: Optional[str]
    ) -> RequestSpec:
        return RequestSpec(
            method="POST",
            endpoint=_documents_url(path),
            params=_API_VERSION,
            json=body,
            headers=self._headers(folder_key),
        )

    def _start_run(self, spec: RequestSpec) -> SummarizationRun:
        """Send a request that starts a run, reading a disabled capability as such.

        Never sent again once the API may have taken it: see
        `_is_retryable_start_error`.
        """
        try:
            response = _request_starting_a_run(
                self,
                spec.method,
                spec.endpoint,
                params=spec.params,
                json=spec.json,
                headers=spec.headers,
            )
        except EnrichedException as e:
            not_enabled = _not_enabled(e)
            if not_enabled is not None:
                raise not_enabled from e
            raise
        return SummarizationRun.model_validate(response.json())

    async def _start_run_async(self, spec: RequestSpec) -> SummarizationRun:
        try:
            response = await _request_starting_a_run_async(
                self,
                spec.method,
                spec.endpoint,
                params=spec.params,
                json=spec.json,
                headers=spec.headers,
            )
        except EnrichedException as e:
            not_enabled = _not_enabled(e)
            if not_enabled is not None:
                raise not_enabled from e
            raise
        return SummarizationRun.model_validate(response.json())

    # --- upload ---

    @staticmethod
    def _upload_file(source_path: str) -> tuple[str, bytes, str]:
        path = Path(source_path)
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return path.name, path.read_bytes(), content_type

    @traced(name="summarization_upload", run_type="uipath")
    def upload(
        self,
        source_path: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> UploadedDocument:
        """Upload a local file to the Documents API, to summarize by its `document_id`.

        Upload once to summarize the same file several times. The upload is
        read from its folder only, and expires (see `expires_at`).

        Args:
            source_path (str): The file: a PDF, PNG, JPEG, or TIFF.
            folder_key (Optional[str]): The key of the folder to upload to.
            folder_path (Optional[str]): The path of the folder to upload to.

        Returns:
            UploadedDocument: The uploaded document and its `document_id`.

        Raises:
            ValueError: If both `folder_key` and `folder_path` are given.
            FolderNotFoundException: If `folder_path` names no folder.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        response = self.request(
            "POST",
            _documents_url("upload"),
            params=_API_VERSION,
            files={"file": self._upload_file(source_path)},
            headers=self._headers(resolved_folder_key),
        )
        return UploadedDocument.model_validate(response.json())

    @traced(name="summarization_upload_async", run_type="uipath")
    async def upload_async(
        self,
        source_path: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> UploadedDocument:
        """Asynchronously upload a local file to the Documents API.

        See `upload` for the arguments and return value.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        file = await asyncio.to_thread(self._upload_file, source_path)
        response = await self.request_async(
            "POST",
            _documents_url("upload"),
            params=_API_VERSION,
            files={"file": file},
            headers=self._headers(resolved_folder_key),
        )
        return UploadedDocument.model_validate(response.json())

    # --- start ---

    @traced(name="summarization_start", run_type="uipath")
    def start(
        self,
        *,
        prompt: str,
        source_path: Optional[str] = None,
        document_id: Optional[str] = None,
        attachment_id: Optional[Union[str, uuid.UUID]] = None,
        output_format: SummaryFormat = SummaryFormat.MARKDOWN,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        page_range: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Start a Summarize run on a document, without waiting for it.

        Every call starts a new run. Read it with `wait` or `retrieve_result`.

        Args:
            prompt (str): What the summary is for and what it covers. Markdown
                headings in the prompt become the summary's sections.
            source_path (Optional[str]): A local file to summarize, uploaded
                first. Give one of `source_path`, `document_id`, or `attachment_id`.
            document_id (Optional[str]): A document uploaded with `upload`.
            attachment_id (Optional[Union[str, uuid.UUID]]): An Orchestrator
                attachment to summarize.
            output_format (SummaryFormat): The summary's format. Defaults to Markdown.
            output_schema (Union[str, Mapping[str, Any], None]): A JSON Schema
                object the summary follows, as text or a dict. Needs
                `SummaryFormat.JSON`. The service checks it and refuses a schema
                it cannot use with `settings-invalid`, pointing at the fault.
            page_range (Optional[str]): The pages to summarize, for example `1-3,5`.
            folder_key (Optional[str]): The key of the folder to run in.
            folder_path (Optional[str]): The path of the folder to run in.

        Returns:
            SummarizationRun: The run that was started.

        Raises:
            ValueError: If the arguments do not make a valid run, or give both
                `folder_key` and `folder_path`.
            FolderNotFoundException: If `folder_path` names no folder.
            SummarizationNotEnabledError: If Summarize is turned off for the tenant.
            EnrichedException: If the API refuses the run; read its code and
                pointer with `DocumentsProblem.from_exception`.

        Examples:
            ```python
            from uipath.platform import UiPath

            sdk = UiPath()
            run = sdk.summarization.start(
                prompt="Who billed whom, and the total due.",
                source_path="invoice.pdf",
                folder_path="Finance",
            )
            summary = sdk.summarization.wait(run.run_id, folder_path="Finance")
            ```
        """
        _check_start_arguments(
            source_path, document_id, attachment_id, output_format, output_schema
        )
        schema = _schema_object(output_schema)
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)

        if source_path is not None:
            document_id = self.upload(
                source_path, folder_key=resolved_folder_key
            ).document_id
        attachment = str(attachment_id) if attachment_id is not None else None
        run = self._start_run(
            self._summarize_spec(
                folder_key=resolved_folder_key,
                document_id=document_id,
                attachment_id=attachment,
                prompt=prompt,
                output_format=output_format,
                output_schema=schema,
                page_range=page_range,
            )
        )
        run.document_id = document_id
        run.attachment_id = attachment
        return run

    @traced(name="summarization_start_async", run_type="uipath")
    async def start_async(
        self,
        *,
        prompt: str,
        source_path: Optional[str] = None,
        document_id: Optional[str] = None,
        attachment_id: Optional[Union[str, uuid.UUID]] = None,
        output_format: SummaryFormat = SummaryFormat.MARKDOWN,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        page_range: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously start a Summarize run on a document, without waiting for it.

        See `start` for the arguments, return value, and errors.
        """
        _check_start_arguments(
            source_path, document_id, attachment_id, output_format, output_schema
        )
        schema = _schema_object(output_schema)
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )

        if source_path is not None:
            document_id = (
                await self.upload_async(source_path, folder_key=resolved_folder_key)
            ).document_id
        attachment = str(attachment_id) if attachment_id is not None else None
        run = await self._start_run_async(
            self._summarize_spec(
                folder_key=resolved_folder_key,
                document_id=document_id,
                attachment_id=attachment,
                prompt=prompt,
                output_format=output_format,
                output_schema=schema,
                page_range=page_range,
            )
        )
        run.document_id = document_id
        run.attachment_id = attachment
        return run

    # --- retrieve ---

    def _get_run(self, run_id: str, folder_key: Optional[str]) -> SummarizationRun:
        response = self.request(
            "GET",
            _run_url(run_id),
            params=_API_VERSION,
            headers=self._headers(folder_key),
        )
        return SummarizationRun.model_validate(response.json())

    async def _get_run_async(
        self, run_id: str, folder_key: Optional[str]
    ) -> SummarizationRun:
        response = await self.request_async(
            "GET",
            _run_url(run_id),
            params=_API_VERSION,
            headers=self._headers(folder_key),
        )
        return SummarizationRun.model_validate(response.json())

    @traced(name="summarization_retrieve", run_type="uipath")
    def retrieve(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Read a run's status, without waiting for it.

        Args:
            run_id (str): The run's id, from `start`.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            SummarizationRun: The run as the API reports it now.

        Raises:
            ValueError: If both `folder_key` and `folder_path` are given.
            FolderNotFoundException: If `folder_path` names no folder.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        return self._get_run(run_id, resolved_folder_key)

    @traced(name="summarization_retrieve_async", run_type="uipath")
    async def retrieve_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously read a run's status, without waiting for it.

        See `retrieve` for the arguments and return value.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        return await self._get_run_async(run_id, resolved_folder_key)

    # --- retrieve_result ---

    @traced(name="summarization_retrieve_result", run_type="uipath")
    def retrieve_result(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Summary:
        """Read the summary of a finished Summarize run, without waiting for it.

        Args:
            run_id (str): The run's id, from `start`.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            Summary: The summary and its citations.

        Raises:
            OperationNotCompleteException: If the run is still running.
            OperationFailedException: If the run failed.
            ValueError: If both `folder_key` and `folder_path` are given.
            FolderNotFoundException: If `folder_path` names no folder.
        """
        run = self.retrieve(run_id, folder_key=folder_key, folder_path=folder_path)
        _require_successful(run)
        return _to_summary(run)

    @traced(name="summarization_retrieve_result_async", run_type="uipath")
    async def retrieve_result_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Summary:
        """Asynchronously read the summary of a finished Summarize run, without waiting for it.

        See `retrieve_result` for the arguments, return value, and errors.
        """
        run = await self.retrieve_async(
            run_id, folder_key=folder_key, folder_path=folder_path
        )
        _require_successful(run)
        return _to_summary(run)

    # --- wait ---

    def _wait_for_run(
        self, run_id: str, folder_key: Optional[str], timeout: float
    ) -> SummarizationRun:
        """Poll a run until it is final; raise if the wait runs out first."""
        deadline = time.monotonic() + timeout
        while True:
            run = self._get_run(run_id, folder_key)
            if run.is_finished:
                return run
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(run_id, run.status, timeout)
            # Never sleep past the deadline, so no check starts after it.
            time.sleep(min(self.polling_interval, remaining))

    async def _wait_for_run_async(
        self, run_id: str, folder_key: Optional[str], timeout: float
    ) -> SummarizationRun:
        deadline = time.monotonic() + timeout
        while True:
            run = await self._get_run_async(run_id, folder_key)
            if run.is_finished:
                return run
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(run_id, run.status, timeout)
            await asyncio.sleep(min(self.polling_interval, remaining))

    @traced(name="summarization_wait", run_type="uipath")
    def wait(
        self,
        run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Summary:
        """Wait for a Summarize run to finish, then read its summary.

        Use it to read a run `start` began, or one a previous wait gave up on.

        Args:
            run_id (str): The run's id, from `start`.
            timeout (float): Seconds to wait before giving up. Defaults to 600.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            Summary: The summary and its citations.

        Raises:
            SummarizationTimeoutError: If the run is still running after `timeout`.
                The run keeps going: wait for it again by its `run_id`.
            OperationFailedException: If the run failed.
            ValueError: If both `folder_key` and `folder_path` are given.
            FolderNotFoundException: If `folder_path` names no folder.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self._wait_for_run(run_id, resolved_folder_key, timeout)
        _require_successful(run)
        return _to_summary(run)

    @traced(name="summarization_wait_async", run_type="uipath")
    async def wait_async(
        self,
        run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Summary:
        """Asynchronously wait for a Summarize run to finish, then read its summary.

        See `wait` for the arguments, return value, and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self._wait_for_run_async(run_id, resolved_folder_key, timeout)
        _require_successful(run)
        return _to_summary(run)

    # --- summarize ---

    def _check_summarize(self, arguments: SummarizeArguments) -> None:
        _check_start_arguments(
            arguments.get("source_path"),
            arguments.get("document_id"),
            arguments.get("attachment_id"),
            arguments.get("output_format", SummaryFormat.MARKDOWN),
            arguments.get("output_schema"),
        )

    @traced(name="summarization_summarize", run_type="uipath")
    def summarize(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        **arguments: Unpack[SummarizeArguments],
    ) -> Summary:
        """Summarize a document: start a run, wait for it, and read its summary.

        Takes `start`'s arguments, plus `timeout`. If the wait runs out, the
        run keeps going: catch `SummarizationTimeoutError` and call `wait`
        with its `run_id` instead of calling `summarize` again.

        Args:
            timeout (float): Seconds to wait for the run. Defaults to 600.
            **arguments (Unpack[SummarizeArguments]): `start`'s arguments:
                `prompt` (required); one of `source_path`, `document_id`, or
                `attachment_id`; `output_format`, `output_schema`, and
                `page_range`; and `folder_key` or `folder_path`.

        Returns:
            Summary: The summary and its citations.

        Raises:
            ValueError: If the arguments do not make a valid run, or give both
                `folder_key` and `folder_path`.
            FolderNotFoundException: If `folder_path` names no folder.
            SummarizationNotEnabledError: If Summarize is turned off for the tenant.
            SummarizationTimeoutError: If the run is still running after `timeout`.
            OperationFailedException: If the run failed.
            EnrichedException: If the API refuses the run; read its code and
                pointer with `DocumentsProblem.from_exception`.

        Examples:
            ```python
            from uipath.platform import UiPath
            from uipath.platform.errors import DocumentsProblem, EnrichedException
            from uipath.platform.summarization import SummaryFormat

            sdk = UiPath()
            try:
                summary = sdk.summarization.summarize(
                    prompt="Report the vendor and the invoice total.",
                    source_path="invoice.pdf",
                    output_format=SummaryFormat.JSON,
                    output_schema={
                        "type": "object",
                        "properties": {
                            "vendorName": {"type": "string"},
                            "invoiceTotal": {"type": "number"},
                        },
                    },
                    folder_path="Finance",
                )
            except EnrichedException as e:
                problem = DocumentsProblem.from_exception(e)
                if problem is not None and problem.code == "settings-invalid":
                    print(f"Fix {problem.pointer}: {problem.detail}")
                raise
            print(summary.summary["vendorName"])
            for citation in summary.citations:
                print(citation.path, citation.pages)
            ```
        """
        self._check_summarize(arguments)
        folder_key = self._resolve_folder_key(
            arguments.pop("folder_key", None), arguments.pop("folder_path", None)
        )
        run = self.start(**arguments, folder_key=folder_key)
        return self.wait(run.run_id, timeout=timeout, folder_key=folder_key)

    @traced(name="summarization_summarize_async", run_type="uipath")
    async def summarize_async(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        **arguments: Unpack[SummarizeArguments],
    ) -> Summary:
        """Asynchronously summarize a document: start a run, wait for it, and read its summary.

        See `summarize` for the arguments, return value, and errors.
        """
        self._check_summarize(arguments)
        folder_key = await self._resolve_folder_key_async(
            arguments.pop("folder_key", None), arguments.pop("folder_path", None)
        )
        run = await self.start_async(**arguments, folder_key=folder_key)
        return await self.wait_async(run.run_id, timeout=timeout, folder_key=folder_key)
