import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import unquote_plus

import httpx
import pytest
from pydantic import ValidationError
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import UiPathConfig, jsonschema_to_pydantic
from uipath.platform.connections import (
    ActivityMetadata,
    ActivityParameterLocationInfo,
    Connection,
    ConnectionMetadata,
    ConnectionToken,
    EventArguments,
)
from uipath.platform.connections._connections_service import (
    HEADER_ACTIVITY_JOB_ID,
    HEADER_IS_EXECUTABLE_ID,
    HEADER_IS_EXECUTABLE_TYPE,
    ConnectionsService,
)
from uipath.platform.constants import HEADER_FOLDER_KEY, HEADER_USER_AGENT
from uipath.platform.orchestrator._folder_service import FolderService


@pytest.fixture
def mock_folders_service() -> MagicMock:
    """Mock FolderService for testing."""
    service = MagicMock(spec=FolderService)
    service.retrieve_folder_key.return_value = "test-folder-key"
    service.retrieve_folder_key_async = AsyncMock(return_value="test-folder-key")
    return service


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    mock_folders_service: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> ConnectionsService:
    monkeypatch.setenv("UIPATH_FOLDER_PATH", "test-folder-path")
    return ConnectionsService(
        config=config,
        execution_context=execution_context,
        folders_service=mock_folders_service,
    )


