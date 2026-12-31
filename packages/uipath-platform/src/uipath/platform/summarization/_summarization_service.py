import asyncio
import json
import mimetypes
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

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
from ._evals import (
    DRAFT_CAPABILITY,
    JUDGE_CAPABILITY,
    check_capability,
    checklist_body,
    drafting_run_ids,
    facts_per_slot,
    items_body,
    judge_schema,
    sections_body,
    sections_from_prompt,
    to_checklist_draft,
    to_judgement,
)
from .summarization import (
    Checklist,
    ChecklistDraft,
    ChecklistItem,
    DraftChecklistArguments,
    JudgeArguments,
    Judgement,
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
_JUDGE_RUN_NAME = "Judge run"
_DRAFT_RUN_NAME = "Checklist drafting run"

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

    The run's kind is checked before its status, so a run of another kind is
    refused as such, not reported as a failed or unfinished Summarize run.
    The result holds the summary as `Summary`, its `MimeType`, and
    `Citations`: markers in number order, then JSON Pointers in the summary's
    order, as the API sorts them.
    """
    check_capability(run, SUMMARIZE_CAPABILITY, _RUN_NAME)
    _require_successful(run)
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
        return _to_summary(run)

    # --- wait ---

    def _wait_for_run(
        self,
        run_id: str,
        folder_key: Optional[str],
        timeout: float,
        run_name: str = _RUN_NAME,
        capability: str = SUMMARIZE_CAPABILITY,
    ) -> SummarizationRun:
        """Poll a run until it is final; raise if the wait runs out first.

        A run of another kind is refused on the first read, not waited for.
        """
        deadline = time.monotonic() + timeout
        while True:
            run = self._get_run(run_id, folder_key)
            check_capability(run, capability, run_name)
            if run.is_finished:
                return run
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(
                    run_id, run.status, timeout, run_name=run_name
                )
            # Never sleep past the deadline, so no check starts after it.
            time.sleep(min(self.polling_interval, remaining))

    async def _wait_for_run_async(
        self,
        run_id: str,
        folder_key: Optional[str],
        timeout: float,
        run_name: str = _RUN_NAME,
        capability: str = SUMMARIZE_CAPABILITY,
    ) -> SummarizationRun:
        deadline = time.monotonic() + timeout
        while True:
            run = await self._get_run_async(run_id, folder_key)
            check_capability(run, capability, run_name)
            if run.is_finished:
                return run
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(
                    run_id, run.status, timeout, run_name=run_name
                )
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

    # --- Judge and checklist drafting ---

    def _judge_spec(
        self,
        summary_run_id: str,
        checklist: Dict[str, Any],
        prompt: Optional[str],
        output_schema: Optional[Dict[str, Any]],
        coverage_threshold: Optional[float],
        faithfulness_threshold: Optional[float],
        folder_key: Optional[str],
    ) -> RequestSpec:
        config: Dict[str, Any] = {"Checklist": checklist}
        # The judge reads the answer with the prompt and schema it was written to.
        if prompt is not None and prompt.strip():
            config["Prompt"] = prompt
        if output_schema is not None:
            config["OutputSchema"] = output_schema
        sections = sections_from_prompt(prompt) if prompt is not None else []
        if sections:
            config["Sections"] = sections_body(sections)
        if coverage_threshold is not None:
            config["CoverageThreshold"] = coverage_threshold
        if faithfulness_threshold is not None:
            config["FaithfulnessThreshold"] = faithfulness_threshold
        return self._start_spec(
            "judge-summary",
            {"Run": {"RunId": summary_run_id}, "Config": config},
            folder_key,
        )

    def _draft_spec(
        self,
        run_ids: List[str],
        prompt: Optional[str],
        items: Optional[Sequence[Union[ChecklistItem, Mapping[str, Any]]]],
        max_facts_per_slot: Optional[int],
        folder_key: Optional[str],
    ) -> RequestSpec:
        config: Dict[str, Any] = {}
        if prompt is not None and prompt.strip():
            config["Prompt"] = prompt
            sections = sections_from_prompt(prompt)
            if sections:
                config["Sections"] = sections_body(sections)
        if items:
            config["Items"] = items_body(items)
        if max_facts_per_slot is not None:
            config["MaxFactsPerSlot"] = max_facts_per_slot
        return self._start_spec(
            "draft-summary-checklist",
            {"Runs": [{"RunId": run_id} for run_id in run_ids], "Config": config},
            folder_key,
        )

    @traced(name="summarization_start_judgement", run_type="uipath")
    def start_judgement(
        self,
        summary_run_id: str,
        *,
        checklist: Union[Checklist, Mapping[str, Any]],
        prompt: Optional[str] = None,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        coverage_threshold: Optional[float] = None,
        faithfulness_threshold: Optional[float] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Start judging a finished summary against a checklist, without waiting.

        The judge reads the pages the Summarize run read, so the document is
        not uploaded or digitized again. Every call starts a new judge run.

        Args:
            summary_run_id (str): The id of a succeeded Summarize run in the folder.
            checklist (Union[Checklist, Mapping[str, Any]]): What a good summary
                says, never says, and how it is written, for example a
                reviewed `draft_checklist` result.
            prompt (Optional[str]): The prompt the summary was written from.
                The judge reads the summary with it, and its Markdown headings
                become the sections the judge checks the summary's structure
                against.
            output_schema (Union[str, Mapping[str, Any], None]): The JSON
                Schema a JSON summary was written with, as an object or JSON
                text. The judge reads each value with its field's description.
            coverage_threshold (Optional[float]): The coverage, from 0 to 1,
                a summary needs to pass. Defaults to the judge's own.
            faithfulness_threshold (Optional[float]): The faithfulness, from
                0 to 1, a summary needs to pass. Defaults to the judge's own.
            folder_key (Optional[str]): The key of the folder the Summarize run is in.
            folder_path (Optional[str]): The path of the folder the Summarize run is in.

        Returns:
            SummarizationRun: The judge run that was started.

        Raises:
            ValueError: If the checklist or output schema cannot be read.
            SummarizationNotEnabledError: If Summarize is turned off for the tenant.
            EnrichedException: If the API refuses the run, for example
                `run-not-found`, `run-not-final`, or `run-failed` for the
                Summarize run; read the code with `DocumentsProblem.from_exception`.
        """
        body_checklist = checklist_body(checklist)
        body_schema = judge_schema(output_schema)
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        return self._start_run(
            self._judge_spec(
                summary_run_id,
                body_checklist,
                prompt,
                body_schema,
                coverage_threshold,
                faithfulness_threshold,
                resolved_folder_key,
            )
        )

    @traced(name="summarization_start_judgement_async", run_type="uipath")
    async def start_judgement_async(
        self,
        summary_run_id: str,
        *,
        checklist: Union[Checklist, Mapping[str, Any]],
        prompt: Optional[str] = None,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        coverage_threshold: Optional[float] = None,
        faithfulness_threshold: Optional[float] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously start judging a finished summary against a checklist.

        See `start_judgement` for the arguments, return value, and errors.
        """
        body_checklist = checklist_body(checklist)
        body_schema = judge_schema(output_schema)
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        return await self._start_run_async(
            self._judge_spec(
                summary_run_id,
                body_checklist,
                prompt,
                body_schema,
                coverage_threshold,
                faithfulness_threshold,
                resolved_folder_key,
            )
        )

    @staticmethod
    def _judgement(run: SummarizationRun) -> Judgement:
        check_capability(run, JUDGE_CAPABILITY, _JUDGE_RUN_NAME)
        _require_successful(run, _JUDGE_RUN_NAME)
        return to_judgement(run)

    @traced(name="summarization_retrieve_judgement", run_type="uipath")
    def retrieve_judgement(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Judgement:
        """Read the judgement of a finished judge run, without waiting for it.

        Args:
            run_id (str): The judge run's id, from `start_judgement`.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            Judgement: Whether the summary passed, its scores, and the ids of what failed.

        Raises:
            OperationNotCompleteException: If the run is still running.
            OperationFailedException: If the run failed.
        """
        return self._judgement(
            self.retrieve(run_id, folder_key=folder_key, folder_path=folder_path)
        )

    @traced(name="summarization_retrieve_judgement_async", run_type="uipath")
    async def retrieve_judgement_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Judgement:
        """Asynchronously read the judgement of a finished judge run.

        See `retrieve_judgement` for the arguments, return value, and errors.
        """
        return self._judgement(
            await self.retrieve_async(
                run_id, folder_key=folder_key, folder_path=folder_path
            )
        )

    @traced(name="summarization_wait_judgement", run_type="uipath")
    def wait_judgement(
        self,
        run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Judgement:
        """Wait for a judge run to finish, then read its judgement.

        Args:
            run_id (str): The judge run's id, from `start_judgement`.
            timeout (float): Seconds to wait before giving up. Defaults to 600.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            Judgement: Whether the summary passed, its scores, and the ids of what failed.

        Raises:
            SummarizationTimeoutError: If the run is still running after `timeout`.
                The run keeps going: wait for it again by its `run_id`.
            OperationFailedException: If the run failed.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        return self._judgement(
            self._wait_for_run(
                run_id, resolved_folder_key, timeout, _JUDGE_RUN_NAME, JUDGE_CAPABILITY
            )
        )

    @traced(name="summarization_wait_judgement_async", run_type="uipath")
    async def wait_judgement_async(
        self,
        run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Judgement:
        """Asynchronously wait for a judge run to finish, then read its judgement.

        See `wait_judgement` for the arguments, return value, and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        return self._judgement(
            await self._wait_for_run_async(
                run_id, resolved_folder_key, timeout, _JUDGE_RUN_NAME, JUDGE_CAPABILITY
            )
        )

    @traced(name="summarization_judge", run_type="uipath")
    def judge(
        self,
        summary_run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        **arguments: Unpack[JudgeArguments],
    ) -> Judgement:
        """Judge a finished summary against a checklist, and wait for the judgement.

        Takes `start_judgement`'s arguments, plus `timeout`. Pass the `prompt`
        the summary was written from, and the `output_schema` of a JSON
        summary, so the judge reads the summary as it was asked for and
        checks its sections. If the wait runs out, call `wait_judgement` with
        the error's `run_id` instead of judging again.

        Args:
            summary_run_id (str): The id of a succeeded Summarize run.
            timeout (float): Seconds to wait for the judge run. Defaults to 600.
            **arguments (Unpack[JudgeArguments]): `start_judgement`'s arguments:
                `checklist` (required), `prompt`, `output_schema`,
                `coverage_threshold`, `faithfulness_threshold`, and
                `folder_key` or `folder_path`.

        Returns:
            Judgement: Whether the summary passed, its scores, and the ids of what failed.

        Raises:
            ValueError: If the checklist or output schema cannot be read.
            SummarizationNotEnabledError: If Summarize is turned off for the tenant.
            SummarizationTimeoutError: If the judge run is still running after `timeout`.
            OperationFailedException: If the judge run failed.
            EnrichedException: If the API refuses the run; read the code with
                `DocumentsProblem.from_exception`.

        Examples:
            ```python
            from pathlib import Path

            from uipath.platform import UiPath

            sdk = UiPath()
            prompt = Path("invoice-prompt.md").read_text()
            summary = sdk.summarization.summarize(
                prompt=prompt, source_path="invoice.pdf", folder_path="Finance"
            )
            draft = sdk.summarization.draft_checklist(
                [summary.run_id], prompt=prompt, folder_path="Finance"
            )
            # Have a person review draft.checklist and add forbidden claims first.
            judgement = sdk.summarization.judge(
                summary.run_id,
                checklist=draft.checklist,
                prompt=prompt,
                folder_path="Finance",
            )
            print(judgement.passed, judgement.scores, judgement.must_have_missed)
            ```
        """
        folder_key = self._resolve_folder_key(
            arguments.pop("folder_key", None), arguments.pop("folder_path", None)
        )
        run = self.start_judgement(summary_run_id, **arguments, folder_key=folder_key)
        return self.wait_judgement(run.run_id, timeout=timeout, folder_key=folder_key)

    @traced(name="summarization_judge_async", run_type="uipath")
    async def judge_async(
        self,
        summary_run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        **arguments: Unpack[JudgeArguments],
    ) -> Judgement:
        """Asynchronously judge a finished summary against a checklist, and wait.

        See `judge` for the arguments, return value, and errors.
        """
        folder_key = await self._resolve_folder_key_async(
            arguments.pop("folder_key", None), arguments.pop("folder_path", None)
        )
        run = await self.start_judgement_async(
            summary_run_id, **arguments, folder_key=folder_key
        )
        return await self.wait_judgement_async(
            run.run_id, timeout=timeout, folder_key=folder_key
        )

    @traced(name="summarization_start_checklist_draft", run_type="uipath")
    def start_checklist_draft(
        self,
        run_ids: List[str],
        *,
        prompt: Optional[str] = None,
        items: Optional[Sequence[Union[ChecklistItem, Mapping[str, Any]]]] = None,
        max_facts_per_slot: Optional[int] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Start drafting a checklist from finished Summarize runs, without waiting.

        The drafter reads the runs' summaries and the document's pages, and
        writes the key facts and rubric a good summary meets. It writes no
        forbidden claims: a person adds those when reviewing the draft.

        Args:
            run_ids (List[str]): One to five succeeded Summarize runs, all of
                the same document. More runs give the drafter more to compare.
            prompt (Optional[str]): The prompt the summaries were written from.
                The drafter takes its slots and rubric from it and places each
                fact under one of its Markdown headings. Without it, only key
                facts are drafted.
            items (Optional[Sequence[Union[ChecklistItem, Mapping[str, Any]]]]): A
                prompt checklist: items every document's checklist fills, each
                with an `id` and `text`, such as an earlier draft's
                `checklist.items`. The drafter fills them by id and returns what
                the prompt asks for that they don't cover as new items.
            max_facts_per_slot (Optional[int]): How many facts the draft keeps
                for each item, 1 to 10, from its most telling values. Defaults
                to the drafter's 3.
            folder_key (Optional[str]): The key of the folder the runs are in.
            folder_path (Optional[str]): The path of the folder the runs are in.

        Returns:
            SummarizationRun: The drafting run that was started.

        Raises:
            ValueError: If there are no runs or more than five, an item has no
                id or text, repeats an id, or there are more than 60, or
                `max_facts_per_slot` isn't a whole number from 1 to 10.
            SummarizationNotEnabledError: If Summarize is turned off for the tenant.
            EnrichedException: If the API refuses the run, for example
                `run-not-found`, `run-not-final`, or `run-failed` for one of
                the Summarize runs; read the code and pointer with
                `DocumentsProblem.from_exception`.
        """
        unique_run_ids = drafting_run_ids(run_ids)
        max_facts_per_slot = facts_per_slot(max_facts_per_slot)
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        return self._start_run(
            self._draft_spec(
                unique_run_ids, prompt, items, max_facts_per_slot, resolved_folder_key
            )
        )

    @traced(name="summarization_start_checklist_draft_async", run_type="uipath")
    async def start_checklist_draft_async(
        self,
        run_ids: List[str],
        *,
        prompt: Optional[str] = None,
        items: Optional[Sequence[Union[ChecklistItem, Mapping[str, Any]]]] = None,
        max_facts_per_slot: Optional[int] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously start drafting a checklist from finished Summarize runs.

        See `start_checklist_draft` for the arguments, return value, and errors.
        """
        unique_run_ids = drafting_run_ids(run_ids)
        max_facts_per_slot = facts_per_slot(max_facts_per_slot)
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        return await self._start_run_async(
            self._draft_spec(
                unique_run_ids, prompt, items, max_facts_per_slot, resolved_folder_key
            )
        )

    @staticmethod
    def _checklist_draft(run: SummarizationRun) -> ChecklistDraft:
        check_capability(run, DRAFT_CAPABILITY, _DRAFT_RUN_NAME)
        _require_successful(run, _DRAFT_RUN_NAME)
        return to_checklist_draft(run)

    @traced(name="summarization_retrieve_checklist_draft", run_type="uipath")
    def retrieve_checklist_draft(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> ChecklistDraft:
        """Read the checklist a finished drafting run wrote, without waiting for it.

        Args:
            run_id (str): The drafting run's id, from `start_checklist_draft`.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            ChecklistDraft: The drafted checklist, for a person to review.

        Raises:
            OperationNotCompleteException: If the run is still running.
            OperationFailedException: If the run failed.
        """
        return self._checklist_draft(
            self.retrieve(run_id, folder_key=folder_key, folder_path=folder_path)
        )

    @traced(name="summarization_retrieve_checklist_draft_async", run_type="uipath")
    async def retrieve_checklist_draft_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> ChecklistDraft:
        """Asynchronously read the checklist a finished drafting run wrote.

        See `retrieve_checklist_draft` for the arguments, return value, and errors.
        """
        return self._checklist_draft(
            await self.retrieve_async(
                run_id, folder_key=folder_key, folder_path=folder_path
            )
        )

    @traced(name="summarization_wait_checklist_draft", run_type="uipath")
    def wait_checklist_draft(
        self,
        run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> ChecklistDraft:
        """Wait for a drafting run to finish, then read its checklist.

        Args:
            run_id (str): The drafting run's id, from `start_checklist_draft`.
            timeout (float): Seconds to wait before giving up. Defaults to 600.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            ChecklistDraft: The drafted checklist, for a person to review.

        Raises:
            SummarizationTimeoutError: If the run is still running after `timeout`.
                The run keeps going: wait for it again by its `run_id`.
            OperationFailedException: If the run failed.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        return self._checklist_draft(
            self._wait_for_run(
                run_id, resolved_folder_key, timeout, _DRAFT_RUN_NAME, DRAFT_CAPABILITY
            )
        )

    @traced(name="summarization_wait_checklist_draft_async", run_type="uipath")
    async def wait_checklist_draft_async(
        self,
        run_id: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> ChecklistDraft:
        """Asynchronously wait for a drafting run to finish, then read its checklist.

        See `wait_checklist_draft` for the arguments, return value, and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        return self._checklist_draft(
            await self._wait_for_run_async(
                run_id, resolved_folder_key, timeout, _DRAFT_RUN_NAME, DRAFT_CAPABILITY
            )
        )

    @traced(name="summarization_draft_checklist", run_type="uipath")
    def draft_checklist(
        self,
        run_ids: List[str],
        *,
        timeout: float = DEFAULT_TIMEOUT,
        **arguments: Unpack[DraftChecklistArguments],
    ) -> ChecklistDraft:
        """Draft a checklist from finished Summarize runs, and wait for it.

        Takes `start_checklist_draft`'s arguments, plus `timeout`. Have a
        person review the draft, and add forbidden claims, before judging with
        it. If the wait runs out, call `wait_checklist_draft` with the error's
        `run_id`.

        Args:
            run_ids (List[str]): One to five succeeded Summarize runs of the same document.
            timeout (float): Seconds to wait for the drafting run. Defaults to 600.
            **arguments (Unpack[DraftChecklistArguments]): `start_checklist_draft`'s
                arguments: `prompt`, `items`, `max_facts_per_slot`, and
                `folder_key` or `folder_path`.

        Returns:
            ChecklistDraft: The drafted checklist, for a person to review.

        Raises:
            ValueError: If there are no runs or more than five, or the items or
                `max_facts_per_slot` cannot be used.
            SummarizationNotEnabledError: If Summarize is turned off for the tenant.
            SummarizationTimeoutError: If the drafting run is still running after `timeout`.
            OperationFailedException: If the drafting run failed.
            EnrichedException: If the API refuses the run; read the code with
                `DocumentsProblem.from_exception`.
        """
        folder_key = self._resolve_folder_key(
            arguments.pop("folder_key", None), arguments.pop("folder_path", None)
        )
        run = self.start_checklist_draft(run_ids, **arguments, folder_key=folder_key)
        return self.wait_checklist_draft(
            run.run_id, timeout=timeout, folder_key=folder_key
        )

    @traced(name="summarization_draft_checklist_async", run_type="uipath")
    async def draft_checklist_async(
        self,
        run_ids: List[str],
        *,
        timeout: float = DEFAULT_TIMEOUT,
        **arguments: Unpack[DraftChecklistArguments],
    ) -> ChecklistDraft:
        """Asynchronously draft a checklist from finished Summarize runs, and wait.

        See `draft_checklist` for the arguments, return value, and errors.
        """
        folder_key = await self._resolve_folder_key_async(
            arguments.pop("folder_key", None), arguments.pop("folder_path", None)
        )
        run = await self.start_checklist_draft_async(
            run_ids, **arguments, folder_key=folder_key
        )
        return await self.wait_checklist_draft_async(
            run.run_id, timeout=timeout, folder_key=folder_key
        )
