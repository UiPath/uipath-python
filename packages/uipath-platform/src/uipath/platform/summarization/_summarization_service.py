import asyncio
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union
from urllib.parse import quote, urlparse

import httpx
from uipath.core.tracing import traced

from ..common._base_service import BaseService
from ..common._config import UiPathApiConfig
from ..common._execution_context import UiPathExecutionContext
from ..common._folder_context import FolderContext, header_folder
from ..common._http_config import get_httpx_client_kwargs
from ..common._job_context import header_job_key
from ..common._models import Endpoint, RequestSpec
from ..errors import (
    EnrichedException,
    OperationFailedException,
    OperationNotCompleteException,
    SummarizationNotEnabledError,
    SummarizationTimeoutError,
)
from ..orchestrator._attachments_service import AttachmentsService
from ..orchestrator._folder_service import FolderService
from ._evals import (
    DEFAULT_DRAFTING_MODEL,
    DRAFT_REQUEST_TYPE,
    JUDGE_REQUEST_TYPE,
    checklist_body,
    drafting_run_ids,
    sections_body,
    sections_from_prompt,
    summary_bucket,
    to_checklist_draft,
    to_judgement,
)
from .summarization import (
    Checklist,
    ChecklistDraft,
    Judgement,
    SummarizationRun,
    Summary,
    SummaryCitation,
    SummaryFormat,
    SummarySource,
)

SUMMARIZATION_REQUEST_TYPE = (
    "#UiPath.Vdbs.Domain.Api.V20Models.SummarizationProcessorCreateRequest"
)
# A one-off processor is not saved, but the request type still needs a name.
RUN_ONCE_NAME = "uipath-python-sdk-summarize"
SUMMARIZATION_STRATEGY = "LayoutAwareSummarize"

DEFAULT_TIMEOUT = 600.0
DEFAULT_POLL_INTERVAL = 5.0

# The names ECS accepts for a `{{name}}` placeholder: identifiers, optionally
# dotted (`customer.name`).
_VARIABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_MARKER_KEY = re.compile(r"^\d+$")

_RUN_NAME = "Summarize run"
_JUDGE_RUN_NAME = "Judge run"
_DRAFT_RUN_NAME = "Checklist drafting run"


def _ecs_url(path: str) -> Endpoint:
    return Endpoint(f"/ecs_/v2/{path}")


def _run_url(run_id: str, suffix: str = "") -> Endpoint:
    if not run_id or run_id in (".", ".."):
        raise ValueError(f"Invalid run id: {run_id!r}")
    return _ecs_url(f"pipelineruns/{quote(run_id, safe='')}{suffix}")


def _schema_text(output_schema: Union[str, Mapping[str, Any], None]) -> Optional[str]:
    if output_schema is None or isinstance(output_schema, str):
        return output_schema
    return json.dumps(output_schema)


def _variables_body(
    variables: Optional[Mapping[str, str]],
) -> Optional[List[Dict[str, str]]]:
    if not variables:
        return None
    body = []
    for name, value in variables.items():
        if not _VARIABLE_NAME.match(name):
            raise ValueError(
                f"Variable name {name!r} is not valid: use letters, digits and "
                "underscores, not starting with a digit, with dots between "
                "parts (customer.name)."
            )
        if not isinstance(value, str):
            raise ValueError(f"Variable {name!r} must be a string.")
        body.append({"name": name, "value": value})
    return body


def _check_start_arguments(
    source_path: Optional[str],
    attachment_id: Optional[Union[str, uuid.UUID]],
    output_format: SummaryFormat,
    output_schema: Union[str, Mapping[str, Any], None],
) -> None:
    if (source_path is None) == (attachment_id is None):
        raise ValueError("Provide exactly one of source_path or attachment_id.")
    if output_schema is not None and output_format != SummaryFormat.JSON:
        raise ValueError("output_schema needs output_format=SummaryFormat.JSON.")


def _response_text(error: EnrichedException) -> str:
    cause = error.__cause__
    if isinstance(cause, httpx.HTTPStatusError):
        try:
            return cause.response.text
        except Exception:
            return ""
    return ""


def _not_enabled(error: EnrichedException) -> Optional[SummarizationNotEnabledError]:
    """Read a refusal to start a run as Summarize being off for the tenant.

    ECS names the refusal `Summarization_NotEnabled`. A 404 with an empty body
    means the ECS processors are off for the tenant altogether. Only a call
    that starts a run reads it so: reading a run back also gets a 404 for a
    wrong run id or folder.
    """
    body = _response_text(error)
    if "Summarization_NotEnabled" in body:
        return SummarizationNotEnabledError()
    if error.status_code == 404 and not body.strip():
        return SummarizationNotEnabledError(
            "The ECS processors Summarize runs on are turned off for this tenant."
        )
    return None


def _to_source(raw: Any) -> SummarySource:
    source = raw if isinstance(raw, dict) else {}
    references = source.get("references")
    return SummarySource.model_validate(
        {
            "attachmentId": source.get("attachmentId"),
            "pageNumber": source.get("pageNumber"),
            "pageWidth": source.get("pageWidth"),
            "pageHeight": source.get("pageHeight"),
            "references": references if isinstance(references, list) else [],
        }
    )