class TestConnectionsService:
    def test_retrieve(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        connection_key = "test-connection"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}",
            status_code=200,
            json={
                "id": "test-id",
                "name": "Test Connection",
                "state": "active",
                "elementInstanceId": 123,
            },
        )

        connection = service.retrieve(key=connection_key)

        assert isinstance(connection, Connection)
        assert connection.id == "test-id"
        assert connection.name == "Test Connection"
        assert connection.state == "active"
        assert connection.element_instance_id == 123

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}"
        )

        assert HEADER_USER_AGENT in sent_request.headers
        assert (
            sent_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ConnectionsService.retrieve/{version}"
        )

    def test_metadata(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        element_instance_id = 123
        connector_key = "test-connector"
        tool_path = "test-tool"
        valid_choice = {
            "index": 0,
            "finishReason": "done",
            "message": {"content": "foo", "role": "user"},
        }
        invalid_choice = {
            "index": 0,
            "finishReason": "done",
            "message": {"content": 123, "role": "user"},
        }
        valid_object = {
            "choices": [valid_choice],
            "usage": {"totalTokens": 100},
            "created": 1000,
        }
        invalid_object_1 = {
            "choices": [valid_choice],
            "usage": {"totalTokens": 100},
            "created": "string",
        }
        invalid_object_2 = {
            "choices": [invalid_choice],
            "usage": {"totalTokens": 100},
            "created": 1000,
        }
        json_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "properties": {
                "choices": {
                    "title": "Choices",
                    "type": "array",
                    "items": {"$ref": "#/definitions/choices"},
                },
                "usage": {"title": "Usage", "$ref": "#/definitions/usage"},
                "created": {
                    "title": "Creation timestamp",
                    "type": "integer",
                    "format": "int64",
                },
            },
            "definitions": {
                "message": {
                    "type": "object",
                    "title": "Message",
                    "properties": {
                        "content": {
                            "title": "Translated message content",
                            "type": "string",
                        },
                        "role": {
                            "title": "Role of the message sender",
                            "type": "string",
                        },
                    },
                },
                "choices": {
                    "type": "object",
                    "title": "Choices",
                    "properties": {
                        "index": {
                            "title": "Choice index",
                            "type": "integer",
                            "format": "int64",
                        },
                        "finish_reason": {
                            "title": "Completion reason",
                            "type": "string",
                        },
                        "message": {
                            "title": "Message",
                            "$ref": "#/definitions/message",
                        },
                    },
                },
                "usage": {
                    "type": "object",
                    "title": "Usage",
                    "properties": {
                        "total_tokens": {
                            "title": "Total tokens used",
                            "type": "integer",
                            "format": "int64",
                        }
                    },
                },
            },
        }
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/{connector_key}/objects/{tool_path}/metadata",
            status_code=200,
            json={
                "fields": json_schema,
            },
        )

        metadata = service.metadata(element_instance_id, connector_key, tool_path)

        assert isinstance(metadata, ConnectionMetadata)
        dynamic_type = jsonschema_to_pydantic(metadata.fields)

        dynamic_type.model_validate(valid_object)
        with pytest.raises(ValidationError):
            assert dynamic_type.model_validate(invalid_object_1)
        with pytest.raises(ValidationError):
            assert dynamic_type.model_validate(invalid_object_2)
        dynamic_type.model_json_schema()

    @pytest.mark.anyio
    async def test_retrieve_async(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        connection_key = "test-connection"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}",
            status_code=200,
            json={
                "id": "test-id",
                "name": "Test Connection",
                "state": "active",
                "elementInstanceId": 123,
            },
        )

        connection = await service.retrieve_async(key=connection_key)

        assert isinstance(connection, Connection)
        assert connection.id == "test-id"
        assert connection.name == "Test Connection"
        assert connection.state == "active"
        assert connection.element_instance_id == 123

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}"
        )

        assert HEADER_USER_AGENT in sent_request.headers
        assert (
            sent_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ConnectionsService.retrieve_async/{version}"
        )

    async def test_metadata_async(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        element_instance_id = 123
        connector_key = "test-connector"
        tool_path = "test-tool"
        valid_choice = {
            "index": 0,
            "finishReason": "done",
            "message": {"content": "foo", "role": "user"},
        }
        invalid_choice = {
            "index": 0,
            "finishReason": "done",
            "message": {"content": 123, "role": "user"},
        }
        valid_object = {
            "choices": [valid_choice],
            "usage": {"totalTokens": 100},
            "created": 1000,
        }
        invalid_object_1 = {
            "choices": [valid_choice],
            "usage": {"totalTokens": 100},
            "created": "string",
        }
        invalid_object_2 = {
            "choices": [invalid_choice],
            "usage": {"totalTokens": 100},
            "created": 1000,
        }
        json_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "properties": {
                "choices": {
                    "title": "Choices",
                    "type": "array",
                    "items": {"$ref": "#/definitions/choices"},
                },
                "usage": {"title": "Usage", "$ref": "#/definitions/usage"},
                "created": {
                    "title": "Creation timestamp",
                    "type": "integer",
                    "format": "int64",
                },
            },
            "definitions": {
                "message": {
                    "type": "object",
                    "title": "Message",
                    "properties": {
                        "content": {
                            "title": "Translated message content",
                            "type": "string",
                        },
                        "role": {
                            "title": "Role of the message sender",
                            "type": "string",
                        },
                    },
                },
                "choices": {
                    "type": "object",
                    "title": "Choices",
                    "properties": {
                        "index": {
                            "title": "Choice index",
                            "type": "integer",
                            "format": "int64",
                        },
                        "finish_reason": {
                            "title": "Completion reason",
                            "type": "string",
                        },
                        "message": {
                            "title": "Message",
                            "$ref": "#/definitions/message",
                        },
                    },
                },
                "usage": {
                    "type": "object",
                    "title": "Usage",
                    "properties": {
                        "total_tokens": {
                            "title": "Total tokens used",
                            "type": "integer",
                            "format": "int64",
                        }
                    },
                },
            },
        }
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/{connector_key}/objects/{tool_path}/metadata",
            status_code=200,
            json={
                "fields": json_schema,
            },
        )

        metadata = await service.metadata_async(
            element_instance_id, connector_key, tool_path
        )

        assert isinstance(metadata, ConnectionMetadata)
        dynamic_type = jsonschema_to_pydantic(metadata.fields)

        dynamic_type.model_validate(valid_object)
        with pytest.raises(ValidationError):
            assert dynamic_type.model_validate(invalid_object_1)
        with pytest.raises(ValidationError):
            assert dynamic_type.model_validate(invalid_object_2)
        dynamic_type.model_json_schema()

    def test_retrieve_token(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        connection_key = "test-connection"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}/token?tokenType=direct",
            status_code=200,
            json={
                "accessToken": "test-token",
                "tokenType": "Bearer",
                "expiresIn": 3600,
            },
        )

        token = service.retrieve_token(key=connection_key)

        assert isinstance(token, ConnectionToken)
        assert token.access_token == "test-token"
        assert token.token_type == "Bearer"
        assert token.expires_in == 3600

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}/token?tokenType=direct"
        )

        assert HEADER_USER_AGENT in sent_request.headers
        assert (
            sent_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ConnectionsService.retrieve_token/{version}"
        )

    @pytest.mark.anyio
    async def test_retrieve_token_async(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        connection_key = "test-connection"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}/token?tokenType=direct",
            status_code=200,
            json={
                "accessToken": "test-token",
                "tokenType": "Bearer",
                "expiresIn": 3600,
            },
        )

        token = await service.retrieve_token_async(key=connection_key)

        assert isinstance(token, ConnectionToken)
        assert token.access_token == "test-token"
        assert token.token_type == "Bearer"
        assert token.expires_in == 3600

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_key}/token?tokenType=direct"
        )

        assert HEADER_USER_AGENT in sent_request.headers
        assert (
            sent_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ConnectionsService.retrieve_token_async/{version}"
        )

    def test_list_no_filters(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test list method without any filters."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24expand=connector%2Cfolder",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "conn-1",
                        "name": "Slack Connection",
                        "state": "active",
                        "elementInstanceId": 101,
                    },
                    {
                        "id": "conn-2",
                        "name": "Salesforce Connection",
                        "state": "active",
                        "elementInstanceId": 102,
                    },
                ]
            },
        )

        connections = service.list()

        assert isinstance(connections, list)
        assert len(connections) == 2
        assert connections[0].id == "conn-1"
        assert connections[0].name == "Slack Connection"
        assert connections[1].id == "conn-2"
        assert connections[1].name == "Salesforce Connection"

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        # Check for URL-encoded version
        assert "%24expand=connector%2Cfolder" in str(sent_request.url)

    def test_list_with_name_filter(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test list method with name filtering."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24filter=contains%28Name%2C%20%27Salesforce%27%29&%24expand=connector%2Cfolder",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "conn-2",
                        "name": "Salesforce Connection",
                        "state": "active",
                        "elementInstanceId": 102,
                    }
                ]
            },
        )

        connections = service.list(name="Salesforce")

        assert len(connections) == 1
        assert connections[0].name == "Salesforce Connection"

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        # Decode URL-encoded characters (including + as space)
        url_str = unquote_plus(str(sent_request.url))
        assert "contains(Name, 'Salesforce')" in url_str

    def test_list_with_folder_path_resolution(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        mock_folders_service: MagicMock,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test list method with folder path resolution."""
        mock_folders_service.retrieve_folder_key.return_value = "folder-123"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24expand=connector%2Cfolder",
            status_code=200,
            json={"value": []},
        )

        service.list(folder_path="Finance/Production")

        # Verify folder service was called
        mock_folders_service.retrieve_folder_key.assert_called_once_with(
            "Finance/Production"
        )

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        # Verify the resolved key was used in headers
        assert HEADER_FOLDER_KEY in sent_request.headers
        assert sent_request.headers[HEADER_FOLDER_KEY] == "folder-123"

    def test_list_with_connector_filter(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test list method with connector key filtering."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24filter=connector%2Fkey%20eq%20%27uipath-slack%27&%24expand=connector%2Cfolder",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "conn-1",
                        "name": "Slack Connection",
                        "state": "active",
                        "elementInstanceId": 101,
                    }
                ]
            },
        )

        connections = service.list(connector_key="uipath-slack")

        assert len(connections) == 1
        assert connections[0].name == "Slack Connection"

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        # Decode URL-encoded characters (including + as space)
        url_str = unquote_plus(str(sent_request.url))
        assert "connector/key eq 'uipath-slack'" in url_str

    def test_list_with_pagination(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test list method with pagination parameters."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24skip=10&%24top=5&%24expand=connector%2Cfolder",
            status_code=200,
            json={"value": []},
        )

        service.list(skip=10, top=5)

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert "%24skip=10" in str(sent_request.url)
        assert "%24top=5" in str(sent_request.url)

    def test_list_with_combined_filters(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        mock_folders_service: MagicMock,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test list method with multiple filters combined."""
        mock_folders_service.retrieve_folder_key.return_value = "folder-456"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24filter=contains%28Name%2C%20%27Slack%27%29%20and%20connector%2Fkey%20eq%20%27uipath-slack%27&%24expand=connector%2Cfolder",
            status_code=200,
            json={"value": []},
        )

        service.list(name="Slack", folder_path="Finance", connector_key="uipath-slack")

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        # Decode URL-encoded characters (including + as space)
        url_str = unquote_plus(str(sent_request.url))
        assert "contains(Name, 'Slack')" in url_str
        assert "connector/key eq 'uipath-slack'" in url_str
        assert " and " in url_str

    @pytest.mark.anyio
    async def test_list_async(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test async version of list method."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24expand=connector%2Cfolder",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "conn-1",
                        "name": "Test Connection",
                        "state": "active",
                        "elementInstanceId": 101,
                    }
                ]
            },
        )

        connections = await service.list_async()

        assert len(connections) == 1
        assert connections[0].name == "Test Connection"

    def test_retrieve_event_payload(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        event_id = "test-event-id"
        additional_event_data = '{"processedEventId": "test-event-id"}'

        event_args = EventArguments(additional_event_data=additional_event_data)

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}",
            status_code=200,
            json={
                "eventId": event_id,
                "eventType": "test-event",
                "data": {"key": "value"},
                "timestamp": "2025-08-12T10:00:00Z",
            },
        )

        payload = service.retrieve_event_payload(event_args=event_args)

        assert payload["eventId"] == event_id
        assert payload["eventType"] == "test-event"
        assert payload["data"]["key"] == "value"
        assert payload["timestamp"] == "2025-08-12T10:00:00Z"

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}"
        )

        assert HEADER_USER_AGENT in sent_request.headers
        assert (
            sent_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ConnectionsService.retrieve_event_payload/{version}"
        )

    def test_retrieve_event_payload_with_raw_event_id(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        event_id = "test-raw-event-id"
        additional_event_data = '{"rawEventId": "test-raw-event-id"}'

        event_args = EventArguments(additional_event_data=additional_event_data)

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}",
            status_code=200,
            json={
                "eventId": event_id,
                "eventType": "test-raw-event",
                "data": {"rawKey": "rawValue"},
            },
        )

        payload = service.retrieve_event_payload(event_args=event_args)

        assert payload["eventId"] == event_id
        assert payload["eventType"] == "test-raw-event"
        assert payload["data"]["rawKey"] == "rawValue"

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}"
        )

    def test_retrieve_event_payload_missing_additional_event_data(
        self,
        service: ConnectionsService,
    ) -> None:
        event_args = EventArguments(additional_event_data=None)

        with pytest.raises(ValueError, match="additional_event_data is required"):
            service.retrieve_event_payload(event_args=event_args)

    def test_retrieve_event_payload_missing_event_id(
        self,
        service: ConnectionsService,
    ) -> None:
        additional_event_data = '{"someOtherField": "value"}'
        event_args = EventArguments(additional_event_data=additional_event_data)

        with pytest.raises(
            ValueError, match="Event Id not found in additional event data"
        ):
            service.retrieve_event_payload(event_args=event_args)

    @pytest.mark.anyio
    async def test_retrieve_event_payload_async(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        event_id = "test-event-id-async"
        additional_event_data = '{"processedEventId": "test-event-id-async"}'

        event_args = EventArguments(additional_event_data=additional_event_data)

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}",
            status_code=200,
            json={
                "eventId": event_id,
                "eventType": "test-async-event",
                "data": {"asyncKey": "asyncValue"},
                "timestamp": "2025-08-12T11:00:00Z",
            },
        )

        payload = await service.retrieve_event_payload_async(event_args=event_args)

        assert payload["eventId"] == event_id
        assert payload["eventType"] == "test-async-event"
        assert payload["data"]["asyncKey"] == "asyncValue"
        assert payload["timestamp"] == "2025-08-12T11:00:00Z"

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}"
        )

        assert HEADER_USER_AGENT in sent_request.headers
        assert (
            sent_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ConnectionsService.retrieve_event_payload_async/{version}"
        )

    @pytest.mark.anyio
    async def test_retrieve_event_payload_async_with_raw_event_id(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        event_id = "test-raw-event-id-async"
        additional_event_data = '{"rawEventId": "test-raw-event-id-async"}'

        event_args = EventArguments(additional_event_data=additional_event_data)

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}",
            status_code=200,
            json={
                "eventId": event_id,
                "eventType": "test-async-raw-event",
                "data": {"asyncRawKey": "asyncRawValue"},
            },
        )

        payload = await service.retrieve_event_payload_async(event_args=event_args)

        assert payload["eventId"] == event_id
        assert payload["eventType"] == "test-async-raw-event"
        assert payload["data"]["asyncRawKey"] == "asyncRawValue"

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        assert sent_request.method == "GET"
        assert (
            sent_request.url
            == f"{base_url}{org}{tenant}/elements_/v1/events/{event_id}"
        )

    @pytest.mark.anyio
    async def test_retrieve_event_payload_async_missing_additional_event_data(
        self,
        service: ConnectionsService,
    ) -> None:
        event_args = EventArguments(additional_event_data=None)

        with pytest.raises(ValueError, match="additional_event_data is required"):
            await service.retrieve_event_payload_async(event_args=event_args)

    @pytest.mark.anyio
    async def test_retrieve_event_payload_async_missing_event_id(
        self,
        service: ConnectionsService,
    ) -> None:
        additional_event_data = '{"someOtherField": "value"}'
        event_args = EventArguments(additional_event_data=additional_event_data)

        with pytest.raises(
            ValueError, match="Event Id not found in additional event data"
        ):
            await service.retrieve_event_payload_async(event_args=event_args)

    def test_list_with_name_containing_quote(
        self, httpx_mock: HTTPXMock, service: ConnectionsService
    ) -> None:
        """Test that names with quotes are properly escaped."""
        httpx_mock.add_response(json={"value": []})

        service.list(name="O'Malley")

        sent_request = httpx_mock.get_request()
        if sent_request is None:
            raise Exception("No request was sent")

        # Verify the single quote was doubled (escaped) in the OData filter
        # The URL should contain O''Malley (with doubled single quote)
        url_str = str(sent_request.url)
        # Check that the filter contains the escaped quote
        assert "O%27%27Malley" in url_str or "O''Malley" in url_str.replace(
            "%27%27", "''"
        )

    def test_list_with_raw_list_response(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Test that list method handles raw list responses (not wrapped in 'value')."""
        # Some API endpoints return a raw list instead of OData format
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections?%24expand=connector%2Cfolder",
            status_code=200,
            json=[
                {
                    "id": "conn-1",
                    "name": "Direct List Connection",
                    "state": "active",
                    "elementInstanceId": 101,
                }
            ],
        )

        connections = service.list()

        assert isinstance(connections, list)
        assert len(connections) == 1
        assert connections[0].id == "conn-1"
        assert connections[0].name == "Direct List Connection"

    def test_get_jit_action_url_with_api_action(
        self, service: ConnectionsService
    ) -> None:
        """Test _get_jit_action_url extracts URL from first API action."""
        metadata = ConnectionMetadata(
            fields={},
            metadata={
                "method": {
                    "POST": {
                        "design": {
                            "actions": [
                                {
                                    "actionType": "reset",
                                    "name": "Reset Form",
                                },
                                {
                                    "actionType": "api",
                                    "name": "Load Issue Types",
                                    "apiConfiguration": {
                                        "method": "GET",
                                        "url": "elements/jira/projects/{project.id}/issuetypes",
                                    },
                                },
                            ]
                        }
                    }
                }
            },
        )

        url = service._get_jit_action_url(metadata)

        assert url == "elements/jira/projects/{project.id}/issuetypes"

    def test_metadata_with_jit_parameters(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Test metadata() triggers JIT fetch when parameters are provided."""
        element_instance_id = 123
        connector_key = "uipath-jira"
        tool_path = "Issue"
        parameters = {"project.id": "PROJ-123"}

        # Mock initial metadata response
        initial_response = {
            "fields": {
                "project.id": {"type": "string", "displayName": "Project ID"},
                "summary": {"type": "string", "displayName": "Summary"},
            },
            "metadata": {
                "method": {
                    "POST": {
                        "design": {
                            "actions": [
                                {
                                    "actionType": "api",
                                    "apiConfiguration": {
                                        "url": "elements/jira/projects/{project.id}/issuetypes"
                                    },
                                }
                            ]
                        }
                    }
                }
            },
        }

        # Mock JIT metadata response
        jit_response = {
            "fields": {
                "CustomIssueType": {
                    "type": "string",
                    "displayName": "Custom Issue Type",
                },
            },
        }

        # Add mock responses
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/{connector_key}/objects/{tool_path}/metadata",
            json=initial_response,
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/jira/projects/PROJ-123/issuetypes",
            json=jit_response,
        )

        metadata = service.metadata(
            element_instance_id, connector_key, tool_path, parameters
        )

        # Should return JIT metadata
        assert isinstance(metadata, ConnectionMetadata)
        assert "CustomIssueType" in metadata.fields

        # Verify both requests were made
        requests = httpx_mock.get_requests()
        assert len(requests) == 2

    @pytest.mark.httpx_mock(assert_all_responses_were_requested=False)
    async def test_metadata_with_max_jit_depth(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Test metadata() stops at max JIT depth to prevent infinite loops."""
        element_instance_id = 123
        connector_key = "uipath-jira"
        tool_path = "Issue"
        parameters = {"param": "value"}
        max_jit_depth = 5

        # Create a response that always has another action (infinite chain)
        def create_response_with_action(level: int):
            return {
                "fields": {
                    f"field_level_{level}": {
                        "type": "string",
                        "displayName": f"Field Level {level}",
                    },
                },
                "metadata": {
                    "method": {
                        "POST": {
                            "design": {
                                "actions": [
                                    {
                                        "actionType": "api",
                                        "apiConfiguration": {
                                            "url": f"elements/jira/level{level + 1}"
                                        },
                                    }
                                ]
                            }
                        }
                    }
                },
            }

        # Add initial response
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/{connector_key}/objects/{tool_path}/metadata",
            json=create_response_with_action(0),
        )

        # Add 10 more levels (more than max JIT depth) to test limit
        for level in range(1, 11):
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/jira/level{level}",
                json=create_response_with_action(level),
            )

        metadata = service.metadata(
            element_instance_id, connector_key, tool_path, parameters, max_jit_depth
        )

        # Should return metadata from level 5 (stopped at max JIT depth)
        assert isinstance(metadata, ConnectionMetadata)
        assert "field_level_5" in metadata.fields

        # Verify exactly 6 requests were made (initial + 5 JIT levels)
        requests = httpx_mock.get_requests()
        assert len(requests) == 6

    def test_metadata_stops_on_repeated_url(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Test metadata() stops early when action URL repeats."""
        element_instance_id = 123
        connector_key = "uipath-jira"
        tool_path = "Issue"
        parameters = {"project.id": "PROJ-123"}

        # First response with action URL
        level1_response = {
            "fields": {
                "field1": {"type": "string", "displayName": "Field 1"},
            },
            "metadata": {
                "method": {
                    "POST": {
                        "design": {
                            "actions": [
                                {
                                    "actionType": "api",
                                    "apiConfiguration": {
                                        "url": "elements/jira/projects/{project.id}/metadata"
                                    },
                                }
                            ]
                        }
                    }
                }
            },
        }

        # Second response with the same action URL
        level2_response = {
            "fields": {
                "field2": {"type": "string", "displayName": "Field 2"},
            },
            "metadata": {
                "method": {
                    "POST": {
                        "design": {
                            "actions": [
                                {
                                    "actionType": "api",
                                    "apiConfiguration": {
                                        "url": "elements/jira/projects/{project.id}/metadata"
                                    },
                                }
                            ]
                        }
                    }
                }
            },
        }

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/{connector_key}/objects/{tool_path}/metadata",
            json=level1_response,
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/{element_instance_id}/elements/jira/projects/PROJ-123/metadata",
            json=level2_response,
        )

        metadata = service.metadata(
            element_instance_id, connector_key, tool_path, parameters
        )

        # Should return metadata from level 2 (stopped because next URL is same)
        assert isinstance(metadata, ConnectionMetadata)
        assert "field2" in metadata.fields

        # Verify exactly 2 requests were made (initial + 1 JIT level, then stopped)
        requests = httpx_mock.get_requests()
        assert len(requests) == 2


