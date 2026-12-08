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
from .summarization import (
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


def _require_successful(run: SummarizationRun) -> None:
    if run.is_successful:
        return
    if run.is_finished:
        raise OperationFailedException(
            operation_id=run.run_id,
            status=run.status,
            error=run.failure_reason or "ECS gave no reason.",
            operation_name=_RUN_NAME,
        )
    raise OperationNotCompleteException(
        operation_id=run.run_id, status=run.status, operation_name=_RUN_NAME
    )


def _parse_output(run_id: str, response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as e:
        raise ValueError(f"The output of {_RUN_NAME} '{run_id}' is not JSON.") from e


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
        try:
            response = self.request(
                spec.method, spec.endpoint, json=spec.json, headers=spec.headers
            )
        except EnrichedException as e:
            not_enabled = _not_enabled(e)
            if not_enabled is not None:
                raise not_enabled from e
            raise
        run = SummarizationRun.model_validate(response.json())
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
        try:
            response = await self.request_async(
                spec.method, spec.endpoint, json=spec.json, headers=spec.headers
            )
        except EnrichedException as e:
            not_enabled = _not_enabled(e)
            if not_enabled is not None:
                raise not_enabled from e
            raise
        run = SummarizationRun.model_validate(response.json())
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

    def _read_summary(self, run: SummarizationRun, folder_key: str) -> Summary:
        headers = self._headers(folder_key)
        access = self.request(
            "GET", _run_url(run.run_id, "/getreaduri"), headers=headers
        ).json()
        uri, proxied = self._read_uri(run.run_id, access)
        if proxied:
            try:
                response = self.request(
                    "GET", uri, headers=headers, follow_redirects=False
                )
            except EnrichedException as e:
                # A proxied read carries the caller's token, so a redirect is
                # refused rather than followed.
                if 300 <= e.status_code < 400:
                    raise ValueError(
                        f"The output of run '{run.run_id}' redirected to another "
                        "location, so the SDK will not send its token there."
                    ) from e
                raise
        else:
            # A signed storage URI is read with no credentials.
            with httpx.Client(**get_httpx_client_kwargs()) as client:
                response = client.get(uri)
                response.raise_for_status()
        return _to_summary(run, _parse_output(run.run_id, response))

    async def _read_summary_async(
        self, run: SummarizationRun, folder_key: str
    ) -> Summary:
        headers = self._headers(folder_key)
        access = (
            await self.request_async(
                "GET", _run_url(run.run_id, "/getreaduri"), headers=headers
            )
        ).json()
        uri, proxied = self._read_uri(run.run_id, access)
        if proxied:
            try:
                response = await self.request_async(
                    "GET", uri, headers=headers, follow_redirects=False
                )
            except EnrichedException as e:
                # A proxied read carries the caller's token, so a redirect is
                # refused rather than followed.
                if 300 <= e.status_code < 400:
                    raise ValueError(
                        f"The output of run '{run.run_id}' redirected to another "
                        "location, so the SDK will not send its token there."
                    ) from e
                raise
        else:
            async with httpx.AsyncClient(**get_httpx_client_kwargs()) as client:
                response = await client.get(uri)
                response.raise_for_status()
        return _to_summary(run, _parse_output(run.run_id, response))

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
        _require_successful(run)
        return self._read_summary(run, resolved_folder_key)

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
        _require_successful(run)
        return await self._read_summary_async(run, resolved_folder_key)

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
        deadline = time.monotonic() + timeout
        while True:
            run = self.retrieve(run_id, folder_key=resolved_folder_key)
            if run.is_finished:
                _require_successful(run)
                return self._read_summary(run, resolved_folder_key)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(run_id, run.status, timeout)
            # Never sleep past the deadline, so no check starts after it.
            time.sleep(min(self.polling_interval, remaining))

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
        deadline = time.monotonic() + timeout
        while True:
            run = await self.retrieve_async(run_id, folder_key=resolved_folder_key)
            if run.is_finished:
                _require_successful(run)
                return await self._read_summary_async(run, resolved_folder_key)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SummarizationTimeoutError(run_id, run.status, timeout)
            await asyncio.sleep(min(self.polling_interval, remaining))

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
