import json
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, quote, urlsplit

from httpx import ReadTimeout, Response, Timeout
from tenacity import retry_if_exception, retry_if_result
from uipath.core.tracing import traced

from ..common._base_service import BaseService
from ..common._bindings import resource_override
from ..common._config import UiPathApiConfig, UiPathConfig
from ..common._execution_context import UiPathExecutionContext
from ..common._folder_context import header_folder
from ..common._models import Endpoint, RequestSpec
from ..common.retry import is_retryable_platform_exception, is_retryable_response
from ..orchestrator._folder_service import FolderService
from ._execution_service import (
    _ORIGINATOR_VALUE,
    HEADER_ACTIVITY_JOB_ID,
    HEADER_ORIGINATOR,
    HEADER_SOURCE,
    ConnectionExecutionMixin,
)
from .connections import (
    ActivityMetadata,
    Connection,
    ConnectionMetadata,
    ConnectionToken,
    ConnectionTokenType,
    EventArguments,
)

logger: logging.Logger = logging.getLogger("uipath")

__all__ = [
    "HEADER_ACTIVITY_JOB_ID",
    "HEADER_ORIGINATOR",
    "HEADER_SOURCE",
    "ConnectionsService",
]

# Integration Service waits up to ~120 s on the vendor behind an activity (a customer's
# Kusto query, a web read), so the default 30 s client timeout hangs up while it is still
# working. Wait longer than Integration Service does for the response.
_ACTIVITY_TIMEOUT = Timeout(30.0, read=150.0)


def _is_retryable_activity_exception(exception: BaseException) -> bool:
    """Like `is_retryable_platform_exception`, but never retry a read timeout.

    A read timeout means Integration Service received the activity and may still run
    it: sending it again would run a non-idempotent activity twice.
    """
    if isinstance(exception, ReadTimeout):
        return False
    return is_retryable_platform_exception(exception)


_ACTIVITY_RETRY = retry_if_exception(
    _is_retryable_activity_exception
) | retry_if_result(is_retryable_response)
# BaseService.request with its wait and stop strategies, retrying `_ACTIVITY_RETRY` only.
_request_activity = BaseService.request.retry_with(retry=_ACTIVITY_RETRY)  # type: ignore[attr-defined]
_request_activity_async = BaseService.request_async.retry_with(retry=_ACTIVITY_RETRY)  # type: ignore[attr-defined]