@pytest.fixture
def simple_activity_metadata() -> ActivityMetadata:
    """Simple activity metadata for non-path tests."""
    return ActivityMetadata(
        object_path="/elements/test-connector/test-activity",
        method_name="POST",
        content_type="application/json",
        parameter_location_info=ActivityParameterLocationInfo(
            query_params=["query_param", "query_param2"],
            header_params=["custom_header", "custom_header2"],
            path_params=[],
            multipart_params=[],
            body_fields=["body_field1", "body_field2", "body_field3"],
        ),
    )


@pytest.fixture
def path_activity_metadata() -> ActivityMetadata:
    """Sample activity metadata for testing with all parameter types."""
    return ActivityMetadata(
        object_path="/elements/test-connector/users/{userId}/posts/{postId}",
        method_name="POST",
        content_type="application/json",
        parameter_location_info=ActivityParameterLocationInfo(
            query_params=[],
            header_params=[],
            path_params=["userId", "postId"],
            multipart_params=[],
            body_fields=[],
        ),
    )


@pytest.fixture
def multipart_activity_metadata() -> ActivityMetadata:
    """Sample multipart activity metadata for testing."""
    return ActivityMetadata(
        object_path="/elements/test-connector/upload",
        method_name="POST",
        content_type="multipart/form-data",
        parameter_location_info=ActivityParameterLocationInfo(
            query_params=[],
            header_params=[],
            path_params=[],
            multipart_params=["file_param"],
            body_fields=["description"],
        ),
        json_body_section="body",
    )