def _to_citation(key: str, entry: Any) -> Optional[SummaryCitation]:
    raw = entry.get("sources") if isinstance(entry, dict) else None
    sources = [_to_source(item) for item in raw] if isinstance(raw, list) else []
    pages = sorted({source.page for source in sources if source.page is not None})
    if _MARKER_KEY.match(key):
        return SummaryCitation(marker=int(key), pages=pages, sources=sources)
    if key.startswith("/"):
        return SummaryCitation(path=key, pages=pages, sources=sources)
    return None


def _to_summary(run: SummarizationRun, output: Any) -> Summary:
    """Map the run's published output onto a `Summary`.

    The output holds the summary as `output`, its `mimeType`, and
    `attribution`: the sources behind each `[n]` marker or, for JSON, behind
    each field's JSON Pointer. Markers sort by number; pointers keep the order
    ECS gave them, which follows the output.
    """
    body = output if isinstance(output, dict) else {}
    attribution = body.get("attribution")
    entries = attribution.items() if isinstance(attribution, dict) else []
    citations = [
        citation
        for citation in (_to_citation(key, entry) for key, entry in entries)
        if citation is not None
    ]
    markers = sorted(
        (c for c in citations if c.marker is not None), key=lambda c: c.marker or 0
    )
    paths = [c for c in citations if c.path is not None]
    mime_type = body.get("mimeType")
    return Summary(
        run_id=run.run_id,
        status=run.status,
        mime_type=mime_type if isinstance(mime_type, str) else None,
        summary=body.get("output"),
        citations=[*markers, *paths],
    )


def _require_successful(run: SummarizationRun, run_name: str) -> None:
    if run.is_successful:
        return
    if run.is_finished:
        raise OperationFailedException(
            operation_id=run.run_id,
            status=run.status,
            error=run.failure_reason or "ECS gave no reason.",
            operation_name=run_name,
        )
    raise OperationNotCompleteException(
        operation_id=run.run_id, status=run.status, operation_name=run_name
    )


def _refuse_redirect(run_id: str, error: EnrichedException) -> None:
    """Refuse a redirect from a proxied output, which carries the caller's token."""
    if 300 <= error.status_code < 400:
        raise ValueError(
            f"The output of run '{run_id}' redirected to another location, "
            "so the SDK will not send its token there."
        ) from error


