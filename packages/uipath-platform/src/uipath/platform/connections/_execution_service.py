"""Running a connector activity or a vendor HTTP request through a connection."""

import time
import uuid
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

import anyio
from httpx import Response, TransportError
from uipath.core.tracing import traced

from ..common._base_service import BaseService, _inject_trace_context
from ..common._bindings import resource_override
from ..common._config import UiPathConfig, resolve_execution_type
from ..common._folder_context import header_folder
from ..common._service_url_overrides import (
    inject_routing_headers,
    resolve_service_url,
)
from ..common._span_utils import ExecutionType
from ..common._user_agent import user_agent_value
from ..common.retry import (
    RETRYABLE_STATUS_CODES,
    exponential_backoff_with_jitter,
    parse_retry_after,
)
from ..constants import HEADER_USER_AGENT
from . import _execution as _exec
from .execution_types import (
    ExecuteActivityResult,
    ExecuteFile,
    ExecuteHttpResult,
    ExecuteResult,
)

HEADER_ORIGINATOR = "x-uipath-originator"
HEADER_SOURCE = "x-uipath-source"
# Sent on outbound Integration Service activity invocations so GenAI activities
# can be stitched back to the parent job for licensing attribution.
HEADER_ACTIVITY_JOB_ID = "x-uipath-job-id"
_ORIGINATOR_VALUE = "uipath-python"

# The automation that makes an Integration Service call. Integration Service applies
# its access policies to this automation (an Agent and its process key).
HEADER_IS_EXECUTABLE_TYPE = "x-uipath-is-executable-type"
HEADER_IS_EXECUTABLE_ID = "x-uipath-is-executable-id"
EXECUTABLE_HEADERS = frozenset({HEADER_IS_EXECUTABLE_TYPE, HEADER_IS_EXECUTABLE_ID})
_EXECUTABLE_TYPE_AGENT = "Agent"


def executable_headers() -> dict[str, str]:
    """The executable headers of an Integration Service call from a deployed job.

    The SDK sends both headers or neither. It sends them only for a deployed
    Orchestrator job: the run has a job key, it is not a debug run, and its
    process key is a GUID. The values come from the job's environment, never
    from the caller's input. A local run or a debug run sends no headers, as
    Maestro and agents-api do.
    """
    if not UiPathConfig.job_key or resolve_execution_type() != ExecutionType.RUNTIME:
        return {}
    try:
        process_key = uuid.UUID((UiPathConfig.process_uuid or "").strip())
    except ValueError:
        return {}
    return {
        HEADER_IS_EXECUTABLE_TYPE: _EXECUTABLE_TYPE_AGENT,
        # The canonical form: Integration Service reads only a hyphenated GUID.
        HEADER_IS_EXECUTABLE_ID: str(process_key),
    }


# Statuses of the Integration Service call that an opted-in retry sends again.
_EXECUTE_RETRYABLE_STATUS_CODES = RETRYABLE_STATUS_CODES | {500}
_EXECUTE_INITIAL_BACKOFF = 0.5
_EXECUTE_MAX_BACKOFF = 10.0


# The arguments of an execute call that are safe to record in a trace. The body,
# headers, query parameters and files can carry secrets or personal data.
_TRACED_INPUTS = frozenset(
    {
        "connection_id",
        "object_name",
        "method",
        "connector_version",
        "connector_key",
        "script_ref",
        "folder_key",
        "folder_path",
        "file_response",
        "max_records",
        "max_retries",
        "retry_methods",
        "timeout",
    }
)


def _is_set(value: Any) -> bool:
    """True when the caller set an option to something that asks for work.

    That is anything but None, False or an empty list.
    """
    if value is None or value is False:
        return False
    return not isinstance(value, (list, tuple)) or len(value) > 0


def _assert_engine_options(
    v3_only: dict[str, Any], v4_only: dict[str, Any], on_v4: bool, caller: str
) -> None:
    """Refuse the options the engine in use cannot honour, so none is dropped silently."""
    refused = [
        name
        for name, value in (v3_only if on_v4 else v4_only).items()
        if _is_set(value)
    ]
    if not refused:
        return
    engine = "on a version 4 connector" if on_v4 else "without a version 4 connector"
    verb = "is" if len(refused) == 1 else "are"
    raise ValueError(f"{', '.join(refused)} {verb} not supported by {caller} {engine}")