@pytest.fixture
def multipart_custom_section_metadata() -> ActivityMetadata:
    """Sample multipart activity metadata with custom json_body_section."""
    return ActivityMetadata(
        object_path="/elements/test-connector/rag",
        method_name="POST",
        content_type="multipart/form-data",
        parameter_location_info=ActivityParameterLocationInfo(
            query_params=[],
            header_params=[],
            path_params=[],
            multipart_params=["file_param"],
            body_fields=["prompt", "model"],
        ),
        json_body_section="RagRequest",
    )


class TestConnectorActivityInvocation:
    def test_invoke_activity_with_query_params(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test invoking with query parameters only."""
        connection_id = "test-connection-123"
        activity_input = {
            "query_param": "test search query",
            "query_param2": "additional query",
        }
        expected_response = {"results": [], "total": 0}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        # Check query parameters
        assert sent_request.url.params["query_param"] == "test search query"
        assert sent_request.url.params["query_param2"] == "additional query"

    def test_invoke_activity_with_header_params(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test invoking with header parameters only."""
        connection_id = "test-connection-123"
        activity_input = {
            "custom_header": "secret-api-key",
            "custom_header2": "client-123",
        }
        expected_response = {"authenticated": True}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        # Check custom headers
        assert sent_request.headers["custom_header"] == "secret-api-key"
        assert sent_request.headers["custom_header2"] == "client-123"

    def test_invoke_activity_sets_standard_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test invoking sets standard headers correctly."""
        connection_id = "test-connection-123"
        activity_input = {
            "body_field1": "Test Item",
        }
        expected_response = {"status": "success"}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        # Check standard headers
        assert sent_request.headers["x-uipath-originator"] == "uipath-python"
        assert sent_request.headers["x-uipath-source"] == "uipath-python"

    def test_invoke_activity_propagates_job_id_header(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Activity invocations carry x-uipath-job-id so GenAI calls can be stitched for licensing."""
        monkeypatch.setenv("UIPATH_JOB_KEY", "job-key-abc")
        connection_id = "test-connection-123"

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={})

        service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input={"body_field1": "x"},
        )

        sent_request = httpx_mock.get_requests()[1]
        assert sent_request.headers[HEADER_ACTIVITY_JOB_ID] == "job-key-abc"

    def test_invoke_activity_omits_job_id_header_when_unset(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No job-id header is sent when UIPATH_JOB_KEY is not set."""
        monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)
        connection_id = "test-connection-123"

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={})

        service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input={"body_field1": "x"},
        )

        sent_request = httpx_mock.get_requests()[1]
        assert HEADER_ACTIVITY_JOB_ID not in sent_request.headers

    def test_invoke_activity_with_body_fields(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test invoking with JSON body fields only."""
        connection_id = "test-connection-123"
        activity_input = {
            "body_field1": "Test Item",
            "body_field2": "This is a test item",
            "body_field3": "high",
        }
        expected_response = {"id": 456, "status": "created"}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        # Check JSON body
        request_json = json.loads(sent_request.content.decode())
        assert request_json == {
            "body_field1": "Test Item",
            "body_field2": "This is a test item",
            "body_field3": "high",
        }

    def test_invoke_activity_with_path_parameters(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        path_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test invoking with path parameters only."""
        connection_id = "test-connection-123"
        activity_input = {
            "userId": "user456",
            "postId": "post789",
        }
        expected_response = {"user": "user456", "post": "post789"}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=path_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        # Verify URL path substitution worked correctly
        assert sent_request.url.path.endswith(
            "/elements_/v3/element/instances/test-connection-123/elements/test-connector/users/user456/posts/post789"
        )

    def test_invoke_activity_bool_query_and_header_params_are_lowercase(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that booleans are sent as true/false, not Python's True/False."""
        connection_id = "test-connection-123"
        activity_input = {
            "query_param": True,
            "query_param2": False,
            "custom_header": True,
            "custom_header2": 3,
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={})

        service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        sent_request = httpx_mock.get_requests()[1]
        assert sent_request.url.params["query_param"] == "true"
        assert sent_request.url.params["query_param2"] == "false"
        assert sent_request.headers["custom_header"] == "true"
        assert sent_request.headers["custom_header2"] == "3"

    def test_invoke_activity_bool_path_param_is_lowercase(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        path_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that a boolean path parameter is substituted as false, not False."""
        connection_id = "test-connection-123"

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={})

        service.invoke_activity(
            activity_metadata=path_activity_metadata,
            connection_id=connection_id,
            activity_input={"userId": False, "postId": 7},
        )

        sent_request = httpx_mock.get_requests()[1]
        assert sent_request.url.path.endswith("/users/false/posts/7")

    def test_invoke_activity_multipart_request(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        multipart_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test invoking an Integration Service activity with multipart content."""
        connection_id = "test-connection-123"
        activity_input = {
            "file_param": b"test file content",
            "description": "Test file upload",
        }
        expected_response = {"upload_id": "upload123", "status": "success"}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=multipart_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        assert "multipart/form-data" in sent_request.headers.get("content-type", "")

    @pytest.mark.asyncio
    async def test_invoke_activity_async_json_request(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test async invocation of an Integration Service activity."""
        connection_id = "test-connection-123"
        activity_input = {
            "query_param": "test_query",
            "body_field1": "async_value1",
            "body_field2": "async_value2",
        }
        expected_response = {"result": "async_success", "data": {"id": 456}}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        response = await service.invoke_activity_async(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        assert response == expected_response

    def test_invoke_activity_with_none_values_filtered(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that None values are filtered out from the request."""
        connection_id = "test-connection-123"
        activity_input = {
            "query_param": "test_query",
            "custom_header": None,  # This should be filtered out
            "body_field1": "value1",
            "body_field2": None,  # This should be filtered out
        }
        expected_response = {"result": "success"}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        # custom_header should not be present since it was None
        assert "custom_header" not in sent_request.headers

        # Only non-None body fields should be present
        request_json = json.loads(sent_request.content.decode())
        assert request_json == {"body_field1": "value1"}

    def test_invoke_activity_unknown_parameter_is_ignored(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that unknown parameters are ignored."""
        connection_id = "test-connection-123"
        activity_input = {
            "unknown_param": "value",  # This parameter doesn't exist in metadata
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json={},
        )

        service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]
        assert "unknown_param" not in sent_request.url.params
        assert "unknown_param" not in str(sent_request.url.path)
        assert "unknown_param" not in sent_request.headers
        request_json = json.loads(sent_request.content.decode())
        assert "unknown_param" not in request_json

    def test_invoke_activity_unknown_parameter_is_ignored_multipart(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        multipart_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that unknown parameters are ignored in multipart requests."""
        connection_id = "test-connection-123"
        activity_input = {
            "unknown_param": "value",  # This parameter doesn't exist in metadata
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json={},
        )

        service.invoke_activity(
            activity_metadata=multipart_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        assert "unknown_param" not in sent_request.url.params
        assert "unknown_param" not in str(sent_request.url.path)
        assert "unknown_param" not in sent_request.headers
        body = sent_request.content.decode("utf-8", errors="replace")
        assert "unknown_param" not in body

    def test_invoke_activity_unsupported_content_type_raises_error(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
    ) -> None:
        """Test that unsupported content types raise a ValueError."""
        unsupported_metadata = ActivityMetadata(
            object_path="/elements/test-connector/test-activity",
            method_name="POST",
            content_type="application/xml",  # Unsupported content type
            parameter_location_info=ActivityParameterLocationInfo(
                query_params=[],
                header_params=[],
                path_params=[],
                multipart_params=[],
                body_fields=["xml_data"],
            ),
        )

        connection_id = "test-connection-123"
        activity_input = {"xml_data": "<test>data</test>"}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )

        with pytest.raises(
            ValueError, match="Unsupported content type: application/xml"
        ):
            service.invoke_activity(
                activity_metadata=unsupported_metadata,
                connection_id=connection_id,
                activity_input=activity_input,
            )

    def test_invoke_activity_empty_input(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Test invoking with empty input."""
        activity_metadata = ActivityMetadata(
            object_path="/elements/test-connector/ping",
            method_name="GET",
            content_type="application/json",
            parameter_location_info=ActivityParameterLocationInfo(
                query_params=[],
                header_params=[],
                path_params=[],
                multipart_params=[],
                body_fields=[],
            ),
        )

        connection_id = "test-connection-123"
        expected_response = {"status": "pong"}

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_id}",
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json=expected_response,
        )

        result = service.invoke_activity(
            activity_metadata=activity_metadata,
            connection_id=connection_id,
            activity_input={},
        )

        assert result == expected_response

    def test_invoke_activity_multipart_custom_json_body_section(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        multipart_custom_section_metadata: ActivityMetadata,
    ) -> None:
        """Test multipart request uses custom json_body_section name instead of 'body'."""
        connection_id = "test-connection-123"
        activity_input = {
            "file_param": b"test file content",
            "prompt": "Summarize this document",
            "model": "gpt-4",
        }
        expected_response = {"result": "summary text"}

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        _ = service.invoke_activity(
            activity_metadata=multipart_custom_section_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        assert "multipart/form-data" in sent_request.headers.get("content-type", "")

        # Parse the multipart body to verify part names
        content_type = sent_request.headers["content-type"]
        boundary = content_type.split("boundary=")[1]
        body = sent_request.content.decode("utf-8", errors="replace")
        parts = body.split(f"--{boundary}")

        # Find the part names in the multipart body
        part_names = []
        for part in parts:
            if 'name="' in part:
                name = part.split('name="')[1].split('"')[0]
                part_names.append(name)

        # The JSON body should be in "RagRequest" part, not "body"
        assert "RagRequest" in part_names
        assert "body" not in part_names
        assert "file_param" in part_names

    def test_invoke_activity_multipart_default_json_body_section(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
    ) -> None:
        """Test multipart request defaults to 'body' when json_body_section is None."""
        metadata = ActivityMetadata(
            object_path="/elements/test-connector/upload",
            method_name="POST",
            content_type="multipart/form-data",
            parameter_location_info=ActivityParameterLocationInfo(
                query_params=[],
                header_params=[],
                path_params=[],
                multipart_params=["file_param"],
                body_fields=["description"],
            ),
            # json_body_section is None (default)
        )
        connection_id = "test-connection-123"
        activity_input = {
            "file_param": b"file data",
            "description": "A file",
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={"ok": True})

        _ = service.invoke_activity(
            activity_metadata=metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        requests = httpx_mock.get_requests()
        sent_request = requests[1]

        content_type = sent_request.headers["content-type"]
        boundary = content_type.split("boundary=")[1]
        body = sent_request.content.decode("utf-8", errors="replace")
        parts = body.split(f"--{boundary}")

        part_names = []
        for part in parts:
            if 'name="' in part:
                name = part.split('name="')[1].split('"')[0]
                part_names.append(name)

        # Should default to "body" when json_body_section is None
        assert "body" in part_names
        assert "file_param" in part_names

    def test_invoke_activity_retrieves_connection_and_sends_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that invoke_activity retrieves the connection and sends its folder key."""
        connection_id = "test-connection-123"
        folder_key = "d6f5c54a-e2b2-4083-be93-623aa670ed40"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_id}",
            method="GET",
            status_code=200,
            json={
                "id": connection_id,
                "name": "Test Connection",
                "elementInstanceId": 123,
                "folder": {"key": folder_key},
            },
        )

        expected_response = {"status": "success"}
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        result = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input={"body_field1": "test value"},
        )

        requests = httpx_mock.get_requests()
        assert len(requests) == 2

        retrieve_request = requests[0]
        assert retrieve_request.method == "GET"
        assert f"/Connections/{connection_id}" in str(retrieve_request.url)

        activity_request = requests[1]
        assert activity_request.headers[HEADER_FOLDER_KEY] == folder_key
        assert result == expected_response

    @pytest.mark.asyncio
    async def test_invoke_activity_async_retrieves_connection_and_sends_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that invoke_activity_async retrieves the connection and sends its folder key."""
        connection_id = "test-connection-123"
        folder_key = "d6f5c54a-e2b2-4083-be93-623aa670ed40"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_id}",
            method="GET",
            status_code=200,
            json={
                "id": connection_id,
                "name": "Test Connection",
                "elementInstanceId": 123,
                "folder": {"key": folder_key},
            },
        )

        expected_response = {"result": "async_success"}
        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json=expected_response,
        )

        result = await service.invoke_activity_async(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input={"body_field1": "async_value"},
        )

        requests = httpx_mock.get_requests()
        assert len(requests) == 2

        retrieve_request = requests[0]
        assert retrieve_request.method == "GET"
        assert f"/Connections/{connection_id}" in str(retrieve_request.url)

        activity_request = requests[1]
        assert activity_request.headers[HEADER_FOLDER_KEY] == folder_key
        assert result == expected_response

    def test_invoke_activity_omits_folder_header_when_no_folder(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that folder key header is omitted when connection has no folder."""
        connection_id = "test-connection-123"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{connection_id}",
            method="GET",
            status_code=200,
            json={
                "id": connection_id,
                "name": "Test Connection",
                "elementInstanceId": 123,
                "folder": None,
            },
        )

        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json={"status": "success"},
        )

        _ = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input={"body_field1": "test value"},
        )

        requests = httpx_mock.get_requests()
        activity_request = requests[1]
        assert HEADER_FOLDER_KEY not in activity_request.headers

    def test_invoke_activity_uses_connection_id_from_retrieve_response(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that the activity URL uses connection.id from the retrieve response."""
        original_connection_id = "original-key-abc"
        resolved_connection_id = "resolved-id-456"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{original_connection_id}",
            method="GET",
            status_code=200,
            json={
                "id": resolved_connection_id,
                "name": "Test Connection",
                "elementInstanceId": 789,
                "folder": None,
            },
        )

        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json={"status": "success"},
        )

        _ = service.invoke_activity(
            activity_metadata=simple_activity_metadata,
            connection_id=original_connection_id,
            activity_input={"body_field1": "test value"},
        )

        requests = httpx_mock.get_requests()
        activity_request = requests[1]
        assert f"/element/instances/{resolved_connection_id}/" in str(
            activity_request.url
        )
        assert f"/element/instances/{original_connection_id}/" not in str(
            activity_request.url
        )

    @pytest.mark.asyncio
    async def test_invoke_activity_async_uses_connection_id_from_retrieve_response(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
        simple_activity_metadata: ActivityMetadata,
    ) -> None:
        """Test that the async activity URL uses connection.id from the retrieve response."""
        original_connection_id = "original-key-abc"
        resolved_connection_id = "resolved-id-456"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/connections_/api/v1/Connections/{original_connection_id}",
            method="GET",
            status_code=200,
            json={
                "id": resolved_connection_id,
                "name": "Test Connection",
                "elementInstanceId": 789,
                "folder": None,
            },
        )

        httpx_mock.add_response(
            method="POST",
            status_code=200,
            json={"status": "success"},
        )

        _ = await service.invoke_activity_async(
            activity_metadata=simple_activity_metadata,
            connection_id=original_connection_id,
            activity_input={"body_field1": "test value"},
        )

        requests = httpx_mock.get_requests()
        activity_request = requests[1]
        assert f"/element/instances/{resolved_connection_id}/" in str(
            activity_request.url
        )
        assert f"/element/instances/{original_connection_id}/" not in str(
            activity_request.url
        )


def _multipart_part(body: bytes, boundary: str, name: str) -> str:
    """Return the raw text of the multipart part with the given form-field name."""
    text = body.decode("utf-8", errors="replace")
    for part in text.split(f"--{boundary}"):
        if f'name="{name}"' in part:
            return part
    raise AssertionError(f"part {name!r} not found in multipart body")


class TestMultipartFileUpload:
    """Regression tests for the multipart serializer that handles file uploads.

    Before this fix, ``_build_activity_request_spec`` always built
    ``files[key] = (key, val, None)``, using the form-field name as the
    multipart filename and dropping the content type. Downstream services
    (e.g. Coupa's ``add_attachment`` endpoint) ended up storing every
    attachment with the literal name ``attachment[file]`` and no extension.

    The serializer now branches on the value type:

    * tuple  → passed through (caller controls filename + content type)
    * bytes  → legacy fallback, key as filename, octet-stream content type
    * scalar → plain multipart form field (no filename in Content-Disposition)
    """

    def test_invoke_activity_multipart_tuple_3_preserves_filename(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        multipart_activity_metadata: ActivityMetadata,
    ) -> None:
        """3-tuple input is forwarded verbatim, so the real filename + content type land on the wire."""
        connection_id = "test-connection-123"
        activity_input = {
            "file_param": ("invoice.pdf", b"%PDF-1.4 fake", "application/pdf"),
            "description": "Test file upload",
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={"ok": True})

        _ = service.invoke_activity(
            activity_metadata=multipart_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        sent_request = httpx_mock.get_requests()[1]
        boundary = sent_request.headers["content-type"].split("boundary=")[1]
        part = _multipart_part(sent_request.content, boundary, "file_param")

        assert 'filename="invoice.pdf"' in part
        assert "Content-Type: application/pdf" in part
        assert b"%PDF-1.4 fake" in sent_request.content

    def test_invoke_activity_multipart_tuple_2_preserves_filename(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        multipart_activity_metadata: ActivityMetadata,
    ) -> None:
        """2-tuple (filename, content) shorthand: filename preserved, httpx infers the content type."""
        connection_id = "test-connection-123"
        activity_input = {
            "file_param": ("invoice.pdf", b"%PDF-1.4 fake"),
            "description": "Test file upload",
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={"ok": True})

        _ = service.invoke_activity(
            activity_metadata=multipart_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        sent_request = httpx_mock.get_requests()[1]
        boundary = sent_request.headers["content-type"].split("boundary=")[1]
        part = _multipart_part(sent_request.content, boundary, "file_param")

        assert 'filename="invoice.pdf"' in part
        assert b"%PDF-1.4 fake" in sent_request.content

    def test_invoke_activity_multipart_bytes_backwards_compatible(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        multipart_activity_metadata: ActivityMetadata,
    ) -> None:
        """Existing callers passing raw bytes keep working — filename = form-field name (legacy)."""
        connection_id = "test-connection-123"
        activity_input = {
            "file_param": b"raw bytes",
            "description": "Test",
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={"ok": True})

        _ = service.invoke_activity(
            activity_metadata=multipart_activity_metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        sent_request = httpx_mock.get_requests()[1]
        boundary = sent_request.headers["content-type"].split("boundary=")[1]
        part = _multipart_part(sent_request.content, boundary, "file_param")

        # Legacy fallback: form-field name used as filename, octet-stream content type.
        assert 'filename="file_param"' in part
        assert "Content-Type: application/octet-stream" in part
        assert b"raw bytes" in sent_request.content

    def test_invoke_activity_multipart_scalar_is_plain_form_field(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
    ) -> None:
        """Scalar multipart_params get sent as plain form fields (no bogus filename)."""
        metadata = ActivityMetadata(
            object_path="/elements/test-connector/upload",
            method_name="POST",
            content_type="multipart/form-data",
            parameter_location_info=ActivityParameterLocationInfo(
                multipart_params=["file_param", "payload"],
                body_fields=[],
            ),
        )
        connection_id = "test-connection-123"
        activity_input = {
            "file_param": ("doc.pdf", b"data", "application/pdf"),
            "payload": "{}",
        }

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={"ok": True})

        _ = service.invoke_activity(
            activity_metadata=metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )

        sent_request = httpx_mock.get_requests()[1]
        boundary = sent_request.headers["content-type"].split("boundary=")[1]
        payload_part = _multipart_part(sent_request.content, boundary, "payload")

        # Scalar payload must NOT carry a filename in Content-Disposition.
        assert "filename=" not in payload_part
        assert "{}" in payload_part

    def test_invoke_activity_multipart_bool_scalar_is_lowercase(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
    ) -> None:
        """Boolean multipart form fields are sent as true/false, not True/False."""
        metadata = ActivityMetadata(
            object_path="/elements/test-connector/upload",
            method_name="POST",
            content_type="multipart/form-data",
            parameter_location_info=ActivityParameterLocationInfo(
                multipart_params=["flag"],
                body_fields=[],
            ),
        )
        connection_id = "test-connection-123"

        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={"ok": True})

        service.invoke_activity(
            activity_metadata=metadata,
            connection_id=connection_id,
            activity_input={"flag": True},
        )

        sent_request = httpx_mock.get_requests()[1]
        boundary = sent_request.headers["content-type"].split("boundary=")[1]
        flag_part = _multipart_part(sent_request.content, boundary, "flag")

        assert flag_part.rstrip().endswith("true")


PROCESS_KEY = "6f1c2a3b-4d5e-4f60-8a7b-9c0d1e2f3a4b"


@pytest.fixture
def deployed_job(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Iterator[None]:
    """A deployed Orchestrator job: a job key, a process key and no debug signal."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UIPATH_JOB_KEY", "job-key-abc")
    monkeypatch.setenv("UIPATH_PROCESS_UUID", PROCESS_KEY)
    monkeypatch.delenv("UIPATH_IS_DEBUG", raising=False)
    UiPathConfig.reset()
    yield
    UiPathConfig.reset()


class TestExecutableHeaders:
    """The access policy headers on an activity call: the automation that makes the call."""

    @staticmethod
    def _invoke(
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        metadata: ActivityMetadata,
        activity_input: dict[str, Any],
    ) -> httpx.Request:
        connection_id = "test-connection-123"
        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={})
        service.invoke_activity(
            activity_metadata=metadata,
            connection_id=connection_id,
            activity_input=activity_input,
        )
        return httpx_mock.get_requests()[1]

    def test_deployed_job_sends_agent_and_process_key(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
        deployed_job: None,
    ) -> None:
        sent = self._invoke(
            httpx_mock, service, simple_activity_metadata, {"body_field1": "x"}
        )

        assert sent.headers[HEADER_IS_EXECUTABLE_TYPE] == "Agent"
        assert sent.headers[HEADER_IS_EXECUTABLE_ID] == PROCESS_KEY

    async def test_async_invoke_sends_the_same_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
        deployed_job: None,
    ) -> None:
        connection_id = "test-connection-123"
        httpx_mock.add_response(
            method="GET",
            status_code=200,
            json={"id": connection_id, "name": "Test", "elementInstanceId": 1},
        )
        httpx_mock.add_response(method="POST", status_code=200, json={})

        await service.invoke_activity_async(
            activity_metadata=simple_activity_metadata,
            connection_id=connection_id,
            activity_input={"body_field1": "x"},
        )

        sent = httpx_mock.get_requests()[1]
        assert sent.headers[HEADER_IS_EXECUTABLE_TYPE] == "Agent"
        assert sent.headers[HEADER_IS_EXECUTABLE_ID] == PROCESS_KEY

    def test_process_key_is_sent_in_canonical_form(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
        deployed_job: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_PROCESS_UUID", "{" + PROCESS_KEY.upper() + "}")

        sent = self._invoke(
            httpx_mock, service, simple_activity_metadata, {"body_field1": "x"}
        )

        assert sent.headers[HEADER_IS_EXECUTABLE_ID] == PROCESS_KEY

    @pytest.mark.parametrize(
        ("env", "value"),
        [
            ("UIPATH_JOB_KEY", None),
            ("UIPATH_PROCESS_UUID", None),
            ("UIPATH_PROCESS_UUID", "not-a-guid"),
            ("UIPATH_IS_DEBUG", "true"),
        ],
        ids=["local-run", "no-process-key", "bad-process-key", "debug-run"],
    )
    def test_no_headers_outside_a_deployed_job(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
        deployed_job: None,
        monkeypatch: pytest.MonkeyPatch,
        env: str,
        value: str | None,
    ) -> None:
        if value is None:
            monkeypatch.delenv(env, raising=False)
        else:
            monkeypatch.setenv(env, value)

        sent = self._invoke(
            httpx_mock, service, simple_activity_metadata, {"body_field1": "x"}
        )

        assert HEADER_IS_EXECUTABLE_TYPE not in sent.headers
        assert HEADER_IS_EXECUTABLE_ID not in sent.headers

    def test_orchestrator_debug_job_sends_no_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        simple_activity_metadata: ActivityMetadata,
        deployed_job: None,
        tmp_path,
    ) -> None:
        # A Maestro solution debug runs a deployed process under a debug job.
        (tmp_path / "uipath.json").write_text(
            '{"runtime": {"internalArguments": {"isDebug": true}}}'
        )
        UiPathConfig.reset()

        sent = self._invoke(
            httpx_mock, service, simple_activity_metadata, {"body_field1": "x"}
        )

        assert HEADER_IS_EXECUTABLE_TYPE not in sent.headers

    @pytest.mark.parametrize(
        "name", ["x-uipath-is-executable-type", "X-UiPath-Is-Executable-Id"]
    )
    @pytest.mark.parametrize("in_job", [True, False], ids=["job", "local-run"])
    def test_activity_input_cannot_set_the_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        deployed_job: None,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        in_job: bool,
    ) -> None:
        if not in_job:
            monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)
        metadata = ActivityMetadata(
            object_path="/elements/test-connector/test-activity",
            method_name="POST",
            content_type="application/json",
            parameter_location_info=ActivityParameterLocationInfo(
                header_params=[name, "custom_header"],
                body_fields=["body_field1"],
            ),
        )

        sent = self._invoke(
            httpx_mock,
            service,
            metadata,
            {name: "AgenticProcess", "custom_header": "kept", "body_field1": "x"},
        )

        assert sent.headers["custom_header"] == "kept"
        values = [v for k, v in sent.headers.multi_items() if k.lower() == name.lower()]
        if in_job:
            expected = "Agent" if name.lower().endswith("type") else PROCESS_KEY
            assert values == [expected]
        else:
            assert values == []