def _parse_output(run_id: str, response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as e:
        raise ValueError(f"The output of run '{run_id}' is not JSON.") from e


class SummarizationService(FolderContext, BaseService):
    """Service for summarizing documents with UiPath Summarize.

    Summarize writes a summary of a document from a prompt, citing every claim
    with the pages and passages it comes from. A summary is Markdown, HTML or
    text with `[n]` markers, or JSON (optionally following a JSON Schema) that
    cites each field by its JSON Pointer.

    Runs go through the Enterprise Context Service (ECS) in an Orchestrator
    folder. A document is read from an Orchestrator attachment: give a local
    file and the service uploads it as one, or give an attachment you already
    have. Every call to `start` or `summarize` starts a new run. A run keeps
    going on the server after the SDK stops waiting for it, so read a run that
    is still running with `wait` or `retrieve_result`, never by starting it
    again.

    Summarize has to be turned on for the tenant; when it is not, starting a
    run raises `SummarizationNotEnabledError`.

    !!! warning "Preview"
        Summarize is in preview, and this service may change.
    """

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: FolderService,
        attachments_service: AttachmentsService,
        polling_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        self._folders_service = folders_service
        self._attachments_service = attachments_service
        self.polling_interval = polling_interval
        super().__init__(config=config, execution_context=execution_context)

    # --- Folder ---

    def _resolve_folder_key(
        self, folder_key: Optional[str], folder_path: Optional[str]
    ) -> str:
        if folder_key is None:
            if folder_path is not None:
                folder_key = self._folders_service.retrieve_key(folder_path=folder_path)
            elif self._folder_key is not None:
                folder_key = self._folder_key
            elif self._folder_path is not None:
                folder_key = self._folders_service.retrieve_key(
                    folder_path=self._folder_path
                )
        return self._require_folder_key(folder_key, folder_path)

    async def _resolve_folder_key_async(
        self, folder_key: Optional[str], folder_path: Optional[str]
    ) -> str:
        if folder_key is None:
            if folder_path is not None:
                folder_key = await self._folders_service.retrieve_key_async(
                    folder_path=folder_path
                )
            elif self._folder_key is not None:
                folder_key = self._folder_key
            elif self._folder_path is not None:
                folder_key = await self._folders_service.retrieve_key_async(
                    folder_path=self._folder_path
                )
        return self._require_folder_key(folder_key, folder_path)

    @staticmethod
    def _require_folder_key(
        folder_key: Optional[str], folder_path: Optional[str]
    ) -> str:
        if folder_key:
            return folder_key
        if folder_path is not None:
            raise ValueError(f"Folder {folder_path!r} was not found.")
        raise ValueError(
            "Summarize runs in an Orchestrator folder: pass folder_key or "
            "folder_path, or set UIPATH_FOLDER_KEY or UIPATH_FOLDER_PATH."
        )

    @staticmethod
    def _headers(folder_key: str) -> Dict[str, str]:
        return {**header_folder(folder_key, None), **header_job_key()}

    # --- Request specs ---

    def _run_once_spec(
        self,
        *,
        folder_key: str,
        attachment_id: str,
        prompt: str,
        output_format: SummaryFormat,
        output_schema: Optional[str],
        variables: Optional[List[Dict[str, str]]],
        model: Optional[str],
        page_range: Optional[str],
    ) -> RequestSpec:
        processor: Dict[str, Any] = {
            "@odata.type": SUMMARIZATION_REQUEST_TYPE,
            "name": RUN_ONCE_NAME,
            "prompt": prompt,
            "strategy": SUMMARIZATION_STRATEGY,
            "outputFormat": SummaryFormat(output_format).value,
        }
        if output_schema is not None:
            processor["outputSchema"] = output_schema
        if model is not None:
            processor["modelOverride"] = model
        reference: Dict[str, Any] = {"attachmentId": attachment_id}
        if page_range is not None:
            reference["pageRange"] = page_range
        body: Dict[str, Any] = {
            "processor": processor,
            "attachmentReferences": [reference],
        }
        if variables is not None:
            body["variables"] = variables
        return RequestSpec(
            method="POST",
            endpoint=_ecs_url("processors/runonce"),
            json=body,
            headers=self._headers(folder_key),
        )

    def _same_origin(self, uri: str) -> bool:
        target, base = urlparse(uri), urlparse(self._config.base_url)
        return (target.scheme, target.netloc) == (base.scheme, base.netloc)

    def _read_uri(self, run_id: str, access: Dict[str, Any]) -> tuple[str, bool]:
        uri = access.get("uri")
        if not isinstance(uri, str) or not uri:
            raise ValueError(f"ECS gave no read URI for the output of run '{run_id}'.")
        proxied = bool(access.get("isProxied"))
        if proxied and not self._same_origin(uri):
            # A proxied read carries the caller's token, so it only goes to
            # the host the SDK already talks to.
            raise ValueError(
                f"The output of run '{run_id}' is proxied through another host, "
                "so the SDK will not send its token there."
            )
        return uri, proxied

    # --- start ---

    @traced(name="summarization_start", run_type="uipath")
    def start(
        self,
        *,
        prompt: str,
        source_path: Optional[str] = None,
        attachment_id: Optional[Union[str, uuid.UUID]] = None,
        output_format: SummaryFormat = SummaryFormat.MARKDOWN,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        variables: Optional[Mapping[str, str]] = None,
        model: Optional[str] = None,
        page_range: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Start a Summarize run on a document, without waiting for it.

        Every call starts a new run. Read it with `wait` or `retrieve_result`.

        Args:
            prompt (str): What the summary is for and what it covers. Markdown
                headings in the prompt become the summary's sections. May hold
                `{{name}}` placeholders, filled from `variables`.
            source_path (Optional[str]): A local file to summarize, uploaded as
                an Orchestrator attachment. Give this or `attachment_id`.
            attachment_id (Optional[Union[str, uuid.UUID]]): An Orchestrator
                attachment to summarize. Give this or `source_path`.
            output_format (SummaryFormat): The summary's format. Defaults to Markdown.
            output_schema (Union[str, Mapping[str, Any], None]): A JSON Schema
                the summary follows, as text or a dict. Needs `SummaryFormat.JSON`.
            variables (Optional[Mapping[str, str]]): A value for each `{{name}}`
                placeholder in the prompt and schema. ECS refuses a run with a
                placeholder no variable fills, or a variable no placeholder uses.
            model (Optional[str]): A model to use instead of Summarize's default.
            page_range (Optional[str]): The pages to summarize, for example `1-3,5`.
            folder_key (Optional[str]): The key of the folder to run in.
            folder_path (Optional[str]): The path of the folder to run in.

        Returns:
            SummarizationRun: The run that was started.

        Raises:
            ValueError: If the arguments do not make a valid run, or no folder is known.
            SummarizationNotEnabledError: If Summarize is not turned on for the tenant.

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
        _check_start_arguments(source_path, attachment_id, output_format, output_schema)
        schema = _schema_text(output_schema)
        variables_body = _variables_body(variables)
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)

        if source_path is not None:
            attachment_id = self._attachments_service.upload(
                name=Path(source_path).name,
                source_path=source_path,
                folder_key=resolved_folder_key,
            )
        spec = self._run_once_spec(
            folder_key=resolved_folder_key,
            attachment_id=str(attachment_id),
            prompt=prompt,
            output_format=output_format,
            output_schema=schema,
            variables=variables_body,
            model=model,
            page_range=page_range,
        )
        assert isinstance(spec.json, dict)
        run = self._start_run_once(spec.json, resolved_folder_key)
        run.attachment_id = str(attachment_id)
        return run

    @traced(name="summarization_start_async", run_type="uipath")
    async def start_async(
        self,
        *,
        prompt: str,
        source_path: Optional[str] = None,
        attachment_id: Optional[Union[str, uuid.UUID]] = None,
        output_format: SummaryFormat = SummaryFormat.MARKDOWN,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        variables: Optional[Mapping[str, str]] = None,
        model: Optional[str] = None,
        page_range: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously start a Summarize run on a document, without waiting for it.

        See `start` for the arguments, return value and errors.
        """
        _check_start_arguments(source_path, attachment_id, output_format, output_schema)
        schema = _schema_text(output_schema)
        variables_body = _variables_body(variables)
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )

        if source_path is not None:
            attachment_id = await self._attachments_service.upload_async(
                name=Path(source_path).name,
                source_path=source_path,
                folder_key=resolved_folder_key,
            )
        spec = self._run_once_spec(
            folder_key=resolved_folder_key,
            attachment_id=str(attachment_id),
            prompt=prompt,
            output_format=output_format,
            output_schema=schema,
            variables=variables_body,
            model=model,
            page_range=page_range,
        )
        assert isinstance(spec.json, dict)
        run = await self._start_run_once_async(spec.json, resolved_folder_key)
        run.attachment_id = str(attachment_id)
        return run

    # --- retrieve ---

    @traced(name="summarization_retrieve", run_type="uipath")
    def retrieve(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Read a Summarize run's status, without waiting for it.

        Args:
            run_id (str): The run's id, from `start`.
            folder_key (Optional[str]): The key of the folder the run is in.
            folder_path (Optional[str]): The path of the folder the run is in.

        Returns:
            SummarizationRun: The run as ECS reports it now.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        response = self.request(
            "GET", _run_url(run_id), headers=self._headers(resolved_folder_key)
        )
        return SummarizationRun.model_validate(response.json())

    @traced(name="summarization_retrieve_async", run_type="uipath")
    async def retrieve_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously read a Summarize run's status, without waiting for it.

        See `retrieve` for the arguments and return value.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            "GET", _run_url(run_id), headers=self._headers(resolved_folder_key)
        )
        return SummarizationRun.model_validate(response.json())

    # --- retrieve_result ---

    def _read_output(self, run_id: str, folder_key: str) -> Any:
        """Download the JSON output a finished run published."""
        headers = self._headers(folder_key)
        access = self.request(
            "GET", _run_url(run_id, "/getreaduri"), headers=headers
        ).json()
        uri, proxied = self._read_uri(run_id, access)
        if proxied:
            try:
                response = self.request(
                    "GET", uri, headers=headers, follow_redirects=False
                )
            except EnrichedException as e:
                _refuse_redirect(run_id, e)
                raise
        else:
            # A signed storage URI is read with no credentials.
            with httpx.Client(**get_httpx_client_kwargs()) as client:
                response = client.get(uri)
                response.raise_for_status()
        return _parse_output(run_id, response)

    async def _read_output_async(self, run_id: str, folder_key: str) -> Any:
        """Asynchronous version of `_read_output`."""
        headers = self._headers(folder_key)
        access = (
            await self.request_async(
                "GET", _run_url(run_id, "/getreaduri"), headers=headers
            )
        ).json()
        uri, proxied = self._read_uri(run_id, access)
        if proxied:
            try:
                response = await self.request_async(
                    "GET", uri, headers=headers, follow_redirects=False
                )
            except EnrichedException as e:
                _refuse_redirect(run_id, e)
                raise
        else:
            async with httpx.AsyncClient(**get_httpx_client_kwargs()) as client:
                response = await client.get(uri)
                response.raise_for_status()
        return _parse_output(run_id, response)

    def _finished_run(
        self, run_id: str, folder_key: str, timeout: float, run_name: str
    ) -> SummarizationRun:
        """Poll a run until it finishes, and return it if it succeeded.

        `timeout=0` checks once. Checks are `polling_interval` apart, and none
        starts after the deadline.
        """
        deadline = time.monotonic() + timeout
        while True:
            run = self.retrieve(run_id, folder_key=folder_key)
            if run.is_finished:
                _require_successful(run, run_name)
                return run
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(
                    run_id, run.status, timeout, run_name=run_name
                )
            time.sleep(min(self.polling_interval, remaining))

    async def _finished_run_async(
        self, run_id: str, folder_key: str, timeout: float, run_name: str
    ) -> SummarizationRun:
        """Asynchronous version of `_finished_run`."""
        deadline = time.monotonic() + timeout
        while True:
            run = await self.retrieve_async(run_id, folder_key=folder_key)
            if run.is_finished:
                _require_successful(run, run_name)
                return run
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(
                    run_id, run.status, timeout, run_name=run_name
                )
            await asyncio.sleep(min(self.polling_interval, remaining))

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
            OperationFailedException: If the run failed or was cancelled.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self.retrieve(run_id, folder_key=resolved_folder_key)
        _require_successful(run, _RUN_NAME)
        return _to_summary(run, self._read_output(run_id, resolved_folder_key))

    @traced(name="summarization_retrieve_result_async", run_type="uipath")
    async def retrieve_result_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Summary:
        """Asynchronously read the summary of a finished Summarize run, without waiting for it.

        See `retrieve_result` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self.retrieve_async(run_id, folder_key=resolved_folder_key)
        _require_successful(run, _RUN_NAME)
        return _to_summary(
            run, await self._read_output_async(run_id, resolved_folder_key)
        )

    # --- wait ---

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
            OperationFailedException: If the run failed or was cancelled.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self._finished_run(run_id, resolved_folder_key, timeout, _RUN_NAME)
        return _to_summary(run, self._read_output(run_id, resolved_folder_key))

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

        See `wait` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self._finished_run_async(
            run_id, resolved_folder_key, timeout, _RUN_NAME
        )
        return _to_summary(
            run, await self._read_output_async(run_id, resolved_folder_key)
        )

    # --- summarize ---

    @traced(name="summarization_summarize", run_type="uipath")
    def summarize(
        self,
        *,
        prompt: str,
        source_path: Optional[str] = None,
        attachment_id: Optional[Union[str, uuid.UUID]] = None,
        output_format: SummaryFormat = SummaryFormat.MARKDOWN,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        variables: Optional[Mapping[str, str]] = None,
        model: Optional[str] = None,
        page_range: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Summary:
        """Summarize a document: start a run, wait for it, and read its summary.

        See `start` for the run's arguments. If the wait runs out, the run
        keeps going: catch `SummarizationTimeoutError` and call `wait` with
        its `run_id` instead of calling `summarize` again.

        Args:
            prompt (str): What the summary is for and what it covers.
            source_path (Optional[str]): A local file to summarize.
            attachment_id (Optional[Union[str, uuid.UUID]]): An Orchestrator attachment to summarize.
            output_format (SummaryFormat): The summary's format. Defaults to Markdown.
            output_schema (Union[str, Mapping[str, Any], None]): A JSON Schema; needs `SummaryFormat.JSON`.
            variables (Optional[Mapping[str, str]]): A value for each `{{name}}` placeholder.
            model (Optional[str]): A model to use instead of Summarize's default.
            page_range (Optional[str]): The pages to summarize, for example `1-3,5`.
            timeout (float): Seconds to wait for the run. Defaults to 600.
            folder_key (Optional[str]): The key of the folder to run in.
            folder_path (Optional[str]): The path of the folder to run in.

        Returns:
            Summary: The summary and its citations.

        Raises:
            ValueError: If the arguments do not make a valid run, or no folder is known.
            SummarizationNotEnabledError: If Summarize is not turned on for the tenant.
            SummarizationTimeoutError: If the run is still running after `timeout`.
            OperationFailedException: If the run failed or was cancelled.

        Examples:
            ```python
            from uipath.platform import UiPath
            from uipath.platform.summarization import SummaryFormat

            sdk = UiPath()
            summary = sdk.summarization.summarize(
                prompt="Report the vendor and the total for {{customer}}.",
                source_path="invoice.pdf",
                output_format=SummaryFormat.JSON,
                output_schema={
                    "type": "object",
                    "properties": {
                        "vendorName": {"type": "string"},
                        "invoiceTotal": {"type": "number"},
                    },
                },
                variables={"customer": "Contoso"},
                folder_path="Finance",
            )
            print(summary.summary["vendorName"])
            for citation in summary.citations:
                print(citation.path, citation.pages)
            ```
        """
        _check_start_arguments(source_path, attachment_id, output_format, output_schema)
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self.start(
            prompt=prompt,
            source_path=source_path,
            attachment_id=attachment_id,
            output_format=output_format,
            output_schema=output_schema,
            variables=variables,
            model=model,
            page_range=page_range,
            folder_key=resolved_folder_key,
        )
        return self.wait(run.run_id, timeout=timeout, folder_key=resolved_folder_key)

    @traced(name="summarization_summarize_async", run_type="uipath")
    async def summarize_async(
        self,
        *,
        prompt: str,
        source_path: Optional[str] = None,
        attachment_id: Optional[Union[str, uuid.UUID]] = None,
        output_format: SummaryFormat = SummaryFormat.MARKDOWN,
        output_schema: Union[str, Mapping[str, Any], None] = None,
        variables: Optional[Mapping[str, str]] = None,
        model: Optional[str] = None,
        page_range: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Summary:
        """Asynchronously summarize a document: start a run, wait for it, and read its summary.

        See `summarize` for the arguments, return value and errors.
        """
        _check_start_arguments(source_path, attachment_id, output_format, output_schema)
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self.start_async(
            prompt=prompt,
            source_path=source_path,
            attachment_id=attachment_id,
            output_format=output_format,
            output_schema=output_schema,
            variables=variables,
            model=model,
            page_range=page_range,
            folder_key=resolved_folder_key,
        )
        return await self.wait_async(
            run.run_id, timeout=timeout, folder_key=resolved_folder_key
        )

    # --- Judge and checklist drafting ---

    def _start_run_once(
        self, body: Dict[str, Any], folder_key: str
    ) -> SummarizationRun:
        try:
            response = self.request(
                "POST",
                _ecs_url("processors/runonce"),
                json=body,
                headers=self._headers(folder_key),
            )
        except EnrichedException as e:
            not_enabled = _not_enabled(e)
            if not_enabled is not None:
                raise not_enabled from e
            raise
        return SummarizationRun.model_validate(response.json())

    async def _start_run_once_async(
        self, body: Dict[str, Any], folder_key: str
    ) -> SummarizationRun:
        try:
            response = await self.request_async(
                "POST",
                _ecs_url("processors/runonce"),
                json=body,
                headers=self._headers(folder_key),
            )
        except EnrichedException as e:
            not_enabled = _not_enabled(e)
            if not_enabled is not None:
                raise not_enabled from e
            raise
        return SummarizationRun.model_validate(response.json())

    @staticmethod
    def _judge_body(
        summary_run_id: str,
        bucket: str,
        checklist: Dict[str, Any],
        prompt: Optional[str],
        coverage_threshold: Optional[float],
        faithfulness_threshold: Optional[float],
        model: Optional[str],
    ) -> Dict[str, Any]:
        settings: Dict[str, Any] = {"checklist": checklist}
        if coverage_threshold is not None:
            settings["coverageThreshold"] = coverage_threshold
        if faithfulness_threshold is not None:
            settings["faithfulnessThreshold"] = faithfulness_threshold
        sections = sections_from_prompt(prompt) if prompt is not None else []
        if sections:
            settings["summarySections"] = sections_body(sections)
        processor: Dict[str, Any] = {
            "@odata.type": JUDGE_REQUEST_TYPE,
            "summaryRunId": summary_run_id,
            # ECS takes the judge's settings as a JSON string.
            "judgeSettings": json.dumps(settings),
        }
        if model is not None:
            processor["modelOverride"] = model
        return {"processor": processor, "digitizerBucketId": bucket}

    @staticmethod
    def _draft_body(
        run_ids: List[str], bucket: str, prompt: Optional[str], model: Optional[str]
    ) -> Dict[str, Any]:
        processor: Dict[str, Any] = {
            "@odata.type": DRAFT_REQUEST_TYPE,
            "model": model or DEFAULT_DRAFTING_MODEL,
            "runIds": run_ids,
        }
        if prompt is not None:
            processor["prompt"] = prompt
            sections = sections_from_prompt(prompt)
            if sections:
                processor["sections"] = sections_body(sections)
        # The drafter reads the first run's digitization; every run is of one document.
        return {"processor": processor, "digitizerBucketId": bucket}

    @traced(name="summarization_start_judgement", run_type="uipath")
    def start_judgement(
        self,
        summary_run_id: str,
        *,
        checklist: Union[Checklist, Mapping[str, Any]],
        prompt: Optional[str] = None,
        coverage_threshold: Optional[float] = None,
        faithfulness_threshold: Optional[float] = None,
        model: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Start judging a finished summary against a checklist, without waiting.

        The judge reads the pages the Summarize run read, so the document is
        not uploaded or digitized again. Every call starts a new judge run.

        Args:
            summary_run_id (str): The id of a successful Summarize run.
            checklist (Union[Checklist, Mapping[str, Any]]): What a good summary
                says, never says, and how it is written, for example a
                reviewed `draft_checklist` result.
            prompt (Optional[str]): The prompt the summary was written from.
                Its Markdown headings become the sections the judge checks
                the summary's structure against.
            coverage_threshold (Optional[float]): The coverage, from 0 to 1,
                a summary needs to pass. Defaults to the judge's own.
            faithfulness_threshold (Optional[float]): The faithfulness, from
                0 to 1, a summary needs to pass. Defaults to the judge's own.
            model (Optional[str]): A model to judge with instead of the default.
            folder_key (Optional[str]): The key of the folder the Summarize run is in.
            folder_path (Optional[str]): The path of the folder the Summarize run is in.

        Returns:
            SummarizationRun: The judge run that was started.

        Raises:
            ValueError: If the checklist cannot be read, or the run is not a
                successful Summarize run.
            SummarizationNotEnabledError: If Summarize is not turned on for the tenant.
        """
        body_checklist = checklist_body(checklist)
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        summary_run = self.retrieve(summary_run_id, folder_key=resolved_folder_key)
        body = self._judge_body(
            summary_run_id,
            summary_bucket(summary_run),
            body_checklist,
            prompt,
            coverage_threshold,
            faithfulness_threshold,
            model,
        )
        return self._start_run_once(body, resolved_folder_key)

    @traced(name="summarization_start_judgement_async", run_type="uipath")
    async def start_judgement_async(
        self,
        summary_run_id: str,
        *,
        checklist: Union[Checklist, Mapping[str, Any]],
        prompt: Optional[str] = None,
        coverage_threshold: Optional[float] = None,
        faithfulness_threshold: Optional[float] = None,
        model: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously start judging a finished summary against a checklist.

        See `start_judgement` for the arguments, return value and errors.
        """
        body_checklist = checklist_body(checklist)
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        summary_run = await self.retrieve_async(
            summary_run_id, folder_key=resolved_folder_key
        )
        body = self._judge_body(
            summary_run_id,
            summary_bucket(summary_run),
            body_checklist,
            prompt,
            coverage_threshold,
            faithfulness_threshold,
            model,
        )
        return await self._start_run_once_async(body, resolved_folder_key)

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
            OperationFailedException: If the run failed or was cancelled.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self.retrieve(run_id, folder_key=resolved_folder_key)
        _require_successful(run, _JUDGE_RUN_NAME)
        return to_judgement(run, self._read_output(run_id, resolved_folder_key))

    @traced(name="summarization_retrieve_judgement_async", run_type="uipath")
    async def retrieve_judgement_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Judgement:
        """Asynchronously read the judgement of a finished judge run.

        See `retrieve_judgement` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self.retrieve_async(run_id, folder_key=resolved_folder_key)
        _require_successful(run, _JUDGE_RUN_NAME)
        return to_judgement(
            run, await self._read_output_async(run_id, resolved_folder_key)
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
            OperationFailedException: If the run failed or was cancelled.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self._finished_run(run_id, resolved_folder_key, timeout, _JUDGE_RUN_NAME)
        return to_judgement(run, self._read_output(run_id, resolved_folder_key))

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

        See `wait_judgement` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self._finished_run_async(
            run_id, resolved_folder_key, timeout, _JUDGE_RUN_NAME
        )
        return to_judgement(
            run, await self._read_output_async(run_id, resolved_folder_key)
        )

    @traced(name="summarization_judge", run_type="uipath")
    def judge(
        self,
        summary_run_id: str,
        *,
        checklist: Union[Checklist, Mapping[str, Any]],
        prompt: Optional[str] = None,
        coverage_threshold: Optional[float] = None,
        faithfulness_threshold: Optional[float] = None,
        model: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Judgement:
        """Judge a finished summary against a checklist, and wait for the judgement.

        See `start_judgement` for the arguments. Pass the `prompt` the summary
        was written from, so the judge checks the summary's sections. If the
        wait runs out, call `wait_judgement` with the error's `run_id` instead
        of judging again.

        Args:
            summary_run_id (str): The id of a successful Summarize run.
            checklist (Union[Checklist, Mapping[str, Any]]): The checklist to judge against.
            prompt (Optional[str]): The prompt the summary was written from.
            coverage_threshold (Optional[float]): The coverage a summary needs to pass.
            faithfulness_threshold (Optional[float]): The faithfulness a summary needs to pass.
            model (Optional[str]): A model to judge with instead of the default.
            timeout (float): Seconds to wait for the judge run. Defaults to 600.
            folder_key (Optional[str]): The key of the folder the Summarize run is in.
            folder_path (Optional[str]): The path of the folder the Summarize run is in.

        Returns:
            Judgement: Whether the summary passed, its scores, and the ids of what failed.

        Raises:
            ValueError: If the checklist cannot be read, or the run is not a
                successful Summarize run.
            SummarizationNotEnabledError: If Summarize is not turned on for the tenant.
            SummarizationTimeoutError: If the judge run is still running after `timeout`.
            OperationFailedException: If the judge run failed or was cancelled.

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
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self.start_judgement(
            summary_run_id,
            checklist=checklist,
            prompt=prompt,
            coverage_threshold=coverage_threshold,
            faithfulness_threshold=faithfulness_threshold,
            model=model,
            folder_key=resolved_folder_key,
        )
        return self.wait_judgement(
            run.run_id, timeout=timeout, folder_key=resolved_folder_key
        )

    @traced(name="summarization_judge_async", run_type="uipath")
    async def judge_async(
        self,
        summary_run_id: str,
        *,
        checklist: Union[Checklist, Mapping[str, Any]],
        prompt: Optional[str] = None,
        coverage_threshold: Optional[float] = None,
        faithfulness_threshold: Optional[float] = None,
        model: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Judgement:
        """Asynchronously judge a finished summary against a checklist, and wait.

        See `judge` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self.start_judgement_async(
            summary_run_id,
            checklist=checklist,
            prompt=prompt,
            coverage_threshold=coverage_threshold,
            faithfulness_threshold=faithfulness_threshold,
            model=model,
            folder_key=resolved_folder_key,
        )
        return await self.wait_judgement_async(
            run.run_id, timeout=timeout, folder_key=resolved_folder_key
        )

    @traced(name="summarization_start_checklist_draft", run_type="uipath")
    def start_checklist_draft(
        self,
        run_ids: List[str],
        *,
        prompt: Optional[str] = None,
        model: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Start drafting a checklist from finished Summarize runs, without waiting.

        The drafter reads the runs' summaries and the document's pages, and
        writes the key facts and rubric a good summary meets. It writes no
        forbidden claims: a person adds those when reviewing the draft.

        Args:
            run_ids (List[str]): One to five successful Summarize runs, all of
                the same document. More runs give the drafter more to compare.
            prompt (Optional[str]): The prompt the summaries were written from.
                The drafter takes its rubric from it and places each fact
                under one of its Markdown headings.
            model (Optional[str]): A model to draft with. Defaults to Summarize's own.
            folder_key (Optional[str]): The key of the folder the runs are in.
            folder_path (Optional[str]): The path of the folder the runs are in.

        Returns:
            SummarizationRun: The drafting run that was started.

        Raises:
            ValueError: If there are no runs or more than five, or one is not a
                successful Summarize run.
            SummarizationNotEnabledError: If Summarize is not turned on for the tenant.
        """
        unique_run_ids = drafting_run_ids(run_ids)
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        buckets = [
            summary_bucket(self.retrieve(run_id, folder_key=resolved_folder_key))
            for run_id in unique_run_ids
        ]
        body = self._draft_body(unique_run_ids, buckets[0], prompt, model)
        return self._start_run_once(body, resolved_folder_key)

    @traced(name="summarization_start_checklist_draft_async", run_type="uipath")
    async def start_checklist_draft_async(
        self,
        run_ids: List[str],
        *,
        prompt: Optional[str] = None,
        model: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> SummarizationRun:
        """Asynchronously start drafting a checklist from finished Summarize runs.

        See `start_checklist_draft` for the arguments, return value and errors.
        """
        unique_run_ids = drafting_run_ids(run_ids)
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        runs = await asyncio.gather(
            *(
                self.retrieve_async(run_id, folder_key=resolved_folder_key)
                for run_id in unique_run_ids
            )
        )
        buckets = [summary_bucket(run) for run in runs]
        body = self._draft_body(unique_run_ids, buckets[0], prompt, model)
        return await self._start_run_once_async(body, resolved_folder_key)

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
            OperationFailedException: If the run failed or was cancelled.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self.retrieve(run_id, folder_key=resolved_folder_key)
        _require_successful(run, _DRAFT_RUN_NAME)
        return to_checklist_draft(run, self._read_output(run_id, resolved_folder_key))

    @traced(name="summarization_retrieve_checklist_draft_async", run_type="uipath")
    async def retrieve_checklist_draft_async(
        self,
        run_id: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> ChecklistDraft:
        """Asynchronously read the checklist a finished drafting run wrote.

        See `retrieve_checklist_draft` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self.retrieve_async(run_id, folder_key=resolved_folder_key)
        _require_successful(run, _DRAFT_RUN_NAME)
        return to_checklist_draft(
            run, await self._read_output_async(run_id, resolved_folder_key)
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
            OperationFailedException: If the run failed or was cancelled.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self._finished_run(run_id, resolved_folder_key, timeout, _DRAFT_RUN_NAME)
        return to_checklist_draft(run, self._read_output(run_id, resolved_folder_key))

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

        See `wait_checklist_draft` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self._finished_run_async(
            run_id, resolved_folder_key, timeout, _DRAFT_RUN_NAME
        )
        return to_checklist_draft(
            run, await self._read_output_async(run_id, resolved_folder_key)
        )

    @traced(name="summarization_draft_checklist", run_type="uipath")
    def draft_checklist(
        self,
        run_ids: List[str],
        *,
        prompt: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> ChecklistDraft:
        """Draft a checklist from finished Summarize runs, and wait for it.

        See `start_checklist_draft` for the arguments. Have a person review the
        draft, and add forbidden claims, before judging with it. If the wait
        runs out, call `wait_checklist_draft` with the error's `run_id`.

        Args:
            run_ids (List[str]): One to five successful Summarize runs of the same document.
            prompt (Optional[str]): The prompt the summaries were written from.
            model (Optional[str]): A model to draft with. Defaults to Summarize's own.
            timeout (float): Seconds to wait for the drafting run. Defaults to 600.
            folder_key (Optional[str]): The key of the folder the runs are in.
            folder_path (Optional[str]): The path of the folder the runs are in.

        Returns:
            ChecklistDraft: The drafted checklist, for a person to review.

        Raises:
            ValueError: If there are no runs or more than five, or one is not a
                successful Summarize run.
            SummarizationNotEnabledError: If Summarize is not turned on for the tenant.
            SummarizationTimeoutError: If the drafting run is still running after `timeout`.
            OperationFailedException: If the drafting run failed or was cancelled.
        """
        resolved_folder_key = self._resolve_folder_key(folder_key, folder_path)
        run = self.start_checklist_draft(
            run_ids, prompt=prompt, model=model, folder_key=resolved_folder_key
        )
        return self.wait_checklist_draft(
            run.run_id, timeout=timeout, folder_key=resolved_folder_key
        )

    @traced(name="summarization_draft_checklist_async", run_type="uipath")
    async def draft_checklist_async(
        self,
        run_ids: List[str],
        *,
        prompt: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> ChecklistDraft:
        """Asynchronously draft a checklist from finished Summarize runs, and wait.

        See `draft_checklist` for the arguments, return value and errors.
        """
        resolved_folder_key = await self._resolve_folder_key_async(
            folder_key, folder_path
        )
        run = await self.start_checklist_draft_async(
            run_ids, prompt=prompt, model=model, folder_key=resolved_folder_key
        )
        return await self.wait_checklist_draft_async(
            run.run_id, timeout=timeout, folder_key=resolved_folder_key
        )