def _traced_inputs(inputs: Any) -> dict[str, Any]:
    """Keep only the non-sensitive arguments of an execute call in the trace."""
    if not isinstance(inputs, dict):
        return {}
    traced_inputs = {
        key: value for key, value in inputs.items() if key in _TRACED_INPUTS
    }
    url = inputs.get("url")
    if isinstance(url, str):
        # Scheme, host and path only: a query string or userinfo can hold a secret
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            origin = f"{parts.scheme}://{host}" if parts.scheme and host else ""
            traced_inputs["url"] = f"{origin}{parts.path}"
        except ValueError:
            traced_inputs["url"] = "<unreadable url>"
    return traced_inputs


class ConnectionExecutionMixin(BaseService):
    """The execute methods of `ConnectionsService` (`sdk.connections`).

    Runs a connector activity (`execute_activity`) or sends a raw HTTP request
    to the vendor behind a connection (`execute_http`). Neither raises on a
    non-2xx response: the result carries the status and the vendor's body.

    `ConnectionsService.invoke_activity` runs an activity from its
    `ActivityMetadata` and raises on a non-2xx response. Use `execute_activity`
    when you have the connector object name, or need paging, files or the
    response envelope.
    """

    @resource_override(
        "connection",
        resource_identifier="connection_id",
        folder_identifier="folder_key",
    )
    @traced(
        name="connections_execute_activity",
        run_type="uipath",
        input_processor=_traced_inputs,
        hide_output=True,
    )
    def execute_activity(
        self,
        connection_id: str,
        object_name: str,
        method: str = "GET",
        *,
        body: Any = None,
        query_params: dict[str, str] | None = None,
        files: Sequence[ExecuteFile] | None = None,
        body_part_name: str | None = None,
        url_input_fields: Sequence[str] | None = None,
        file_response: bool = False,
        max_records: int | None = None,
        connector_version: str | None = None,
        connector_key: str | None = None,
        script_ref: str | None = None,
        headers: dict[str, str] | None = None,
        folder_key: str | None = None,
        folder_path: str | None = None,
        max_retries: int = 0,
        retry_methods: Sequence[str] | None = None,
        timeout: float | None = None,
    ) -> ExecuteActivityResult:
        """Run a connector activity: one operation on a connector object.

        Calls `elements_/v3/element/instances/{connection_id}/{object_name}`, or
        the version 4 engine when `connector_version` is 4 or later, and adds
        what a connector activity needs: body keys given as paths, file upload
        and download, paging, and query parameters that take a URL.

        Unlike most SDK methods, **this does not raise on a non-2xx response**.
        The full HTTP envelope is returned so the caller can read the
        connector's error body. Check `ok` and `status`.

        Preview: this method is experimental and may change.

        Args:
            connection_id: The connection's id.
            object_name: Connector object name, e.g. `tickets`. May be a
                multi-segment path such as `curated_get_issue/ABC-1`.
            method: HTTP method: `GET`, `POST`, `PUT`, `PATCH` or `DELETE`.
            body: Body for `POST`, `PUT` or `PATCH`, sent as JSON. A top-level
                key of a dict can be a path: `{"fields.summary": "x"}` is sent
                as `{"fields": {"summary": "x"}}`. A path can address an array
                item (`items[0].name`) or every item (`items[*].name`). A
                write sent without a body carries `{}`.
            query_params: Query string parameters.
            files: Files to upload. The call is sent as a multipart form with
                one part per file, and a non-empty `body` travels as a JSON
                part named by `body_part_name`.
            body_part_name: Name of the form part that carries `body` when
                `files` is set. Defaults to `body`.
            url_input_fields: Names of the query parameters the connector
                marks as accepting a URL. A listed parameter whose value is an
                http or https URL is sent Base64-encoded.
            file_response: Read a successful response as a file: `body` is
                `bytes` whatever content type the connector reports. Without
                it a file is still detected from the response headers.
            max_records: How many records a `GET` list call should return in
                total. The call follows the connector's pages until it has
                this many records or the list ends. Pass `-1` for every
                record. Without it a single page is returned, with `page` set
                on the result when more records exist. A call that stops with
                records left (the limit was reached, or 1000 pages were
                followed) also sets `page`: continuing from its
                `next_page_token` starts at the next page, so records cut
                from the last page read are not returned again.
            connector_version: Version of the connector behind the connection,
                e.g. `4.0.0`. A connector of version 4 or later runs its
                activities on the version 4 engine (`elements_/v4/execute`),
                and the call is sent there; without a version, or with an
                earlier one, the call uses the version 3 engine. The SDK does
                not look the version up. On the version 4 engine `object_name`
                names the activity's script, and `files`, `body_part_name`,
                `file_response`, `url_input_fields` and `max_records` are
                refused with a `ValueError`.
            connector_key: Key of the connector behind the connection, e.g.
                `uipath-salesforce-slack`. Required on the version 4 engine.
            script_ref: Reference of the script the version 4 engine runs for
                this activity, as the activity's metadata names it. Defaults
                to `object_name`. Refused without a version 4 connector.
            headers: Headers the activity's script reads from the call.
                Refused without a version 4 connector.
            folder_key: Key of the folder the connection is in.
            folder_path: Path of the folder the connection is in. Mutually
                exclusive with `folder_key`.
            max_retries: How many times to send a failed call again. Off by
                default.
            retry_methods: Methods that may be retried. Defaults to the
                idempotent ones (`GET`, `PUT`, `DELETE`): a replayed `POST`
                can create the same record twice.
            timeout: Timeout of a single attempt, in seconds.

        Returns:
            ExecuteActivityResult: The response envelope, whatever its status.

        Raises:
            ValueError: If an argument is missing or invalid.

        Examples:
            >>> result = sdk.connections.execute_activity("<connection-id>", "tickets")
            >>> if result.ok:
            ...     print(result.body)

            >>> sdk.connections.execute_activity(
            ...     "<connection-id>", "tickets", "POST",
            ...     body={"subject": "New ticket", "fields.priority": "high"},
            ... )

            >>> everything = sdk.connections.execute_activity(
            ...     "<connection-id>", "tickets", max_records=-1
            ... )

            >>> # A connector of version 4 or later: pass its version and key
            >>> sdk.connections.execute_activity(
            ...     "<connection-id>", "SendMessageToChannel", "POST",
            ...     connector_version="4.0.0",
            ...     connector_key="uipath-salesforce-slack",
            ...     query_params={"send_as": "bot"},
            ...     body={"channel": "<channel-id>", "messageToSend": "Hello"},
            ... )
        """
        request, limit, on_v4 = self._activity_request(
            connection_id,
            object_name,
            method,
            body=body,
            query_params=query_params,
            files=files,
            body_part_name=body_part_name,
            url_input_fields=url_input_fields,
            file_response=file_response,
            max_records=max_records,
            connector_version=connector_version,
            connector_key=connector_key,
            script_ref=script_ref,
            headers=headers,
            folder_key=folder_key,
            folder_path=folder_path,
            max_retries=max_retries,
            retry_methods=retry_methods,
            timeout=timeout,
        )

        gathering = _exec.PageGathering(
            request, self._send_execute(request), limit, on_v4
        )
        while (following := gathering.next_request()) is not None:
            gathering.add(self._send_execute(following))
        return gathering.result()

    @resource_override(
        "connection",
        resource_identifier="connection_id",
        folder_identifier="folder_key",
    )
    @traced(
        name="connections_execute_activity",
        run_type="uipath",
        input_processor=_traced_inputs,
        hide_output=True,
    )
    async def execute_activity_async(
        self,
        connection_id: str,
        object_name: str,
        method: str = "GET",
        *,
        body: Any = None,
        query_params: dict[str, str] | None = None,
        files: Sequence[ExecuteFile] | None = None,
        body_part_name: str | None = None,
        url_input_fields: Sequence[str] | None = None,
        file_response: bool = False,
        max_records: int | None = None,
        connector_version: str | None = None,
        connector_key: str | None = None,
        script_ref: str | None = None,
        headers: dict[str, str] | None = None,
        folder_key: str | None = None,
        folder_path: str | None = None,
        max_retries: int = 0,
        retry_methods: Sequence[str] | None = None,
        timeout: float | None = None,
    ) -> ExecuteActivityResult:
        """Asynchronously run a connector activity.

        The asynchronous form of `execute_activity`: same arguments, same
        result, and it does not raise on a non-2xx response either.

        Preview: this method is experimental and may change.

        Args:
            connection_id: The connection's id.
            object_name: Connector object name, e.g. `tickets`.
            method: HTTP method: `GET`, `POST`, `PUT`, `PATCH` or `DELETE`.
            body: Body for `POST`, `PUT` or `PATCH`. Top-level keys of a dict
                can be paths, e.g. `fields.summary`.
            query_params: Query string parameters.
            files: Files to upload as a multipart form.
            body_part_name: Name of the form part that carries `body` when
                `files` is set. Defaults to `body`.
            url_input_fields: Names of the query parameters that take a URL.
            file_response: Read a successful response as `bytes`.
            max_records: Total records a `GET` list call should gather across
                pages; `-1` for every record.
            connector_version: Version of the connector behind the connection;
                4 or later selects the version 4 engine.
            connector_key: Key of the connector behind the connection.
                Required on the version 4 engine.
            script_ref: Reference of the script the version 4 engine runs.
                Defaults to `object_name`. Refused without a version 4
                connector.
            headers: Headers the activity's script reads. Refused without a
                version 4 connector.
            folder_key: Key of the folder the connection is in.
            folder_path: Path of the folder the connection is in.
            max_retries: How many times to send a failed call again.
            retry_methods: Methods that may be retried.
            timeout: Timeout of a single attempt, in seconds.

        Returns:
            ExecuteActivityResult: The response envelope, whatever its status.

        Raises:
            ValueError: If an argument is missing or invalid.

        Examples:
            >>> result = await sdk.connections.execute_activity_async(
            ...     "<connection-id>", "tickets"
            ... )
        """
        request, limit, on_v4 = self._activity_request(
            connection_id,
            object_name,
            method,
            body=body,
            query_params=query_params,
            files=files,
            body_part_name=body_part_name,
            url_input_fields=url_input_fields,
            file_response=file_response,
            max_records=max_records,
            connector_version=connector_version,
            connector_key=connector_key,
            script_ref=script_ref,
            headers=headers,
            folder_key=folder_key,
            folder_path=folder_path,
            max_retries=max_retries,
            retry_methods=retry_methods,
            timeout=timeout,
        )

        gathering = _exec.PageGathering(
            request, await self._send_execute_async(request), limit, on_v4
        )
        while (following := gathering.next_request()) is not None:
            gathering.add(await self._send_execute_async(following))
        return gathering.result()

    @resource_override(
        "connection",
        resource_identifier="connection_id",
        folder_identifier="folder_key",
    )
    @traced(
        name="connections_execute_http",
        run_type="uipath",
        input_processor=_traced_inputs,
        hide_output=True,
    )
    def execute_http(
        self,
        connection_id: str,
        url: str,
        method: str = "GET",
        *,
        headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
        body: Any = None,
        folder_key: str | None = None,
        folder_path: str | None = None,
        max_retries: int = 0,
        retry_methods: Sequence[str] | None = None,
        timeout: float | None = None,
    ) -> ExecuteHttpResult:
        """Send an HTTP request to a vendor API through a connection.

        Integration Service adds the connection's authentication, so the
        vendor's key or token never reaches your code. Use this for a vendor
        endpoint the connector has no object for; for a connector object use
        `execute_activity`.

        The result describes the vendor's response: `status`, `headers` and
        `body` are the vendor's. Header names are lowercase, and a header the
        vendor sent more than once is one value, joined with `, `. **This does
        not raise on a non-2xx response**: check `ok`, and `is_vendor_error` to
        tell a vendor error from a call that never reached the vendor.

        A vendor error status, a 429 or 5xx included, is returned as the result
        and is not retried: `max_retries` covers only a failure of the
        Integration Service call that carries the request.

        Preview: this method is experimental and may change.

        Args:
            connection_id: The connection's id.
            url: Vendor URL. A path such as `/v2/tickets` is resolved against
                the connection's base URL.
            method: HTTP method to send to the vendor.
            headers: Headers to send to the vendor. The connection's
                authentication is added for you.
            query_params: Query string parameters to send to the vendor.
            body: Body to send to the vendor. A string is sent as is, and any
                other value as JSON. For a body that is not JSON, pass a
                string and set the matching `Content-Type` header. Bytes and
                files are refused with a `ValueError`.
            folder_key: Key of the folder the connection is in.
            folder_path: Path of the folder the connection is in. Mutually
                exclusive with `folder_key`.
            max_retries: How many times to send a failed call again. Off by
                default. Only a failure of the Integration Service call itself
                is retried; a vendor error status is returned as the result.
            retry_methods: Vendor methods that may be retried. Defaults to the
                idempotent ones, so a `GET` is retried and a `POST` is not.
            timeout: Timeout of a single attempt, in seconds.

        Returns:
            ExecuteHttpResult: The vendor's response, or the Integration
                Service response when the call did not reach the vendor.

        Raises:
            ValueError: If an argument is missing or invalid.

        Examples:
            >>> result = sdk.connections.execute_http("<connection-id>", "/v2/tickets")
            >>> if result.ok:
            ...     print(result.body)
            ... elif result.is_vendor_error:
            ...     print(f"Vendor returned {result.status}: {result.body}")

            >>> sdk.connections.execute_http(
            ...     "<connection-id>", "/v2/tickets", "POST",
            ...     headers={"X-Request-Source": "my-app"},
            ...     query_params={"notify": "true"},
            ...     body={"subject": "New ticket", "priority": "high"},
            ... )
        """
        request = self._http_request(
            connection_id,
            url,
            method,
            headers=headers,
            query_params=query_params,
            body=body,
            folder_key=folder_key,
            folder_path=folder_path,
            max_retries=max_retries,
            retry_methods=retry_methods,
            timeout=timeout,
        )
        return _exec.unwrap_proxy_response(self._send_execute(request))

    @resource_override(
        "connection",
        resource_identifier="connection_id",
        folder_identifier="folder_key",
    )
    @traced(
        name="connections_execute_http",
        run_type="uipath",
        input_processor=_traced_inputs,
        hide_output=True,
    )
    async def execute_http_async(
        self,
        connection_id: str,
        url: str,
        method: str = "GET",
        *,
        headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
        body: Any = None,
        folder_key: str | None = None,
        folder_path: str | None = None,
        max_retries: int = 0,
        retry_methods: Sequence[str] | None = None,
        timeout: float | None = None,
    ) -> ExecuteHttpResult:
        """Asynchronously send an HTTP request to a vendor API through a connection.

        The asynchronous form of `execute_http`: same arguments, same result,
        and it does not raise on a non-2xx response either.

        Preview: this method is experimental and may change.

        Args:
            connection_id: The connection's id.
            url: Vendor URL, or a path resolved against the connection's base
                URL.
            method: HTTP method to send to the vendor.
            headers: Headers to send to the vendor.
            query_params: Query string parameters to send to the vendor.
            body: Body to send to the vendor: a string as is, any other value
                as JSON. Bytes and files are refused.
            folder_key: Key of the folder the connection is in.
            folder_path: Path of the folder the connection is in.
            max_retries: How many times to send a failed call again.
            retry_methods: Vendor methods that may be retried.
            timeout: Timeout of a single attempt, in seconds.

        Returns:
            ExecuteHttpResult: The vendor's response, or the Integration
                Service response when the call did not reach the vendor.

        Raises:
            ValueError: If an argument is missing or invalid.

        Examples:
            >>> result = await sdk.connections.execute_http_async(
            ...     "<connection-id>", "/v2/tickets"
            ... )
        """
        request = self._http_request(
            connection_id,
            url,
            method,
            headers=headers,
            query_params=query_params,
            body=body,
            folder_key=folder_key,
            folder_path=folder_path,
            max_retries=max_retries,
            retry_methods=retry_methods,
            timeout=timeout,
        )
        return _exec.unwrap_proxy_response(await self._send_execute_async(request))

    def _activity_request(
        self,
        connection_id: str,
        object_name: str,
        method: str,
        *,
        body: Any,
        query_params: dict[str, str] | None,
        files: Sequence[ExecuteFile] | None,
        body_part_name: str | None,
        url_input_fields: Sequence[str] | None,
        file_response: bool,
        max_records: int | None,
        connector_version: str | None,
        connector_key: str | None,
        script_ref: str | None,
        headers: dict[str, str] | None,
        folder_key: str | None,
        folder_path: str | None,
        max_retries: int,
        retry_methods: Sequence[str] | None,
        timeout: float | None,
    ) -> tuple[_exec.ExecuteRequest, float | None, bool]:
        """Validate the arguments of `execute_activity` and build its request."""
        caller = "execute_activity"
        if not connection_id:
            raise ValueError(f"connection_id is required for {caller}")
        if not object_name:
            raise ValueError(f"object_name is required for {caller}")
        method = _exec.normalize_method(method, caller)
        limit = _exec.resolve_max_records(max_records, caller)
        if files:
            _exec.validate_files(files, caller)

        if isinstance(body, dict):
            body = _exec.expand_body_paths(body)

        on_v4 = _exec.uses_v4_engine(connector_version)
        _assert_engine_options(
            {
                "files": files,
                "body_part_name": body_part_name,
                "url_input_fields": url_input_fields,
                "file_response": file_response,
                "max_records": max_records,
            },
            {"script_ref": script_ref, "headers": headers},
            on_v4,
            caller,
        )

        if on_v4:
            if not connector_key:
                raise ValueError(
                    f"connector_key is required for {caller} on a version 4 connector"
                )
            v4_request = _exec.ExecuteRequest(
                # The activity always travels in a POST; `method` is the
                # activity's own operation, and the retry settings describe it.
                method="POST",
                endpoint=_exec.ELEMENT_V4_EXECUTE,
                body=_exec.build_v4_activity_manifest(
                    connection_id=connection_id,
                    connector_key=connector_key,
                    script_ref=script_ref or object_name,
                    body=body,
                    query_params=query_params,
                    headers=headers,
                ),
                has_body=True,
                folder_key=folder_key,
                folder_path=folder_path,
                max_retries=max_retries,
                retryable=_exec.is_retryable_method(method, retry_methods),
                timeout=timeout,
            )
            return v4_request, None, True

        writes = method in _exec.BODY_METHODS
        request = _exec.ExecuteRequest(
            method=method,
            endpoint=_exec.activity_endpoint(connection_id, object_name),
            params=_exec.encode_url_inputs(query_params, url_input_fields),
            # Integration Service rejects a write that arrives with no body at all
            body={} if body is None and writes else body,
            has_body=writes and not files,
            files=_exec.build_multipart(files, body, body_part_name) if files else None,
            file_response=file_response,
            folder_key=folder_key,
            folder_path=folder_path,
            max_retries=max_retries,
            retryable=_exec.is_retryable_method(method, retry_methods),
            timeout=timeout,
        )
        return request, limit, False

    def _http_request(
        self,
        connection_id: str,
        url: str,
        method: str,
        *,
        headers: dict[str, str] | None,
        query_params: dict[str, str] | None,
        body: Any,
        folder_key: str | None,
        folder_path: str | None,
        max_retries: int,
        retry_methods: Sequence[str] | None,
        timeout: float | None,
    ) -> _exec.ExecuteRequest:
        """Validate the arguments of `execute_http` and build its request."""
        caller = "execute_http"
        if not connection_id:
            raise ValueError(f"connection_id is required for {caller}")
        if not url:
            raise ValueError(f"url is required for {caller}")
        method = _exec.normalize_method(method, caller)
        vendor_body = _exec.serialize_vendor_body(body, caller)

        return _exec.ExecuteRequest(
            # The vendor request travels in the body of a POST, whatever its own
            # method; the caller's retry settings describe the vendor request.
            method="POST",
            endpoint=_exec.http_request_endpoint(connection_id),
            body=_exec.build_proxy_body(
                method, url, headers, query_params, vendor_body
            ),
            has_body=True,
            folder_key=folder_key,
            folder_path=folder_path,
            max_retries=max_retries,
            retryable=_exec.is_retryable_method(method, retry_methods),
            timeout=timeout,
        )

    def _execute_call(
        self, request: _exec.ExecuteRequest
    ) -> tuple[str, dict[str, Any]]:
        """The URL and httpx arguments of one execute call."""
        headers: dict[str, str] = {
            HEADER_ORIGINATOR: _ORIGINATOR_VALUE,
            HEADER_SOURCE: _ORIGINATOR_VALUE,
            **header_folder(request.folder_key, request.folder_path),
            HEADER_USER_AGENT: user_agent_value("ConnectionsService.execute"),
        }
        if job_key := UiPathConfig.job_key:
            headers[HEADER_ACTIVITY_JOB_ID] = job_key
        headers.update(executable_headers())
        _inject_trace_context(headers)
        # The token of the moment: a renewed one replaces the client's own
        self._add_authorization(headers)

        override = resolve_service_url(request.endpoint)
        if override:
            url = override
            inject_routing_headers(headers)
        else:
            url = self._url.scope_url(request.endpoint, "tenant")

        kwargs: dict[str, Any] = {"headers": headers}
        if request.params:
            kwargs["params"] = request.params
        if request.files:
            kwargs["files"] = request.files
        elif request.has_body:
            kwargs["json"] = request.body
        if request.timeout is not None:
            kwargs["timeout"] = request.timeout
        return url, kwargs

    @staticmethod
    def _execute_retry_delay(
        request: _exec.ExecuteRequest, attempt: int, response: Response | None
    ) -> float | None:
        """Seconds to wait before sending a failed call again, or None to stop."""
        if not request.retryable or attempt > request.max_retries:
            return None
        if response is not None:
            if response.status_code not in _EXECUTE_RETRYABLE_STATUS_CODES:
                return None
            retry_after = parse_retry_after(response.headers.get("retry-after", ""))
            if retry_after is not None:
                return min(retry_after, _EXECUTE_MAX_BACKOFF)
        return min(
            exponential_backoff_with_jitter(attempt, _EXECUTE_INITIAL_BACKOFF),
            _EXECUTE_MAX_BACKOFF,
        )

    def _send_execute(self, request: _exec.ExecuteRequest) -> ExecuteResult:
        """Send one execute call; a non-2xx response is returned, not raised."""
        attempt = 0
        while True:
            attempt += 1
            # Built for each attempt, so a retry carries the current token
            url, kwargs = self._execute_call(request)
            try:
                response = self._client.request(request.method, url, **kwargs)
            except TransportError:
                delay = self._execute_retry_delay(request, attempt, None)
                if delay is None:
                    raise
            else:
                delay = self._execute_retry_delay(request, attempt, response)
                if delay is None:
                    return _exec.to_result(response, request.file_response)
            time.sleep(delay)

    async def _send_execute_async(self, request: _exec.ExecuteRequest) -> ExecuteResult:
        """Asynchronously send one execute call; a non-2xx response is returned."""
        attempt = 0
        while True:
            attempt += 1
            # Built for each attempt, so a retry carries the current token
            url, kwargs = self._execute_call(request)
            try:
                response = await self._client_async.request(
                    request.method, url, **kwargs
                )
            except TransportError:
                delay = self._execute_retry_delay(request, attempt, None)
                if delay is None:
                    raise
            else:
                delay = self._execute_retry_delay(request, attempt, response)
                if delay is None:
                    return _exec.to_result(response, request.file_response)
            await anyio.sleep(delay)