def _to_param_str(value: Any) -> str:
    """Convert an activity parameter value to its wire string; booleans become lowercase."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value if isinstance(value, str) else str(value)


class ConnectionsService(ConnectionExecutionMixin, BaseService):
    """Service for managing UiPath external service connections.

    This service provides methods to retrieve direct connection information retrieval
    and secure token management.

    It also runs calls through a connection: `execute_activity` for one
    operation on a connector object, and `execute_http` for a raw HTTP request
    to the vendor. Neither raises on a non-2xx response.
    """

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: FolderService,
    ) -> None:
        super().__init__(config=config, execution_context=execution_context)
        self._folders_service = folders_service

    @resource_override("connection", resource_identifier="key")
    @traced(
        name="connections_retrieve",
        run_type="uipath",
        hide_output=True,
    )
    def retrieve(self, key: str) -> Connection:
        """Retrieve connection details by its key.

        This method fetches the configuration and metadata for a connection,
        which can be used to establish communication with an external service.

        Args:
            key (str): The unique identifier of the connection to retrieve.

        Returns:
            Connection: The connection details, including configuration parameters
                and authentication information.
        """
        spec = self._retrieve_spec(key)
        response = self.request(spec.method, url=spec.endpoint)
        return Connection.model_validate(response.json())

    @traced(
        name="connections_metadata",
        run_type="uipath",
        hide_output=True,
    )
    def metadata(
        self,
        element_instance_id: int,
        connector_key: str,
        tool_path: str,
        parameters: Optional[Dict[str, str]] = None,
        schema_mode: bool = True,
        max_jit_depth: int = 5,
    ) -> ConnectionMetadata:
        """Synchronously retrieve connection API metadata.

        This method fetches the metadata for a connection. When parameters are provided,
        it automatically fetches JIT (Just-In-Time) metadata for cascading fields in a loop,
        following action URLs up to a maximum depth.

        Args:
            element_instance_id (int): The element instance ID of the connection.
            connector_key (str): The connector key (e.g., 'uipath-atlassian-jira', 'uipath-slack').
            tool_path (str): The tool path to retrieve metadata for.
            parameters (Optional[Dict[str, str]]): Parameter values. When provided, triggers
                automatic JIT fetching for cascading fields.
            schema_mode (bool): Whether or not to represent the output schema in the response fields.
            max_jit_depth (int): The maximum depth of the JIT resolution loop.

        Returns:
            ConnectionMetadata: The connection metadata.

        Examples:
            >>> metadata = sdk.connections.metadata(
            ...     element_instance_id=123,
            ...     connector_key="uipath-atlassian-jira",
            ...     tool_path="Issue",
            ...     parameters={"projectId": "PROJ-123"}  # Optional
            ... )
        """
        spec = self._metadata_spec(
            element_instance_id, connector_key, tool_path, schema_mode
        )
        response = self.request(
            spec.method, url=spec.endpoint, params=spec.params, headers=spec.headers
        )
        data = response.json()
        metadata = ConnectionMetadata.model_validate(data)

        last_action_url = None
        depth = 0

        while (
            parameters
            and (action_url := self._get_jit_action_url(metadata))
            and depth < max_jit_depth
        ):
            # Stop if we're about to call the same URL template again
            if action_url == last_action_url:
                break

            last_action_url = action_url
            depth += 1

            jit_spec = self._metadata_jit_spec(
                element_instance_id, action_url, parameters, schema_mode
            )
            jit_response = self.request(
                jit_spec.method,
                url=jit_spec.endpoint,
                params=jit_spec.params,
                headers=jit_spec.headers,
            )
            data = jit_response.json()
            metadata = ConnectionMetadata.model_validate(data)

        return metadata

    @traced(name="connections_list", run_type="uipath")
    def list(
        self,
        *,
        name: Optional[str] = None,
        folder_path: Optional[str] = None,
        folder_key: Optional[str] = None,
        connector_key: Optional[str] = None,
        skip: Optional[int] = None,
        top: Optional[int] = None,
    ) -> List[Connection]:
        """Lists all connections with optional filtering.

        Args:
            name: Optional connection name to filter (supports partial matching)
            folder_path: Optional folder path for filtering connections
            folder_key: Optional folder key (mutually exclusive with folder_path)
            connector_key: Optional connector key to filter by specific connector type
            skip: Number of records to skip (for pagination)
            top: Maximum number of records to return

        Returns:
            List[Connection]: List of connection instances

        Raises:
            ValueError: If both folder_path and folder_key are provided together, or if
                folder_path is provided but cannot be resolved to a folder_key

        Examples:
            >>> # List all connections
            >>> connections = sdk.connections.list()

            >>> # Find connections by name
            >>> salesforce_conns = sdk.connections.list(name="Salesforce")

            >>> # List all Slack connections in Finance folder
            >>> connections = sdk.connections.list(
            ...     folder_path="Finance",
            ...     connector_key="uipath-slack"
            ... )
        """
        spec = self._list_spec(
            name=name,
            folder_key=self._folders_service.retrieve_folder_key(folder_path),
            connector_key=connector_key,
            skip=skip,
            top=top,
        )
        response = self.request(
            spec.method, url=spec.endpoint, params=spec.params, headers=spec.headers
        )

        return self._parse_and_validate_list_response(response)

    @traced(name="connections_list", run_type="uipath")
    async def list_async(
        self,
        *,
        name: Optional[str] = None,
        folder_path: Optional[str] = None,
        folder_key: Optional[str] = None,
        connector_key: Optional[str] = None,
        skip: Optional[int] = None,
        top: Optional[int] = None,
    ) -> List[Connection]:
        """Asynchronously lists all connections with optional filtering.

        Args:
            name: Optional connection name to filter (supports partial matching)
            folder_path: Optional folder path for filtering connections
            folder_key: Optional folder key (mutually exclusive with folder_path)
            connector_key: Optional connector key to filter by specific connector type
            skip: Number of records to skip (for pagination)
            top: Maximum number of records to return

        Returns:
            List[Connection]: List of connection instances

        Raises:
            ValueError: If both folder_path and folder_key are provided together, or if
                folder_path is provided but cannot be resolved to a folder_key

        Examples:
            >>> # List all connections
            >>> connections = await sdk.connections.list_async()

            >>> # Find connections by name
            >>> salesforce_conns = await sdk.connections.list_async(name="Salesforce")

            >>> # List all Slack connections in Finance folder
            >>> connections = await sdk.connections.list_async(
            ...     folder_path="Finance",
            ...     connector_key="uipath-slack"
            ... )
        """
        spec = self._list_spec(
            name=name,
            folder_key=await self._folders_service.retrieve_folder_key_async(
                folder_path
            ),
            connector_key=connector_key,
            skip=skip,
            top=top,
        )
        response = await self.request_async(
            spec.method, url=spec.endpoint, params=spec.params, headers=spec.headers
        )

        return self._parse_and_validate_list_response(response)

    @resource_override("connection", resource_identifier="key")
    @traced(
        name="connections_retrieve",
        run_type="uipath",
        hide_output=True,
    )
    async def retrieve_async(self, key: str) -> Connection:
        """Asynchronously retrieve connection details by its key.

        This method fetches the configuration and metadata for a connection,
        which can be used to establish communication with an external service.

        Args:
            key (str): The unique identifier of the connection to retrieve.

        Returns:
            Connection: The connection details, including configuration parameters
                and authentication information.
        """
        spec = self._retrieve_spec(key)
        response = await self.request_async(spec.method, url=spec.endpoint)
        return Connection.model_validate(response.json())

    @traced(
        name="connections_metadata",
        run_type="uipath",
        hide_output=True,
    )
    async def metadata_async(
        self,
        element_instance_id: int,
        connector_key: str,
        tool_path: str,
        parameters: Optional[Dict[str, str]] = None,
        schema_mode: bool = True,
        max_jit_depth: int = 5,
    ) -> ConnectionMetadata:
        """Asynchronously retrieve connection API metadata.

        This method fetches the metadata for a connection. When parameters are provided,
        it automatically fetches JIT (Just-In-Time) metadata for cascading fields in a loop,
        following action URLs up to a maximum depth.

        Args:
            element_instance_id (int): The element instance ID of the connection.
            connector_key (str): The connector key (e.g., 'uipath-atlassian-jira', 'uipath-slack').
            tool_path (str): The tool path to retrieve metadata for.
            parameters (Optional[Dict[str, str]]): Parameter values. When provided, triggers
                automatic JIT fetching for cascading fields.
            schema_mode (bool): Whether or not to represent the output schema in the response fields.
            max_jit_depth (int): The maximum depth of the JIT resolution loop.

        Returns:
            ConnectionMetadata: The connection metadata.

        Examples:
            >>> metadata = await sdk.connections.metadata_async(
            ...     element_instance_id=123,
            ...     connector_key="uipath-atlassian-jira",
            ...     tool_path="Issue",
            ...     parameters={"projectId": "PROJ-123"}  # Optional
            ... )
        """
        spec = self._metadata_spec(
            element_instance_id, connector_key, tool_path, schema_mode
        )
        response = await self.request_async(
            spec.method, url=spec.endpoint, params=spec.params, headers=spec.headers
        )
        data = response.json()
        metadata = ConnectionMetadata.model_validate(data)

        last_action_url = None
        depth = 0

        while (
            parameters
            and (action_url := self._get_jit_action_url(metadata))
            and depth < max_jit_depth
        ):
            # Stop if we're about to call the same URL template again
            if action_url == last_action_url:
                break

            last_action_url = action_url
            depth += 1

            jit_spec = self._metadata_jit_spec(
                element_instance_id, action_url, parameters, schema_mode
            )
            jit_response = await self.request_async(
                jit_spec.method,
                url=jit_spec.endpoint,
                params=jit_spec.params,
                headers=jit_spec.headers,
            )
            data = jit_response.json()
            metadata = ConnectionMetadata.model_validate(data)

        return metadata

    @traced(
        name="connections_retrieve_token",
        run_type="uipath",
        hide_output=True,
    )
    def retrieve_token(
        self, key: str, token_type: ConnectionTokenType = ConnectionTokenType.DIRECT
    ) -> ConnectionToken:
        """Retrieve an authentication token for a connection.

        This method obtains a fresh authentication token that can be used to
        communicate with the external service. This is particularly useful for
        services that use token-based authentication.

        Args:
            key (str): The unique identifier of the connection.
            token_type (ConnectionTokenType): The token type to use.

        Returns:
            ConnectionToken: The authentication token details, including the token
                value and any associated metadata.
        """
        spec = self._retrieve_token_spec(key, token_type)
        response = self.request(spec.method, url=spec.endpoint, params=spec.params)
        return ConnectionToken.model_validate(response.json())

    @traced(
        name="connections_retrieve_token",
        run_type="uipath",
        hide_output=True,
    )
    async def retrieve_token_async(
        self, key: str, token_type: ConnectionTokenType = ConnectionTokenType.DIRECT
    ) -> ConnectionToken:
        """Asynchronously retrieve an authentication token for a connection.

        This method obtains a fresh authentication token that can be used to
        communicate with the external service. This is particularly useful for
        services that use token-based authentication.

        Args:
            key (str): The unique identifier of the connection.
            token_type (ConnectionTokenType): The token type to use.

        Returns:
            ConnectionToken: The authentication token details, including the token
                value and any associated metadata.
        """
        spec = self._retrieve_token_spec(key, token_type)
        response = await self.request_async(
            spec.method, url=spec.endpoint, params=spec.params
        )
        return ConnectionToken.model_validate(response.json())

    @traced(
        name="connections_retrieve_event_payload",
        run_type="uipath",
    )
    def retrieve_event_payload(self, event_args: EventArguments) -> Dict[str, Any]:
        """Retrieve event payload from UiPath Integration Service.

        Args:
            event_args (EventArguments): The event arguments. Should be passed along from the job's input.

        Returns:
            Dict[str, Any]: The event payload data
        """
        if not event_args.additional_event_data:
            raise ValueError("additional_event_data is required")

        # Parse additional event data to get event id
        event_data = json.loads(event_args.additional_event_data)

        event_id = None
        if "processedEventId" in event_data:
            event_id = event_data["processedEventId"]
        elif "rawEventId" in event_data:
            event_id = event_data["rawEventId"]
        else:
            raise ValueError("Event Id not found in additional event data")

        # Build request URL using connection token's API base URI
        spec = self._retrieve_event_payload_spec("v1", event_id)

        response = self.request(spec.method, url=spec.endpoint)

        return response.json()

    @traced(
        name="connections_retrieve_event_payload",
        run_type="uipath",
    )
    async def retrieve_event_payload_async(
        self, event_args: EventArguments
    ) -> Dict[str, Any]:
        """Retrieve event payload from UiPath Integration Service.

        Args:
            event_args (EventArguments): The event arguments. Should be passed along from the job's input.

        Returns:
            Dict[str, Any]: The event payload data
        """
        if not event_args.additional_event_data:
            raise ValueError("additional_event_data is required")

        # Parse additional event data to get event id
        event_data = json.loads(event_args.additional_event_data)

        event_id = None
        if "processedEventId" in event_data:
            event_id = event_data["processedEventId"]
        elif "rawEventId" in event_data:
            event_id = event_data["rawEventId"]
        else:
            raise ValueError("Event Id not found in additional event data")

        # Build request URL using connection token's API base URI
        spec = self._retrieve_event_payload_spec("v1", event_id)

        response = await self.request_async(spec.method, url=spec.endpoint)

        return response.json()

    def _retrieve_event_payload_spec(self, version: str, event_id: str) -> RequestSpec:
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(f"/elements_/{version}/events/{event_id}"),
        )

    def _retrieve_spec(self, key: str) -> RequestSpec:
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(f"/connections_/api/v1/Connections/{key}"),
        )

    def _metadata_spec(
        self,
        element_instance_id: int,
        connector_key: str,
        tool_path: str,
        schema_mode: bool,
    ) -> RequestSpec:
        metadata_endpoint_url = f"/elements_/v3/element/instances/{element_instance_id}/elements/{connector_key}/objects/{tool_path}/metadata"
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(metadata_endpoint_url),
            headers={
                "accept": "application/schema+json"
                if schema_mode
                else "application/json"
            },
        )

    def _metadata_jit_spec(
        self,
        element_instance_id: int,
        dynamic_path: str,
        parameters: Dict[str, str],
        schema_mode: bool,
    ) -> RequestSpec:
        """Build request spec for JIT metadata with dynamic path parameter substitution.

        For example, if the dynamic path is "elements/jira/projects/{projectId}/issues", and the parameters
        are {"projectId": "PROJ-123"}, the resolved path will be "elements/jira/projects/PROJ-123/issues".
        """
        for key, value in parameters.items():
            dynamic_path = dynamic_path.replace(
                f"{{{key}}}", quote(str(value), safe="")
            )
        split = urlsplit(dynamic_path.lstrip("/"))
        query_params = dict(parse_qsl(split.query))

        return RequestSpec(
            method="GET",
            endpoint=Endpoint(
                f"/elements_/v3/element/instances/{element_instance_id}/{split.path}"
            ),
            params=query_params,
            headers={
                "accept": "application/schema+json"
                if schema_mode
                else "application/json"
            },
        )

    def _get_jit_action_url(
        self, connection_metadata: ConnectionMetadata
    ) -> Optional[str]:
        """Return the URL of the JIT action that should be triggered dynamically."""
        if "method" not in connection_metadata.metadata:
            return None

        methods = connection_metadata.metadata["method"]
        actions = [
            action
            for method_data in methods.values()
            for action in method_data.get("design", {}).get("actions", [])
            if action.get("actionType") == "api"
        ]
        return actions[0].get("apiConfiguration", {}).get("url") if actions else None

    def _retrieve_token_spec(
        self, key: str, token_type: ConnectionTokenType = ConnectionTokenType.DIRECT
    ) -> RequestSpec:
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(f"/connections_/api/v1/Connections/{key}/token"),
            params={"tokenType": token_type.value},
        )

    def _parse_and_validate_list_response(self, response: Response) -> List[Connection]:
        """Parse and validate the list response from the API.

        Handles both OData response format (with 'value' field) and raw list responses.

        Args:
            response: The HTTP response from the API

        Returns:
            List of validated Connection instances
        """
        data = response.json()

        # Handle both OData responses (dict with 'value') and raw list responses
        if isinstance(data, dict):
            connections_data = data.get("value", [])
        elif isinstance(data, list):
            connections_data = data
        else:
            connections_data = []

        return [Connection.model_validate(conn) for conn in connections_data]

    def _list_spec(
        self,
        name: Optional[str] = None,
        folder_key: Optional[str] = None,
        connector_key: Optional[str] = None,
        skip: Optional[int] = None,
        top: Optional[int] = None,
    ) -> RequestSpec:
        """Build the request specification for listing connections.

        Args:
            name: Optional connection name to filter (supports partial matching)
            folder_key: Optional folder key
            connector_key: Optional connector key to filter by specific connector type
            skip: Number of records to skip (for pagination)
            top: Maximum number of records to return

        Returns:
            RequestSpec with endpoint, params, and headers configured

        Raises:
            ValueError: If both folder_path and folder_key are provided together, or if
                folder_path is provided but cannot be resolved to a folder_key
        """
        # Build OData filters
        filters = []
        if name:
            # Escape single quotes in name for OData
            escaped_name = name.replace("'", "''")
            filters.append(f"contains(Name, '{escaped_name}')")
        if connector_key:
            filters.append(f"connector/key eq '{connector_key}'")

        params = {}
        if filters:
            params["$filter"] = " and ".join(filters)
        if skip is not None:
            params["$skip"] = str(skip)
        if top is not None:
            params["$top"] = str(top)

        # Always expand connector and folder for complete information
        params["$expand"] = "connector,folder"

        # Use header_folder which handles validation
        headers = header_folder(folder_key, None)

        return RequestSpec(
            method="GET",
            endpoint=Endpoint("/connections_/api/v1/Connections"),
            params=params,
            headers=headers,
        )

    @traced(
        name="activity_invoke",
        run_type="uipath",
    )
    def invoke_activity(
        self,
        activity_metadata: ActivityMetadata,
        connection_id: str,
        activity_input: Dict[str, Any],
    ) -> Any:
        """Invoke an activity synchronously.

        Args:
            activity_metadata: Metadata describing the activity to invoke
            connection_id: The ID of the connection
            activity_input: Input parameters for the activity

        Returns:
            The response from the activity

        Raises:
            ValueError: If required parameters are missing or invalid
            RuntimeError: If the HTTP request fails or returns an error status
            httpx.ReadTimeout: If Integration Service does not answer within 150 s.
                It is not retried: Integration Service may still be running the activity.
        """
        connection = self.retrieve(connection_id)
        folder_key = connection.folder.get("key") if connection.folder else None

        spec = self._build_activity_request_spec(
            activity_metadata, connection.id, activity_input, folder_key
        )

        response = _request_activity(
            self,
            spec.method,
            url=spec.endpoint,
            headers=spec.headers,
            params=spec.params,
            json=spec.json,
            files=spec.files,
            timeout=_ACTIVITY_TIMEOUT,
        )

        return response.json()

    @traced(
        name="activity_invoke",
        run_type="uipath",
    )
    async def invoke_activity_async(
        self,
        activity_metadata: ActivityMetadata,
        connection_id: str,
        activity_input: Dict[str, Any],
    ) -> Any:
        """Invoke an activity asynchronously.

        Args:
            activity_metadata: Metadata describing the activity to invoke
            connection_id: The ID of the connection
            activity_input: Input parameters for the activity

        Returns:
            The response from the activity

        Raises:
            ValueError: If required parameters are missing or invalid
            RuntimeError: If the HTTP request fails or returns an error status
            httpx.ReadTimeout: If Integration Service does not answer within 150 s.
                It is not retried: Integration Service may still be running the activity.
        """
        connection = await self.retrieve_async(connection_id)
        folder_key = connection.folder.get("key") if connection.folder else None

        spec = self._build_activity_request_spec(
            activity_metadata, connection.id, activity_input, folder_key
        )

        response = await _request_activity_async(
            self,
            spec.method,
            url=spec.endpoint,
            headers=spec.headers,
            params=spec.params,
            json=spec.json,
            files=spec.files,
            timeout=_ACTIVITY_TIMEOUT,
        )

        return response.json()

    def _build_activity_request_spec(
        self,
        activity_metadata: ActivityMetadata,
        connection_id: str,
        activity_input: Dict[str, Any],
        folder_key: Optional[str] = None,
    ) -> RequestSpec:
        """Build the request specification for invoking an activity."""
        url = f"/elements_/v3/element/instances/{connection_id}{activity_metadata.object_path}"

        query_params: Dict[str, str] = {}
        path_params: Dict[str, str] = {}
        header_params: Dict[str, str] = {}
        multipart_params: Dict[str, Any] = {}
        body_fields: Dict[str, Any] = {}

        # iterating through input items instead of parameters because input will usually not contain all parameters
        # and we don't want to add unused optional parameters to the request
        for param_name, value in activity_input.items():
            if value is None:
                continue

            value_str = _to_param_str(value)

            if param_name in activity_metadata.parameter_location_info.query_params:
                query_params[param_name] = value_str
            elif param_name in activity_metadata.parameter_location_info.path_params:
                path_params[param_name] = value_str
            elif param_name in activity_metadata.parameter_location_info.header_params:
                header_params[param_name] = value_str
            elif (
                param_name in activity_metadata.parameter_location_info.multipart_params
            ):
                multipart_params[param_name] = value
            elif param_name in activity_metadata.parameter_location_info.body_fields:
                body_fields[param_name] = value

        # path parameter handling
        for key, value in path_params.items():
            url = url.replace(f"{{{key}}}", value)

        # header parameter handling
        headers = {
            HEADER_ORIGINATOR: _ORIGINATOR_VALUE,
            HEADER_SOURCE: _ORIGINATOR_VALUE,
            **header_folder(folder_key, None),
            **header_params,
        }
        if job_key := UiPathConfig.job_key:
            headers[HEADER_ACTIVITY_JOB_ID] = job_key

        # body and files handling
        json_data: Dict[str, Any] | None = None
        files: Dict[str, Any] | None = None

        # multipart/form-data for file uploads
        json_section = activity_metadata.json_body_section or "body"
        if "multipart" in activity_metadata.content_type.lower():
            files = {}

            for key, val in multipart_params.items():
                # json body itself appears as a multipart param as well
                # instead of making assumptions on whether or not it's present, we'll handle it defensively
                if key == json_section:
                    continue
                if isinstance(val, tuple):
                    # Caller supplied httpx's (filename, content[, content_type])
                    # shape — pass through verbatim. This is the recommended path
                    # for file uploads so the multipart Content-Disposition gets
                    # the real filename instead of the form-field name.
                    files[key] = val
                elif isinstance(val, (bytes, bytearray)) or hasattr(val, "read"):
                    # Raw file content with no filename — fall back to the
                    # form-field name (legacy behaviour). Backwards compatible
                    # with callers that still pass bytes directly.
                    files[key] = (key, val, "application/octet-stream")
                else:
                    # Scalar (string/number/etc.) — send as a plain multipart
                    # form field, not a file part. The (None, value) shape tells
                    # httpx to omit `filename=...` from the Content-Disposition.
                    files[key] = (None, _to_param_str(val))

            files[json_section] = (
                "",
                json.dumps(body_fields),
                "application/json",
            )

        # application/json for regular requests
        elif "json" in activity_metadata.content_type.lower():
            json_data = body_fields
        else:
            raise ValueError(
                f"Unsupported content type: {activity_metadata.content_type}"
            )

        return RequestSpec(
            method=activity_metadata.method_name,
            endpoint=Endpoint(url),
            headers=headers,
            params=query_params,
            json=json_data,
            files=files,
        )
