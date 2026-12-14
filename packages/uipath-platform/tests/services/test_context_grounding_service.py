import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from pydantic import ValidationError
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common._bindings import (
    GenericResourceOverwrite,
    _resource_overwrites,
)
from uipath.platform.constants import (
    ENV_JOB_KEY,
    HEADER_JOB_KEY,
    HEADER_USER_AGENT,
)
from uipath.platform.context_grounding import (
    BatchTransformCreationResponse,
    BatchTransformOutputColumn,
    BatchTransformResponse,
    BatchTransformStatus,
    BucketSourceConfig,
    Citation,
    CitationMode,
    ConfluenceSourceConfig,
    ContextGroundingIndex,
    ContextGroundingQueryResponse,
    DeepRagCreationResponse,
    DeepRagResponse,
    DropboxSourceConfig,
    GoogleDriveSourceConfig,
    Indexer,
    OneDriveSourceConfig,
    SearchMode,
    UnifiedQueryResult,
    UnifiedSearchScope,
)
from uipath.platform.context_grounding._context_grounding_service import (
    ContextGroundingService,
)
from uipath.platform.errors import (
    ContextGroundingIndexNotFoundError,
    IngestionInProgressException,
)
from uipath.platform.orchestrator._buckets_service import BucketsService
from uipath.platform.orchestrator._folder_service import FolderService


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: pytest.MonkeyPatch,
) -> ContextGroundingService:
    monkeypatch.setenv("UIPATH_FOLDER_PATH", "test-folder-path")
    folders_service = FolderService(config=config, execution_context=execution_context)
    buckets_service = BucketsService(config=config, execution_context=execution_context)
    return ContextGroundingService(
        config=config,
        execution_context=execution_context,
        folders_service=folders_service,
        buckets_service=buckets_service,
    )


@pytest.fixture
def service_no_folder(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: pytest.MonkeyPatch,
) -> ContextGroundingService:
    monkeypatch.delenv("UIPATH_FOLDER_PATH", raising=False)
    monkeypatch.delenv("UIPATH_FOLDER_KEY", raising=False)
    folders_service = FolderService(config=config, execution_context=execution_context)
    buckets_service = BucketsService(config=config, execution_context=execution_context)
    return ContextGroundingService(
        config=config,
        execution_context=execution_context,
        folders_service=folders_service,
        buckets_service=buckets_service,
    )


class TestContextGroundingService:
    def test_search(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1/search",
            status_code=200,
            json=[
                {
                    "source": "test-source",
                    "page_number": "1",
                    "content": "Test content",
                    "metadata": {
                        "operation_id": "test-op",
                        "strategy": "test-strategy",
                    },
                    "score": 0.95,
                }
            ],
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        response = service.search(
            name="test-index", query="test query", number_of_results=1
        )

        assert isinstance(response, list)
        assert len(response) == 1
        assert isinstance(response[0], ContextGroundingQueryResponse)
        assert response[0].source == "test-source"
        assert response[0].page_number == "1"
        assert response[0].content == "Test content"
        assert response[0].metadata.operation_id == "test-op"
        assert response[0].metadata.strategy == "test-strategy"
        assert response[0].score == 0.95

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert sent_requests[3].url == f"{base_url}{org}{tenant}/ecs_/v1/search"

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.search/{version}"
        )

    @pytest.mark.anyio
    async def test_search_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1/search",
            status_code=200,
            json=[
                {
                    "source": "test-source",
                    "page_number": "1",
                    "content": "Test content",
                    "metadata": {
                        "operation_id": "test-op",
                        "strategy": "test-strategy",
                    },
                    "score": 0.95,
                }
            ],
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        response = await service.search_async(
            name="test-index", query="test query", number_of_results=1
        )

        assert isinstance(response, list)
        assert len(response) == 1
        assert isinstance(response[0], ContextGroundingQueryResponse)
        assert response[0].source == "test-source"
        assert response[0].page_number == "1"
        assert response[0].content == "Test content"
        assert response[0].metadata.operation_id == "test-op"
        assert response[0].metadata.strategy == "test-strategy"
        assert response[0].score == 0.95

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert sent_requests[3].url == f"{base_url}{org}{tenant}/ecs_/v1/search"

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.search_async/{version}"
        )

    def test_retrieve(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        index = service.retrieve(name="test-index")

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "test-index-id"
        assert index.name == "test-index"
        assert index.last_ingestion_status == "Completed"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[1].method == "GET"
        assert (
            sent_requests[1].url
            == f"{base_url}{org}{tenant}/ecs_/v2/indexes?%24filter=Name+eq+%27test-index%27&%24expand=dataSource"
        )

        assert HEADER_USER_AGENT in sent_requests[1].headers
        assert (
            sent_requests[1].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve/{version}"
        )

    @pytest.mark.anyio
    async def test_retrieve_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        index = await service.retrieve_async(name="test-index")

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "test-index-id"
        assert index.name == "test-index"
        assert index.last_ingestion_status == "Completed"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[1].method == "GET"
        assert (
            sent_requests[1].url
            == f"{base_url}{org}{tenant}/ecs_/v2/indexes?%24filter=Name+eq+%27test-index%27&%24expand=dataSource"
        )

        assert HEADER_USER_AGENT in sent_requests[1].headers
        assert (
            sent_requests[1].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve_async/{version}"
        )

    def test_list(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "index-id-1",
                        "name": "index-one",
                        "lastIngestionStatus": "Completed",
                    },
                    {
                        "id": "index-id-2",
                        "name": "index-two",
                        "lastIngestionStatus": "Queued",
                    },
                ]
            },
        )

        indexes = service.list()

        assert isinstance(indexes, list)
        assert len(indexes) == 2
        assert all(isinstance(i, ContextGroundingIndex) for i in indexes)
        assert indexes[0].id == "index-id-1"
        assert indexes[0].name == "index-one"
        assert indexes[1].id == "index-id-2"
        assert indexes[1].name == "index-two"

        sent_requests = httpx_mock.get_requests()
        assert sent_requests[1].method == "GET"
        assert (
            sent_requests[1].url
            == f"{base_url}{org}{tenant}/ecs_/v2/indexes?%24expand=dataSource"
        )
        assert HEADER_USER_AGENT in sent_requests[1].headers
        assert (
            sent_requests[1].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.list/{version}"
        )

    @pytest.mark.anyio
    async def test_list_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "index-id-1",
                        "name": "index-one",
                        "lastIngestionStatus": "Completed",
                    },
                ]
            },
        )

        indexes = await service.list_async()

        assert isinstance(indexes, list)
        assert len(indexes) == 1
        assert isinstance(indexes[0], ContextGroundingIndex)
        assert indexes[0].id == "index-id-1"

        sent_requests = httpx_mock.get_requests()
        assert sent_requests[1].method == "GET"
        assert (
            sent_requests[1].url
            == f"{base_url}{org}{tenant}/ecs_/v2/indexes?%24expand=dataSource"
        )
        assert HEADER_USER_AGENT in sent_requests[1].headers
        assert (
            sent_requests[1].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.list_async/{version}"
        )

    def test_list_empty(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$expand=dataSource",
            status_code=200,
            json={"value": []},
        )

        indexes = service.list()

        assert indexes == []

    def test_retrieve_across_folders(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "index-1",
                        "name": "index-folder-a",
                        "lastIngestionStatus": "Completed",
                        "folderKey": "folder-key-a",
                    },
                    {
                        "id": "index-2",
                        "name": "index-folder-b",
                        "lastIngestionStatus": "Queued",
                        "folderKey": "folder-key-b",
                    },
                ]
            },
        )

        indexes = service.retrieve_across_folders()

        assert isinstance(indexes, list)
        assert len(indexes) == 2
        assert isinstance(indexes[0], ContextGroundingIndex)
        assert indexes[0].id == "index-1"
        assert indexes[0].name == "index-folder-a"
        assert indexes[1].id == "index-2"
        assert indexes[1].name == "index-folder-b"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert "/ecs_/v2/indexes/allacrossfolders" in str(sent_requests[0].url)
        # Verify no folder key header is sent
        assert "x-uipath-folderkey" not in sent_requests[0].headers

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve_across_folders/{version}"
        )

    def test_retrieve_across_folders_with_name_filter(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'my-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "index-1",
                        "name": "my-index",
                        "lastIngestionStatus": "Completed",
                    },
                ]
            },
        )

        indexes = service.retrieve_across_folders(name="my-index")

        assert isinstance(indexes, list)
        assert len(indexes) == 1
        assert indexes[0].name == "my-index"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert "allacrossfolders" in str(sent_requests[0].url)
        assert "x-uipath-folderkey" not in sent_requests[0].headers

    @pytest.mark.anyio
    async def test_retrieve_across_folders_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "index-1",
                        "name": "index-folder-a",
                        "lastIngestionStatus": "Completed",
                        "folderKey": "folder-key-a",
                    },
                    {
                        "id": "index-2",
                        "name": "index-folder-b",
                        "lastIngestionStatus": "Queued",
                        "folderKey": "folder-key-b",
                    },
                ]
            },
        )

        indexes = await service.retrieve_across_folders_async()

        assert isinstance(indexes, list)
        assert len(indexes) == 2
        assert isinstance(indexes[0], ContextGroundingIndex)
        assert indexes[0].id == "index-1"
        assert indexes[0].name == "index-folder-a"
        assert indexes[1].id == "index-2"
        assert indexes[1].name == "index-folder-b"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert "/ecs_/v2/indexes/allacrossfolders" in str(sent_requests[0].url)
        # Verify no folder key header is sent
        assert "x-uipath-folderkey" not in sent_requests[0].headers

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve_across_folders_async/{version}"
        )

    def test_retrieve_across_folders_empty(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource",
            status_code=200,
            json={"value": []},
        )

        indexes = service.retrieve_across_folders()

        assert isinstance(indexes, list)
        assert len(indexes) == 0

    def test_retrieve_falls_back_to_across_folders_when_no_folder_context(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """When no folder_key/folder_path is configured, retrieve should fall back to retrieve_across_folders."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'test-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                        "folderKey": "resolved-folder-key",
                    }
                ]
            },
        )

        index = service_no_folder.retrieve(name="test-index")

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "test-index-id"
        assert index.name == "test-index"
        assert index.folder_key == "resolved-folder-key"

        sent_requests = httpx_mock.get_requests()
        assert len(sent_requests) == 1
        assert "/ecs_/v2/indexes/allacrossfolders" in str(sent_requests[0].url)
        assert "x-uipath-folderkey" not in sent_requests[0].headers

    @pytest.mark.anyio
    async def test_retrieve_async_falls_back_to_across_folders_when_no_folder_context(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """When no folder_key/folder_path is configured, retrieve_async should fall back to retrieve_across_folders_async."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'test-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                        "folderKey": "resolved-folder-key",
                    }
                ]
            },
        )

        index = await service_no_folder.retrieve_async(name="test-index")

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "test-index-id"
        assert index.folder_key == "resolved-folder-key"

        sent_requests = httpx_mock.get_requests()
        assert len(sent_requests) == 1
        assert "/ecs_/v2/indexes/allacrossfolders" in str(sent_requests[0].url)

    def test_retrieve_system_indexes(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-index-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    },
                    {
                        "id": "sys-index-2",
                        "name": "system-other-index",
                        "lastIngestionStatus": "Completed",
                    },
                ]
            },
        )

        indexes = service._retrieve_system_indexes()

        assert isinstance(indexes, list)
        assert len(indexes) == 2
        assert isinstance(indexes[0], ContextGroundingIndex)
        assert indexes[0].id == "sys-index-1"
        assert indexes[0].name == "system-template-index"

        sent_requests = httpx_mock.get_requests()
        assert sent_requests[0].method == "GET"
        assert "/ecs_/v2/indexes/allsystemindexes" in str(sent_requests[0].url)
        assert "x-uipath-folderkey" not in sent_requests[0].headers

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService._retrieve_system_indexes/{version}"
        )

    def test_retrieve_system_indexes_with_name_filter(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-index-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    },
                ]
            },
        )

        indexes = service._retrieve_system_indexes(name="system-template-index")

        assert len(indexes) == 1
        assert indexes[0].name == "system-template-index"

        sent_requests = httpx_mock.get_requests()
        assert "allsystemindexes" in str(sent_requests[0].url)
        assert "x-uipath-folderkey" not in sent_requests[0].headers

    @pytest.mark.anyio
    async def test_retrieve_system_indexes_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-index-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        indexes = await service._retrieve_system_indexes_async()

        assert len(indexes) == 1
        assert indexes[0].id == "sys-index-1"

        sent_requests = httpx_mock.get_requests()
        assert sent_requests[0].method == "GET"
        assert "/ecs_/v2/indexes/allsystemindexes" in str(sent_requests[0].url)
        assert "x-uipath-folderkey" not in sent_requests[0].headers

        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService._retrieve_system_indexes_async/{version}"
        )

    def test_retrieve_system_indexes_escapes_single_quote_in_name(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'O''Brien'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-1",
                        "name": "O'Brien",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        indexes = service._retrieve_system_indexes(name="O'Brien")

        assert len(indexes) == 1
        assert indexes[0].name == "O'Brien"

    def test_retrieve_across_folders_escapes_single_quote_in_name(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'O''Brien'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "idx-1",
                        "name": "O'Brien",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        indexes = service.retrieve_across_folders(name="O'Brien")

        assert len(indexes) == 1
        assert indexes[0].name == "O'Brien"

    def test_retrieve_system_indexes_empty(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource",
            status_code=200,
            json={"value": []},
        )

        indexes = service._retrieve_system_indexes()

        assert indexes == []

    def test_retrieve_raises_typed_not_found_when_across_folders_empty(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'missing-index'",
            status_code=200,
            json={"value": []},
        )

        with pytest.raises(ContextGroundingIndexNotFoundError) as exc_info:
            service_no_folder.retrieve(name="missing-index")

        assert exc_info.value.index_name == "missing-index"

    @pytest.mark.anyio
    async def test_retrieve_async_raises_typed_not_found_when_across_folders_empty(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'missing-index'",
            status_code=200,
            json={"value": []},
        )

        with pytest.raises(ContextGroundingIndexNotFoundError):
            await service_no_folder.retrieve_async(name="missing-index")

    def test_retrieve_falls_back_to_system_indexes_when_flag_true(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={"value": []},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        index = service_no_folder.retrieve(
            name="system-template-index", include_system_indexes=True
        )

        assert index.id == "sys-1"
        assert index.name == "system-template-index"

        sent_requests = httpx_mock.get_requests()
        assert len(sent_requests) == 2
        assert "/ecs_/v2/indexes/allacrossfolders" in str(sent_requests[0].url)
        assert "/ecs_/v2/indexes/allsystemindexes" in str(sent_requests[1].url)

    def test_retrieve_does_not_fall_back_to_system_indexes_when_flag_false(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'missing-index'",
            status_code=200,
            json={"value": []},
        )

        with pytest.raises(ContextGroundingIndexNotFoundError):
            service_no_folder.retrieve(name="missing-index")

        sent_requests = httpx_mock.get_requests()
        assert len(sent_requests) == 1
        assert "/ecs_/v2/indexes/allacrossfolders" in str(sent_requests[0].url)

    def test_retrieve_skips_system_indexes_when_across_folders_resolves(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'tenant-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "tenant-1",
                        "name": "tenant-index",
                        "lastIngestionStatus": "Completed",
                        "folderKey": "folder-x",
                    }
                ]
            },
        )

        index = service_no_folder.retrieve(
            name="tenant-index", include_system_indexes=True
        )

        assert index.id == "tenant-1"

        sent_requests = httpx_mock.get_requests()
        assert len(sent_requests) == 1
        assert "/ecs_/v2/indexes/allacrossfolders" in str(sent_requests[0].url)

    def test_retrieve_falls_back_to_system_indexes_after_folder_lookup_misses(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'system-template-index'&$expand=dataSource",
            status_code=200,
            json={"value": []},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        index = service.retrieve(
            name="system-template-index",
            folder_path="test-folder-path",
            include_system_indexes=True,
        )

        assert index.id == "sys-1"

    @pytest.mark.anyio
    async def test_retrieve_async_falls_back_to_system_indexes_when_flag_true(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={"value": []},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        index = await service_no_folder.retrieve_async(
            name="system-template-index", include_system_indexes=True
        )

        assert index.id == "sys-1"

    def test_retrieve_with_flag_raises_when_system_indexes_also_empty(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'missing-index'",
            status_code=200,
            json={"value": []},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'missing-index'",
            status_code=200,
            json={"value": []},
        )

        with pytest.raises(ContextGroundingIndexNotFoundError):
            service_no_folder.retrieve(
                name="missing-index", include_system_indexes=True
            )

    def test_unified_search_forwards_include_system_indexes(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={"value": []},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1.2/search/sys-1",
            status_code=200,
            json={
                "semanticResults": {
                    "values": [],
                    "metadata": {"operation_id": "op-1", "strategy": "semantic"},
                }
            },
        )

        result = service_no_folder.unified_search(
            name="system-template-index",
            query="hello",
            include_system_indexes=True,
        )

        assert isinstance(result, UnifiedQueryResult)

        sent_requests = httpx_mock.get_requests()
        assert any("allsystemindexes" in str(r.url) for r in sent_requests)
        assert any("search/sys-1" in str(r.url) for r in sent_requests)

    @pytest.mark.anyio
    async def test_unified_search_async_forwards_include_system_indexes(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={"value": []},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allsystemindexes?$expand=dataSource&$filter=Name eq 'system-template-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "sys-1",
                        "name": "system-template-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1.2/search/sys-1",
            status_code=200,
            json={
                "semanticResults": {
                    "values": [],
                    "metadata": {"operation_id": "op-1", "strategy": "semantic"},
                }
            },
        )

        result = await service_no_folder.unified_search_async(
            name="system-template-index",
            query="hello",
            include_system_indexes=True,
        )

        assert isinstance(result, UnifiedQueryResult)

        sent_requests = httpx_mock.get_requests()
        assert any("allsystemindexes" in str(r.url) for r in sent_requests)
        assert any("search/sys-1" in str(r.url) for r in sent_requests)

    def test_search_uses_index_folder_key_when_no_folder_context(
        self,
        httpx_mock: HTTPXMock,
        service_no_folder: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """When no folder context is configured, search should use the index's folder_key for the search request."""
        # retrieve falls back to across_folders
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/allacrossfolders?$expand=dataSource&$filter=Name eq 'test-index'",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                        "folderKey": "resolved-folder-key",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1/search",
            status_code=200,
            json=[
                {
                    "source": "test-source",
                    "page_number": "1",
                    "content": "Test content",
                    "metadata": {
                        "operation_id": "test-op",
                        "strategy": "test-strategy",
                    },
                    "score": 0.95,
                }
            ],
        )

        response = service_no_folder.search(
            name="test-index", query="test query", number_of_results=1
        )

        assert len(response) == 1
        assert response[0].content == "Test content"

        sent_requests = httpx_mock.get_requests()
        # First request: across_folders retrieve, second: search
        search_request = sent_requests[1]
        assert search_request.method == "POST"
        assert "x-uipath-folderkey" in search_request.headers
        assert search_request.headers["x-uipath-folderkey"] == "resolved-folder-key"

    def test_create_index_bucket(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/create",
            status_code=200,
            json={
                "id": "new-index-id",
                "name": "test-bucket-index",
                "description": "Test bucket index",
                "lastIngestionStatus": "Queued",
                "dataSource": {"bucketName": "test-bucket", "folder": "/test/folder"},
            },
        )

        source = BucketSourceConfig(
            bucket_name="test-bucket",
            folder_path="/test/folder",
            directory_path="/",
            file_type="pdf",
        )

        index = service.create_index(
            name="test-bucket-index",
            description="Test bucket index",
            source=source,
            extraction_strategy="LLMV4",
        )

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "new-index-id"
        assert index.name == "test-bucket-index"
        assert index.description == "Test bucket index"
        assert index.last_ingestion_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        assert len(sent_requests) == 2

        create_request = sent_requests[1]
        assert create_request.method == "POST"
        assert create_request.url == f"{base_url}{org}{tenant}/ecs_/v2/indexes/create"
        assert HEADER_USER_AGENT in create_request.headers
        assert (
            create_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.create_index/{version}"
        )

        request_data = json.loads(create_request.content)
        assert request_data["name"] == "test-bucket-index"
        assert request_data["description"] == "Test bucket index"
        assert (
            request_data["dataSource"]["@odata.type"]
            == "#UiPath.Vdbs.Domain.Api.V20Models.StorageBucketDataSourceRequest"
        )
        assert request_data["dataSource"]["bucketName"] == "test-bucket"
        assert request_data["dataSource"]["folder"] == "/test/folder"
        assert request_data["dataSource"]["directoryPath"] == "/"
        assert request_data["dataSource"]["fileNameGlob"] == "**/*.pdf"
        assert request_data["extractionStrategy"] == "LLMV4"

    def test_create_index_google_drive(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/create",
            status_code=200,
            json={
                "id": "google-index-id",
                "name": "test-google-index",
                "description": "Test Google Drive index",
                "lastIngestionStatus": "Queued",
                "dataSource": {"connectionId": "conn-123", "folder": "/test/folder"},
            },
        )

        source = GoogleDriveSourceConfig(
            connection_id="conn-123",
            connection_name="Google Drive Connection",
            leaf_folder_id="folder-456",
            directory_path="/shared-docs",
            folder_path="/test/folder",
            file_type="docx",
            indexer=Indexer(
                cron_expression="0 18 * * 2", time_zone_id="Pacific Standard Time"
            ),
        )

        index = service.create_index(
            name="test-google-index",
            description="Test Google Drive index",
            source=source,
        )

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "google-index-id"
        assert index.name == "test-google-index"

        sent_requests = httpx_mock.get_requests()
        create_request = sent_requests[1]

        request_data = json.loads(create_request.content)
        assert (
            request_data["dataSource"]["@odata.type"]
            == "#UiPath.Vdbs.Domain.Api.V20Models.GoogleDriveDataSourceRequest"
        )
        assert request_data["dataSource"]["connectionId"] == "conn-123"
        assert request_data["dataSource"]["connectionName"] == "Google Drive Connection"
        assert request_data["dataSource"]["leafFolderId"] == "folder-456"
        assert request_data["dataSource"]["directoryPath"] == "/shared-docs"
        assert request_data["dataSource"]["fileNameGlob"] == "**/*.docx"
        assert request_data["dataSource"]["indexer"]["cronExpression"] == "0 18 * * 2"
        assert (
            request_data["dataSource"]["indexer"]["timeZoneId"]
            == "Pacific Standard Time"
        )

    def test_create_index_dropbox(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/create",
            status_code=200,
            json={
                "id": "dropbox-index-id",
                "name": "test-dropbox-index",
                "lastIngestionStatus": "Queued",
            },
        )

        source = DropboxSourceConfig(
            connection_id="dropbox-conn-789",
            connection_name="Dropbox Connection",
            directory_path="/company-files",
            folder_path="/test/folder",
        )

        index = service.create_index(name="test-dropbox-index", source=source)

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "dropbox-index-id"

        sent_requests = httpx_mock.get_requests()
        create_request = sent_requests[1]

        request_data = json.loads(create_request.content)
        assert (
            request_data["dataSource"]["@odata.type"]
            == "#UiPath.Vdbs.Domain.Api.V20Models.DropboxDataSourceRequest"
        )
        assert request_data["dataSource"]["connectionId"] == "dropbox-conn-789"
        assert request_data["dataSource"]["connectionName"] == "Dropbox Connection"
        assert request_data["dataSource"]["directoryPath"] == "/company-files"
        assert request_data["dataSource"]["fileNameGlob"] == "**/*"
        assert "preProcessing" not in request_data
        assert "extractionStrategy" not in request_data

    def test_create_index_onedrive(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/create",
            status_code=200,
            json={
                "id": "onedrive-index-id",
                "name": "test-onedrive-index",
                "lastIngestionStatus": "Queued",
            },
        )

        source = OneDriveSourceConfig(
            connection_id="onedrive-conn-101",
            connection_name="OneDrive Connection",
            leaf_folder_id="onedrive-folder-202",
            directory_path="/reports",
            folder_path="/test/folder",
            file_type="xlsx",
        )

        index = service.create_index(name="test-onedrive-index", source=source)

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "onedrive-index-id"

        sent_requests = httpx_mock.get_requests()
        create_request = sent_requests[1]

        request_data = json.loads(create_request.content)
        assert (
            request_data["dataSource"]["@odata.type"]
            == "#UiPath.Vdbs.Domain.Api.V20Models.OneDriveDataSourceRequest"
        )
        assert request_data["dataSource"]["connectionId"] == "onedrive-conn-101"
        assert request_data["dataSource"]["leafFolderId"] == "onedrive-folder-202"
        assert request_data["dataSource"]["fileNameGlob"] == "**/*.xlsx"

    def test_create_index_confluence(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/create",
            status_code=200,
            json={
                "id": "confluence-index-id",
                "name": "test-confluence-index",
                "lastIngestionStatus": "Queued",
            },
        )

        source = ConfluenceSourceConfig(
            connection_id="confluence-conn-303",
            connection_name="Confluence Connection",
            space_id="space-404",
            directory_path="/wiki-docs",
            folder_path="/test/folder",
        )

        index = service.create_index(name="test-confluence-index", source=source)

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "confluence-index-id"

        sent_requests = httpx_mock.get_requests()
        create_request = sent_requests[1]

        request_data = json.loads(create_request.content)
        assert (
            request_data["dataSource"]["@odata.type"]
            == "#UiPath.Vdbs.Domain.Api.V20Models.ConfluenceDataSourceRequest"
        )
        assert request_data["dataSource"]["connectionId"] == "confluence-conn-303"
        assert request_data["dataSource"]["connectionName"] == "Confluence Connection"

    @pytest.mark.anyio
    async def test_create_index_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/create",
            status_code=200,
            json={
                "id": "async-index-id",
                "name": "test-async-index",
                "description": "Test async index",
                "lastIngestionStatus": "Queued",
            },
        )

        source = BucketSourceConfig(
            bucket_name="async-bucket",
            folder_path="/async/folder",
        )

        index = await service.create_index_async(
            name="test-async-index", description="Test async index", source=source
        )

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "async-index-id"
        assert index.name == "test-async-index"

        sent_requests = httpx_mock.get_requests()
        create_request = sent_requests[1]
        assert create_request.method == "POST"
        assert HEADER_USER_AGENT in create_request.headers
        assert (
            create_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.create_index_async/{version}"
        )

    def test_create_index_missing_bucket_name(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        # Pydantic will raise ValidationError for missing required fields
        with pytest.raises(ValidationError, match="bucket_name"):
            BucketSourceConfig(folder_path="/test/folder")  # type: ignore[call-arg]

    def test_create_index_missing_google_drive_fields(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        # Pydantic will raise ValidationError for missing required fields
        with pytest.raises(ValidationError, match="connection_name"):
            GoogleDriveSourceConfig(  # type: ignore[call-arg]
                connection_id="conn-123",
                folder_path="/test/folder",
            )

    def test_create_index_with_extraction_strategy(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/create",
            status_code=200,
            json={
                "id": "custom-strategy-index-id",
                "name": "test-custom-strategy-index",
                "lastIngestionStatus": "Queued",
                "extractionStrategy": "NativeV1",
                "embeddingsEnabled": True,
                "isEncrypted": True,
            },
        )

        source = BucketSourceConfig(
            bucket_name="test-bucket",
            folder_path="/test/folder",
        )

        index = service.create_index(
            name="test-custom-strategy-index",
            source=source,
            extraction_strategy="NativeV1",
            embeddings_enabled=True,
            is_encrypted=True,
        )

        assert isinstance(index, ContextGroundingIndex)
        assert index.extraction_strategy == "NativeV1"
        assert index.embeddings_enabled is True
        assert index.is_encrypted is True

        sent_requests = httpx_mock.get_requests()
        create_request = sent_requests[1]

        request_data = json.loads(create_request.content)
        assert request_data["extractionStrategy"] == "NativeV1"
        assert request_data["embeddingsEnabled"] is True
        assert request_data["isEncrypted"] is True

    def test_all_requests_pass_spec_parameters(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Verify that all requests pass spec.method, spec.endpoint, spec.params, and spec.headers correctly."""
        # Mock folder service to always return the test folder key
        with patch.object(
            service._folders_service, "retrieve_key", return_value="test-folder-key"
        ):
            # Test retrieve_across_folders method (no folder key header)
            with patch.object(service, "request") as mock_request:
                mock_response = MagicMock()
                mock_response.json.return_value = {
                    "value": [
                        {
                            "id": "test-index-id",
                            "name": "test-index",
                            "lastIngestionStatus": "Completed",
                        }
                    ]
                }
                mock_request.return_value = mock_response

                service.retrieve_across_folders()

                assert mock_request.called
                call_args = mock_request.call_args
                assert call_args[0][0] == "GET"
                assert str(call_args[0][1]) == "/ecs_/v2/indexes/allacrossfolders"
                assert "params" in call_args[1]
                assert call_args[1]["params"]["$expand"] == "dataSource"
                # Verify NO folder key header is sent
                assert "headers" not in call_args[
                    1
                ] or "x-uipath-folderkey" not in call_args[1].get("headers", {})

            # Test retrieve method
            with patch.object(service, "request") as mock_request:
                mock_response = MagicMock()
                mock_response.json.return_value = {
                    "value": [
                        {
                            "id": "test-index-id",
                            "name": "test-index",
                            "lastIngestionStatus": "Completed",
                        }
                    ]
                }
                mock_request.return_value = mock_response

                service.retrieve(name="test-index")

                # Verify request was called with spec parameters
                assert mock_request.called
                call_args = mock_request.call_args
                # Check positional args (method and endpoint)
                assert call_args[0][0] == "GET"  # method
                assert str(call_args[0][1]) == "/ecs_/v2/indexes"  # endpoint
                # Check keyword args (params and headers)
                assert "params" in call_args[1]
                assert call_args[1]["params"]["$filter"] == "Name eq 'test-index'"
                assert call_args[1]["params"]["$expand"] == "dataSource"
                assert "headers" in call_args[1]
                assert "x-uipath-folderkey" in call_args[1]["headers"]
                assert (
                    call_args[1]["headers"]["x-uipath-folderkey"] == "test-folder-key"
                )

            # Test search method: the index lookup goes through request, the
            # search through its own retry of it
            with (
                patch.object(service, "request") as mock_request,
                patch(
                    "uipath.platform.context_grounding._context_grounding_service._request_search"
                ) as mock_search_request,
            ):
                retrieve_response = MagicMock()
                retrieve_response.json.return_value = {
                    "value": [
                        {
                            "id": "test-index-id",
                            "name": "test-index",
                            "lastIngestionStatus": "Completed",
                        }
                    ]
                }
                mock_request.return_value = retrieve_response
                search_response = MagicMock()
                search_response.json.return_value = []
                mock_search_request.return_value = search_response

                service.search(
                    name="test-index", query="test query", number_of_results=10
                )

                # Check the search request
                assert mock_request.call_count == 1
                assert mock_search_request.call_count == 1
                search_call = mock_search_request.call_args
                assert search_call[0][0] is service
                search_call = (search_call[0][1:], search_call[1])
                assert search_call[0][0] == "POST"  # method
                assert str(search_call[0][1]) == "/ecs_/v1/search"  # endpoint
                assert "json" in search_call[1]
                assert search_call[1]["json"]["query"]["query"] == "test query"
                assert search_call[1]["json"]["query"]["numberOfResults"] == 10
                assert "headers" in search_call[1]
                assert "x-uipath-folderkey" in search_call[1]["headers"]
                assert (
                    search_call[1]["headers"]["x-uipath-folderkey"] == "test-folder-key"
                )

            # Test create_index method
            with patch.object(service, "request") as mock_request:
                mock_response = MagicMock()
                mock_response.json.return_value = {
                    "id": "new-index-id",
                    "name": "test-new-index",
                    "lastIngestionStatus": "Queued",
                }
                mock_request.return_value = mock_response

                source = BucketSourceConfig(
                    bucket_name="test-bucket",
                    folder_path="/test/folder",
                    directory_path="/",
                )
                service.create_index(name="test-new-index", source=source)

                assert mock_request.called
                call_args = mock_request.call_args
                assert call_args[0][0] == "POST"  # method
                assert str(call_args[0][1]) == "/ecs_/v2/indexes/create"  # endpoint
                assert "json" in call_args[1]
                assert "headers" in call_args[1]
                assert "x-uipath-folderkey" in call_args[1]["headers"]
                assert (
                    call_args[1]["headers"]["x-uipath-folderkey"] == "test-folder-key"
                )

            # Test ingest_data method
            with patch.object(service, "request") as mock_request:
                mock_request.return_value = MagicMock()

                test_index = ContextGroundingIndex(
                    id="test-index-id",
                    name="test-index",
                    last_ingestion_status="Completed",
                )
                service.ingest_data(test_index)

                assert mock_request.called
                call_args = mock_request.call_args
                assert call_args[0][0] == "POST"  # method
                assert (
                    str(call_args[0][1]) == "/ecs_/v2/indexes/test-index-id/ingest"
                )  # endpoint
                assert "headers" in call_args[1]
                assert "x-uipath-folderkey" in call_args[1]["headers"]
                assert (
                    call_args[1]["headers"]["x-uipath-folderkey"] == "test-folder-key"
                )

            # Test delete_index method
            with patch.object(service, "request") as mock_request:
                mock_request.return_value = MagicMock()

                test_index = ContextGroundingIndex(
                    id="test-index-id",
                    name="test-index",
                    last_ingestion_status="Completed",
                )
                service.delete_index(test_index)

                assert mock_request.called
                call_args = mock_request.call_args
                assert call_args[0][0] == "DELETE"  # method
                assert (
                    str(call_args[0][1]) == "/ecs_/v2/indexes/test-index-id"
                )  # endpoint
                assert "headers" in call_args[1]
                assert "x-uipath-folderkey" in call_args[1]["headers"]
                assert (
                    call_args[1]["headers"]["x-uipath-folderkey"] == "test-folder-key"
                )

    def test_retrieve_deep_rag(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        citation = Citation(ordinal=1, page_number=1, source="abc", reference="abc")
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/deeprag/test-task-id?$expand=content",
            status_code=200,
            json={
                "id": "test-task-id",
                "name": "test-deep-rag-task",
                "createdDate": "2024-01-15T10:30:00Z",
                "lastDeepRagStatus": "Successful",
                "content": {
                    "text": "This is the deep RAG response text.",
                    "citations": [citation.model_dump()],
                },
                "failureReason": None,
            },
        )

        response = service.retrieve_deep_rag(id="test-task-id")

        assert isinstance(response, DeepRagResponse)
        assert response.name == "test-deep-rag-task"
        assert response.created_date == "2024-01-15T10:30:00Z"
        assert response.last_deep_rag_status == "Successful"
        assert response.content is not None
        assert response.content.text == "This is the deep RAG response text."
        assert response.content.citations == [citation]

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/deeprag/test-task-id?%24expand=content"
        )

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve_deep_rag/{version}"
        )

    @pytest.mark.anyio
    async def test_retrieve_deep_rag_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        citation = Citation(ordinal=1, page_number=1, source="abc", reference="abc")

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/deeprag/test-task-id?$expand=content",
            status_code=200,
            json={
                "id": "test-task-id",
                "name": "test-deep-rag-task",
                "createdDate": "2024-01-15T10:30:00Z",
                "lastDeepRagStatus": "Successful",
                "content": {
                    "text": "This is the deep RAG response text.",
                    "citations": [citation.model_dump()],
                },
                "failureReason": None,
            },
        )

        response = await service.retrieve_deep_rag_async(id="test-task-id")

        assert isinstance(response, DeepRagResponse)
        assert response.name == "test-deep-rag-task"
        assert response.created_date == "2024-01-15T10:30:00Z"
        assert response.last_deep_rag_status == "Successful"
        assert response.content is not None
        assert response.content.text == "This is the deep RAG response text."
        assert response.content.citations == [citation]

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/deeprag/test-task-id?%24expand=content"
        )

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve_deep_rag_async/{version}"
        )

    def test_start_deep_rag(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createDeepRag?$select=id,lastDeepRagStatus,createdDate",
            status_code=200,
            json={
                "id": "new-deep-rag-task-id",
                "lastDeepRagStatus": "Queued",
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = service.start_deep_rag(
            index_name="test-index",
            name="my-deep-rag-task",
            prompt="Summarize all documents related to financial reports",
            glob_pattern="*.pdf",
            citation_mode=CitationMode.INLINE,
        )

        assert isinstance(response, DeepRagCreationResponse)
        assert response.id == "new-deep-rag-task-id"
        assert response.last_deep_rag_status == "Queued"
        assert response.created_date == "2024-01-15T10:30:00Z"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createDeepRag"
            in str(sent_requests[3].url)
        )

        request_data = json.loads(sent_requests[3].content)
        assert request_data["name"] == "my-deep-rag-task"
        assert (
            request_data["prompt"]
            == "Summarize all documents related to financial reports"
        )
        assert request_data["globPattern"] == "*.pdf"
        assert request_data["citationMode"] == "Inline"

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_deep_rag/{version}"
        )

    @pytest.mark.anyio
    async def test_start_deep_rag_task(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createDeepRag?$select=id,lastDeepRagStatus,createdDate",
            status_code=200,
            json={
                "id": "new-deep-rag-task-id",
                "lastDeepRagStatus": "Queued",
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = await service.start_deep_rag_async(
            index_name="test-index",
            name="my-deep-rag-task",
            prompt="Summarize all documents related to financial reports",
            glob_pattern="*.pdf",
            citation_mode=CitationMode.INLINE,
        )

        assert isinstance(response, DeepRagCreationResponse)
        assert response.id == "new-deep-rag-task-id"
        assert response.last_deep_rag_status == "Queued"
        assert response.created_date == "2024-01-15T10:30:00Z"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createDeepRag"
            in str(sent_requests[3].url)
        )

        request_data = json.loads(sent_requests[3].content)
        assert request_data["name"] == "my-deep-rag-task"
        assert (
            request_data["prompt"]
            == "Summarize all documents related to financial reports"
        )
        assert request_data["globPattern"] == "*.pdf"
        assert request_data["citationMode"] == "Inline"

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_deep_rag_async/{version}"
        )

    def test_start_batch_transform(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag",
            status_code=200,
            json={
                "id": "new-batch-transform-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        output_columns = [
            BatchTransformOutputColumn(
                name="summary",
                description="A summary of the document",
            )
        ]

        response = service.start_batch_transform(
            name="my-batch-transform",
            index_name="test-index",
            prompt="Summarize all documents",
            output_columns=output_columns,
            storage_bucket_folder_path_prefix="data",
            enable_web_search_grounding=False,
        )

        assert isinstance(response, BatchTransformCreationResponse)
        assert response.id == "new-batch-transform-id"
        assert response.last_batch_rag_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag"
            in str(sent_requests[3].url)
        )

        request_data = json.loads(sent_requests[3].content)
        assert request_data["name"] == "my-batch-transform"
        assert request_data["prompt"] == "Summarize all documents"
        assert request_data["targetFileGlobPattern"] == "data/*"
        assert request_data["useWebSearchGrounding"] is False

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_batch_transform/{version}"
        )

    @pytest.mark.anyio
    async def test_start_batch_transform_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag",
            status_code=200,
            json={
                "id": "new-batch-transform-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        output_columns = [
            BatchTransformOutputColumn(
                name="summary",
                description="A summary of the document",
            )
        ]

        response = await service.start_batch_transform_async(
            name="my-batch-transform",
            index_name="test-index",
            prompt="Summarize all documents",
            output_columns=output_columns,
            storage_bucket_folder_path_prefix="data",
            enable_web_search_grounding=False,
        )

        assert isinstance(response, BatchTransformCreationResponse)
        assert response.id == "new-batch-transform-id"
        assert response.last_batch_rag_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag"
            in str(sent_requests[3].url)
        )

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_batch_transform_async/{version}"
        )

    @pytest.mark.anyio
    async def test_start_batch_transform_async_with_exclude_domains(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """exclude_domains rides on the same wire field as the from-attachment primitive."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag",
            status_code=200,
            json={
                "id": "grounded-batch-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        response = await service.start_batch_transform_async(
            name="grounded-task",
            index_id="test-index-id",
            prompt="Summarize each row",
            output_columns=[
                BatchTransformOutputColumn(name="summary", description="A summary"),
            ],
            storage_bucket_folder_path_prefix="data",
            enable_web_search_grounding=True,
            exclude_domains=["example.com", "blocked.io"],
            folder_key="explicit-folder-key",
        )

        assert response.id == "grounded-batch-id"
        request_data = json.loads(httpx_mock.get_requests()[-1].content)
        assert request_data["useWebSearchGrounding"] is True
        assert request_data["excludeDomains"] == ["example.com", "blocked.io"]

    def test_start_batch_transform_with_target_file_name(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag",
            status_code=200,
            json={
                "id": "new-batch-transform-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        output_columns = [
            BatchTransformOutputColumn(
                name="Emoji",
                description="Emoji",
            ),
            BatchTransformOutputColumn(
                name="Language",
                description="The output Language should be loaded from the row",
            ),
        ]

        response = service.start_batch_transform(
            name="my-batch-transform",
            index_name="test-index",
            prompt="Extract emojis and language",
            output_columns=output_columns,
            target_file_name="size_1KB.csv",
            enable_web_search_grounding=True,
        )

        assert isinstance(response, BatchTransformCreationResponse)
        assert response.id == "new-batch-transform-id"
        assert response.last_batch_rag_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag"
            in str(sent_requests[3].url)
        )

        request_data = json.loads(sent_requests[3].content)
        assert request_data["name"] == "my-batch-transform"
        assert request_data["prompt"] == "Extract emojis and language"
        assert request_data["targetFileGlobPattern"] == "size_1KB.csv"
        assert request_data["useWebSearchGrounding"] is True

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_batch_transform/{version}"
        )

    @pytest.mark.anyio
    async def test_start_batch_transform_async_with_target_file_name(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag",
            status_code=200,
            json={
                "id": "new-batch-transform-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        output_columns = [
            BatchTransformOutputColumn(
                name="Emoji",
                description="Emoji",
            ),
            BatchTransformOutputColumn(
                name="Language",
                description="The output Language should be loaded from the row",
            ),
        ]

        response = await service.start_batch_transform_async(
            name="my-batch-transform",
            index_name="test-index",
            prompt="Extract emojis and language",
            output_columns=output_columns,
            target_file_name="size_1KB.csv",
            enable_web_search_grounding=True,
        )

        assert isinstance(response, BatchTransformCreationResponse)
        assert response.id == "new-batch-transform-id"
        assert response.last_batch_rag_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag"
            in str(sent_requests[3].url)
        )

        request_data = json.loads(sent_requests[3].content)
        assert request_data["name"] == "my-batch-transform"
        assert request_data["prompt"] == "Extract emojis and language"
        assert request_data["targetFileGlobPattern"] == "size_1KB.csv"
        assert request_data["useWebSearchGrounding"] is True

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_batch_transform_async/{version}"
        )

    def test_start_batch_transform_with_combined_prefix_and_filename(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag",
            status_code=200,
            json={
                "id": "new-batch-transform-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        output_columns = [
            BatchTransformOutputColumn(
                name="summary",
                description="A summary of the document",
            )
        ]

        response = service.start_batch_transform(
            name="my-batch-transform",
            index_name="test-index",
            prompt="Summarize the document",
            output_columns=output_columns,
            storage_bucket_folder_path_prefix="data",
            target_file_name="size_1KB.csv",
            enable_web_search_grounding=False,
        )

        assert isinstance(response, BatchTransformCreationResponse)
        assert response.id == "new-batch-transform-id"
        assert response.last_batch_rag_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[3].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createBatchRag"
            in str(sent_requests[3].url)
        )

        request_data = json.loads(sent_requests[3].content)
        assert request_data["name"] == "my-batch-transform"
        assert request_data["prompt"] == "Summarize the document"
        # Verify that both prefix and filename are combined
        assert request_data["targetFileGlobPattern"] == "data/size_1KB.csv"
        assert request_data["useWebSearchGrounding"] is False

        assert HEADER_USER_AGENT in sent_requests[3].headers
        assert (
            sent_requests[3].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_batch_transform/{version}"
        )

    def test_retrieve_batch_transform(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = service.retrieve_batch_transform(id="test-batch-id")

        assert isinstance(response, BatchTransformResponse)
        assert response.id == "test-batch-id"
        assert response.name == "test-batch-transform"
        assert response.last_batch_rag_status == BatchTransformStatus.SUCCESSFUL
        assert response.prompt == "Summarize documents"
        assert response.created_date == "2024-01-15T10:30:00Z"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id"
        )

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve_batch_transform/{version}"
        )

    @pytest.mark.anyio
    async def test_retrieve_batch_transform_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = await service.retrieve_batch_transform_async(id="test-batch-id")

        assert isinstance(response, BatchTransformResponse)
        assert response.id == "test-batch-id"
        assert response.name == "test-batch-transform"
        assert response.last_batch_rag_status == BatchTransformStatus.SUCCESSFUL

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id"
        )

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.retrieve_batch_transform_async/{version}"
        )

    def test_download_batch_transform_result(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        tmp_path,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri",
            status_code=200,
            json={
                "uri": "https://storage.example.com/result.csv",
                "isEncrypted": False,
            },
        )

        httpx_mock.add_response(
            url="https://storage.example.com/result.csv",
            status_code=200,
            content=b"col1,col2\nval1,val2",
        )

        destination = tmp_path / "result.csv"
        service.download_batch_transform_result(
            id="test-batch-id",
            destination_path=str(destination),
        )

        assert destination.exists()
        assert destination.read_bytes() == b"col1,col2\nval1,val2"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id"
        )

        assert sent_requests[1].method == "GET"
        assert (
            sent_requests[1].url
            == f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri"
        )

        assert HEADER_USER_AGENT in sent_requests[1].headers
        assert (
            sent_requests[1].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.download_batch_transform_result/{version}"
        )

    @pytest.mark.anyio
    async def test_download_batch_transform_result_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        tmp_path,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri",
            status_code=200,
            json={
                "uri": "https://storage.example.com/result.csv",
                "isEncrypted": False,
            },
        )

        httpx_mock.add_response(
            url="https://storage.example.com/result.csv",
            status_code=200,
            content=b"col1,col2\nval1,val2",
        )

        destination = tmp_path / "result.csv"
        await service.download_batch_transform_result_async(
            id="test-batch-id",
            destination_path=str(destination),
        )

        assert destination.exists()
        assert destination.read_bytes() == b"col1,col2\nval1,val2"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "GET"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id"
        )

        assert sent_requests[1].method == "GET"
        assert (
            sent_requests[1].url
            == f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri"
        )

        assert HEADER_USER_AGENT in sent_requests[1].headers
        assert (
            sent_requests[1].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.download_batch_transform_result_async/{version}"
        )

    def test_download_batch_transform_result_creates_nested_directories(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        tmp_path,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri",
            status_code=200,
            json={
                "uri": "https://storage.example.com/result.csv",
                "isEncrypted": False,
            },
        )

        httpx_mock.add_response(
            url="https://storage.example.com/result.csv",
            status_code=200,
            content=b"col1,col2\nval1,val2",
        )

        destination = tmp_path / "output" / "nested" / "result.csv"
        service.download_batch_transform_result(
            id="test-batch-id",
            destination_path=str(destination),
        )

        assert destination.exists()
        assert destination.read_bytes() == b"col1,col2\nval1,val2"
        assert destination.parent.exists()

    def test_download_batch_transform_result_encrypted(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        tmp_path,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri",
            status_code=200,
            json={
                "uri": f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/DownloadBlob",
                "isEncrypted": True,
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/DownloadBlob",
            status_code=200,
            content=b"encrypted,data\nval1,val2",
        )

        destination = tmp_path / "result_encrypted.csv"
        service.download_batch_transform_result(
            id="test-batch-id",
            destination_path=str(destination),
        )

        assert destination.exists()
        assert destination.read_bytes() == b"encrypted,data\nval1,val2"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        # Verify the DownloadBlob endpoint was called with Authorization header
        download_request = sent_requests[2]
        assert download_request.method == "GET"
        assert "/DownloadBlob" in str(download_request.url)
        assert "Authorization" in download_request.headers
        assert download_request.headers["Authorization"].startswith("Bearer ")

    def test_create_ephemeral_index(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        import uuid

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/createephemeral",
            status_code=200,
            json={
                "id": "ephemeral-index-id",
                "name": "ephemeral-index",
                "lastIngestionStatus": "Queued",
            },
        )

        attachment_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
        index = service.create_ephemeral_index(
            usage="DeepRAG",
            attachments=attachment_ids,
        )

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "ephemeral-index-id"
        assert index.name == "ephemeral-index"
        assert index.last_ingestion_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "POST"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/indexes/createephemeral"
        )

        request_data = json.loads(sent_requests[0].content)
        assert request_data["usage"] == "DeepRAG"
        assert "dataSource" in request_data
        assert request_data["dataSource"]["attachments"] == [
            str(att) for att in attachment_ids
        ]

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.create_ephemeral_index/{version}"
        )

    @pytest.mark.anyio
    async def test_create_ephemeral_index_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        import uuid

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/createephemeral",
            status_code=200,
            json={
                "id": "ephemeral-index-id",
                "name": "ephemeral-index",
                "lastIngestionStatus": "Queued",
            },
        )

        attachment_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
        index = await service.create_ephemeral_index_async(
            usage="DeepRAG",
            attachments=attachment_ids,
        )

        assert isinstance(index, ContextGroundingIndex)
        assert index.id == "ephemeral-index-id"
        assert index.name == "ephemeral-index"
        assert index.last_ingestion_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "POST"
        assert (
            sent_requests[0].url
            == f"{base_url}{org}{tenant}/ecs_/v2/indexes/createephemeral"
        )

        request_data = json.loads(sent_requests[0].content)
        assert request_data["usage"] == "DeepRAG"
        assert "dataSource" in request_data
        assert request_data["dataSource"]["attachments"] == [
            str(att) for att in attachment_ids
        ]

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.create_ephemeral_index_async/{version}"
        )

    def test_create_ephemeral_index_with_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        import uuid

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/createephemeral",
            status_code=200,
            json={
                "id": "ephemeral-index-id",
                "name": "ephemeral-index",
                "lastIngestionStatus": "Queued",
            },
        )

        attachment_ids = [str(uuid.uuid4())]
        service.create_ephemeral_index(
            usage="DeepRAG",
            attachments=attachment_ids,
            folder_key="test-folder-key",
        )

        sent_requests = httpx_mock.get_requests()
        assert sent_requests is not None
        assert "x-uipath-folderkey" in sent_requests[0].headers
        assert sent_requests[0].headers["x-uipath-folderkey"] == "test-folder-key"

    @pytest.mark.anyio
    async def test_create_ephemeral_index_async_with_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        import uuid

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/createephemeral",
            status_code=200,
            json={
                "id": "ephemeral-index-id",
                "name": "ephemeral-index",
                "lastIngestionStatus": "Queued",
            },
        )

        attachment_ids = [str(uuid.uuid4())]
        await service.create_ephemeral_index_async(
            usage="DeepRAG",
            attachments=attachment_ids,
            folder_key="test-folder-key",
        )

        sent_requests = httpx_mock.get_requests()
        assert sent_requests is not None
        assert "x-uipath-folderkey" in sent_requests[0].headers
        assert sent_requests[0].headers["x-uipath-folderkey"] == "test-folder-key"

    @pytest.mark.anyio
    async def test_download_batch_transform_result_async_creates_nested_directories(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        tmp_path,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri",
            status_code=200,
            json={
                "uri": "https://storage.example.com/result.csv",
                "isEncrypted": False,
            },
        )

        httpx_mock.add_response(
            url="https://storage.example.com/result.csv",
            status_code=200,
            content=b"col1,col2\nval1,val2",
        )

        destination = tmp_path / "output" / "nested" / "result.csv"
        await service.download_batch_transform_result_async(
            id="test-batch-id",
            destination_path=str(destination),
        )

        assert destination.exists()
        assert destination.read_bytes() == b"col1,col2\nval1,val2"
        assert destination.parent.exists()

    @pytest.mark.anyio
    async def test_start_deep_rag_from_attachments_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/deeprag/create?$select=id,lastDeepRagStatus,createdDate",
            status_code=200,
            json={
                "id": "new-deep-rag-task-id",
                "lastDeepRagStatus": "Queued",
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = await service.start_deep_rag_from_attachments_async(
            name="my-attachments-deep-rag-task",
            prompt="Summarize all documents related to financial reports",
            attachments=["attachment-1", "attachment-2"],
            citation_mode=CitationMode.INLINE,
        )

        assert isinstance(response, DeepRagCreationResponse)
        assert response.id == "new-deep-rag-task-id"
        assert response.last_deep_rag_status == "Queued"
        assert response.created_date == "2024-01-15T10:30:00Z"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "POST"
        assert f"{base_url}{org}{tenant}/ecs_/v2/deeprag/create" in str(
            sent_requests[0].url
        )

        request_data = json.loads(sent_requests[0].content)
        assert request_data["name"] == "my-attachments-deep-rag-task"
        assert (
            request_data["prompt"]
            == "Summarize all documents related to financial reports"
        )
        assert request_data["citationMode"] == "Inline"
        assert request_data["attachments"] == ["attachment-1", "attachment-2"]
        assert "globPattern" not in request_data

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_deep_rag_from_attachments_async/{version}"
        )

    def test_start_deep_rag_from_attachments(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/deeprag/create?$select=id,lastDeepRagStatus,createdDate",
            status_code=200,
            json={
                "id": "sync-deep-rag-task-id",
                "lastDeepRagStatus": "Queued",
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = service.start_deep_rag_from_attachments(
            name="sync-attachments-task",
            prompt="Summarize the attachments",
            attachments=["attachment-1"],
        )

        assert isinstance(response, DeepRagCreationResponse)
        assert response.id == "sync-deep-rag-task-id"

        sent_requests = httpx_mock.get_requests()
        assert sent_requests[0].method == "POST"
        request_data = json.loads(sent_requests[0].content)
        assert request_data["attachments"] == ["attachment-1"]
        # citation_mode defaults to INLINE for the attachments primitive.
        assert request_data["citationMode"] == "Inline"

    def test_start_deep_rag_from_attachments_with_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """When folder_key is provided the folder header is added; no folder lookup."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/deeprag/create?$select=id,lastDeepRagStatus,createdDate",
            status_code=200,
            json={
                "id": "folder-scoped-id",
                "lastDeepRagStatus": "Queued",
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = service.start_deep_rag_from_attachments(
            name="folder-scoped-task",
            prompt="Summarize the attachments",
            attachments=["attachment-1"],
            folder_key="explicit-folder-key",
        )

        assert response.id == "folder-scoped-id"
        sent_requests = httpx_mock.get_requests()
        # The folder header is present on the outgoing request.
        assert any(
            "explicit-folder-key" in (v or "")
            for v in sent_requests[0].headers.values()
        )

    @pytest.mark.anyio
    async def test_start_batch_transform_from_attachment_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchrag/create",
            status_code=200,
            json={
                "id": "new-batch-transform-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        output_columns = [
            BatchTransformOutputColumn(
                name="summary",
                description="A summary of the row",
            )
        ]

        response = await service.start_batch_transform_from_attachment_async(
            name="my-attachments-batch-transform",
            prompt="Summarize each row",
            output_columns=output_columns,
            attachment="attachment-1",
        )

        assert isinstance(response, BatchTransformCreationResponse)
        assert response.id == "new-batch-transform-id"
        assert response.last_batch_rag_status == "Queued"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "POST"
        assert f"{base_url}{org}{tenant}/ecs_/v2/batchrag/create" in str(
            sent_requests[0].url
        )

        request_data = json.loads(sent_requests[0].content)
        assert request_data["name"] == "my-attachments-batch-transform"
        assert request_data["prompt"] == "Summarize each row"
        assert request_data["useWebSearchGrounding"] is False
        assert request_data["attachments"] == ["attachment-1"]
        assert "targetFileGlobPattern" not in request_data
        assert "excludeDomains" not in request_data

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_batch_transform_from_attachment_async/{version}"
        )

    def test_start_batch_transform_from_attachment(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchrag/create",
            status_code=200,
            json={
                "id": "sync-batch-transform-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        output_columns = [
            BatchTransformOutputColumn(name="summary", description="A summary"),
        ]

        response = service.start_batch_transform_from_attachment(
            name="sync-attachments-task",
            prompt="Summarize each row",
            output_columns=output_columns,
            attachment="attachment-1",
        )

        assert isinstance(response, BatchTransformCreationResponse)
        assert response.id == "sync-batch-transform-id"

        sent_requests = httpx_mock.get_requests()
        assert sent_requests[0].method == "POST"
        request_data = json.loads(sent_requests[0].content)
        assert request_data["attachments"] == ["attachment-1"]

    def test_start_batch_transform_from_attachment_with_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """When folder_key is provided the folder header is added; no folder lookup."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchrag/create",
            status_code=200,
            json={
                "id": "folder-scoped-batch-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        response = service.start_batch_transform_from_attachment(
            name="folder-scoped-task",
            prompt="Summarize each row",
            output_columns=[
                BatchTransformOutputColumn(name="summary", description="A summary"),
            ],
            attachment="attachment-1",
            folder_key="explicit-folder-key",
        )

        assert response.id == "folder-scoped-batch-id"
        sent_requests = httpx_mock.get_requests()
        assert any(
            "explicit-folder-key" in (v or "")
            for v in sent_requests[0].headers.values()
        )

    def test_start_batch_transform_from_attachment_with_web_search_grounding(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """exclude_domains is forwarded only when enable_web_search_grounding is on."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchrag/create",
            status_code=200,
            json={
                "id": "grounded-batch-id",
                "lastBatchRagStatus": "Queued",
                "errorMessage": None,
            },
        )

        response = service.start_batch_transform_from_attachment(
            name="grounded-task",
            prompt="Summarize each row",
            output_columns=[
                BatchTransformOutputColumn(name="summary", description="A summary"),
            ],
            attachment="attachment-1",
            enable_web_search_grounding=True,
            exclude_domains=["example.com", "blocked.io"],
        )

        assert response.id == "grounded-batch-id"
        request_data = json.loads(httpx_mock.get_requests()[0].content)
        assert request_data["useWebSearchGrounding"] is True
        assert request_data["excludeDomains"] == ["example.com", "blocked.io"]

    @pytest.mark.anyio
    async def test_start_deep_rag_ephemeral_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes/ephemeral-index-id/createDeepRag?$select=id,lastDeepRagStatus,createdDate",
            status_code=200,
            json={
                "id": "new-deep-rag-task-id",
                "lastDeepRagStatus": "Queued",
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        response = await service.start_deep_rag_ephemeral_async(
            name="my-ephemeral-deep-rag-task",
            prompt="Summarize all documents related to financial reports",
            glob_pattern="*.pdf",
            citation_mode=CitationMode.INLINE,
            index_id="ephemeral-index-id",
        )

        assert isinstance(response, DeepRagCreationResponse)
        assert response.id == "new-deep-rag-task-id"
        assert response.last_deep_rag_status == "Queued"
        assert response.created_date == "2024-01-15T10:30:00Z"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        assert sent_requests[0].method == "POST"
        assert (
            f"{base_url}{org}{tenant}/ecs_/v2/indexes/ephemeral-index-id/createDeepRag"
            in str(sent_requests[0].url)
        )

        request_data = json.loads(sent_requests[0].content)
        assert request_data["name"] == "my-ephemeral-deep-rag-task"
        assert (
            request_data["prompt"]
            == "Summarize all documents related to financial reports"
        )
        assert request_data["globPattern"] == "*.pdf"
        assert request_data["citationMode"] == "Inline"

        assert HEADER_USER_AGENT in sent_requests[0].headers
        assert (
            sent_requests[0].headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.start_deep_rag_ephemeral_async/{version}"
        )

    @pytest.mark.anyio
    async def test_download_batch_transform_result_async_encrypted(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        tmp_path,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id",
            status_code=200,
            json={
                "id": "test-batch-id",
                "name": "test-batch-transform",
                "lastBatchRagStatus": "Successful",
                "prompt": "Summarize documents",
                "targetFileGlobPattern": "**",
                "useWebSearchGrounding": False,
                "outputColumns": [
                    {"name": "summary", "description": "Document summary"}
                ],
                "createdDate": "2024-01-15T10:30:00Z",
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/GetReadUri",
            status_code=200,
            json={
                "uri": f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/DownloadBlob",
                "isEncrypted": True,
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/batchRag/test-batch-id/DownloadBlob",
            status_code=200,
            content=b"encrypted,data\nval1,val2",
        )

        destination = tmp_path / "result_encrypted.csv"
        await service.download_batch_transform_result_async(
            id="test-batch-id",
            destination_path=str(destination),
        )

        assert destination.exists()
        assert destination.read_bytes() == b"encrypted,data\nval1,val2"

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        # Verify the DownloadBlob endpoint was called with Authorization header
        download_request = sent_requests[2]
        assert download_request.method == "GET"
        assert "/DownloadBlob" in str(download_request.url)
        assert "Authorization" in download_request.headers
        assert download_request.headers["Authorization"].startswith("Bearer ")

    def test_unified_search(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id",
            status_code=200,
            json={
                "semanticResults": {
                    "metadata": {
                        "operation_id": "test-op",
                        "strategy": "test-strategy",
                    },
                    "values": [
                        {
                            "id": "result-1",
                            "source": "test-source",
                            "page_number": 1,
                            "content": "Test content",
                            "score": 0.95,
                        }
                    ],
                },
                "explanation": "test explanation",
            },
        )

        response = service.unified_search(
            name="test-index",
            query="test query",
            search_mode=SearchMode.SEMANTIC,
            number_of_results=5,
        )

        assert isinstance(response, UnifiedQueryResult)
        assert response.explanation == "test explanation"
        assert response.semantic_results is not None
        assert response.semantic_results.metadata is not None
        assert response.semantic_results.metadata.operation_id == "test-op"
        assert response.semantic_results.metadata.strategy == "test-strategy"
        assert len(response.semantic_results.values) == 1
        assert response.semantic_results.values[0].id == "result-1"
        assert response.semantic_results.values[0].source == "test-source"
        assert response.semantic_results.values[0].page_number == 1
        assert response.semantic_results.values[0].content == "Test content"
        assert response.semantic_results.values[0].score == 0.95

        sent_requests = httpx_mock.get_requests()
        if sent_requests is None:
            raise Exception("No request was sent")

        search_request = sent_requests[3]
        assert search_request.method == "POST"
        assert (
            str(search_request.url)
            == f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id"
        )
        request_body = json.loads(search_request.content)
        assert request_body["searchMode"] == "Semantic"
        assert request_body["query"] == "test query"
        assert request_body["semanticSearchOptions"]["numberOfResults"] == 5

        assert HEADER_USER_AGENT in search_request.headers
        assert (
            search_request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.ContextGroundingService.unified_search/{version}"
        )

    @pytest.mark.anyio
    async def test_unified_search_async(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id",
            status_code=200,
            json={
                "semanticResults": {
                    "metadata": {
                        "operation_id": "test-op",
                        "strategy": "test-strategy",
                    },
                    "values": [
                        {
                            "id": "result-1",
                            "source": "test-source",
                            "page_number": 1,
                            "content": "Test content",
                            "score": 0.95,
                        }
                    ],
                },
                "explanation": "test explanation",
            },
        )

        response = await service.unified_search_async(
            name="test-index",
            query="test query",
            search_mode=SearchMode.SEMANTIC,
        )

        assert isinstance(response, UnifiedQueryResult)
        assert response.explanation == "test explanation"
        assert response.semantic_results is not None
        assert response.semantic_results.metadata is not None
        assert len(response.semantic_results.values) == 1

    def _mock_index_lookup(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        ingestion_status: str,
    ) -> None:
        """Mock the folder + index lookup that precedes a unified search."""
        for _ in range(2):
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
                status_code=200,
                json={
                    "PageItems": [
                        {
                            "Key": "test-folder-key",
                            "FullyQualifiedName": "test-folder-path",
                        }
                    ]
                },
            )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": ingestion_status,
                    }
                ]
            },
        )

    @pytest.mark.anyio
    @pytest.mark.httpx_mock(assert_all_responses_were_requested=False)
    @pytest.mark.parametrize("ingestion_status", ["Queued", "InProgress"])
    async def test_unified_search_async_blocks_during_ingestion_by_default(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        ingestion_status: str,
    ) -> None:
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, ingestion_status)

        with pytest.raises(IngestionInProgressException):
            await service.unified_search_async(name="test-index", query="test query")

    @pytest.mark.httpx_mock(assert_all_responses_were_requested=False)
    @pytest.mark.parametrize("ingestion_status", ["Queued", "InProgress"])
    def test_unified_search_blocks_during_ingestion_by_default(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        ingestion_status: str,
    ) -> None:
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, ingestion_status)

        with pytest.raises(IngestionInProgressException):
            service.unified_search(name="test-index", query="test query")

    @pytest.mark.parametrize("ingestion_status", ["Queued", "InProgress"])
    def test_unified_search_opt_in_searches_during_ingestion(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        ingestion_status: str,
    ) -> None:
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, ingestion_status)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id",
            status_code=200,
            json={
                "semanticResults": {
                    "metadata": {
                        "operation_id": "test-op",
                        "strategy": "test-strategy",
                    },
                    "values": [
                        {
                            "id": "result-1",
                            "source": "test-source",
                            "page_number": 1,
                            "content": "Partially ingested content",
                            "score": 0.95,
                        }
                    ],
                },
                "explanation": "test explanation",
            },
        )

        response = service.unified_search(
            name="test-index",
            query="test query",
            search_during_ingestion=True,
        )

        assert isinstance(response, UnifiedQueryResult)
        assert response.semantic_results is not None
        assert len(response.semantic_results.values) == 1
        assert (
            response.semantic_results.values[0].content == "Partially ingested content"
        )

    @pytest.mark.anyio
    @pytest.mark.parametrize("ingestion_status", ["Queued", "InProgress"])
    async def test_unified_search_async_opt_in_searches_during_ingestion(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        ingestion_status: str,
    ) -> None:
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, ingestion_status)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id",
            status_code=200,
            json={
                "semanticResults": {
                    "metadata": {
                        "operation_id": "test-op",
                        "strategy": "test-strategy",
                    },
                    "values": [
                        {
                            "id": "result-1",
                            "source": "test-source",
                            "page_number": 1,
                            "content": "Partially ingested content",
                            "score": 0.95,
                        }
                    ],
                },
                "explanation": "test explanation",
            },
        )

        response = await service.unified_search_async(
            name="test-index",
            query="test query",
            search_during_ingestion=True,
        )

        assert isinstance(response, UnifiedQueryResult)
        assert response.semantic_results is not None
        assert len(response.semantic_results.values) == 1
        assert (
            response.semantic_results.values[0].content == "Partially ingested content"
        )

    _UNIFIED_SEARCH_RESULT = {
        "semanticResults": {
            "metadata": {"operation_id": "test-op", "strategy": "test-strategy"},
            "values": [
                {
                    "id": "result-1",
                    "source": "test-source",
                    "page_number": 1,
                    "content": "Found after the reset",
                    "score": 0.95,
                }
            ],
        },
    }

    def test_unified_search_resends_a_search_whose_connection_broke(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A reset while the 200 body is read raises ReadError: a search only reads, so it is sent again."""
        monkeypatch.setattr(
            "uipath.platform.common.retry.exponential_backoff_with_jitter",
            lambda _attempt, _initial: 0.0,
        )
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, "Completed")
        search_url = f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id"
        httpx_mock.add_exception(httpx.ReadError(""), url=search_url)
        httpx_mock.add_response(
            url=search_url, status_code=200, json=self._UNIFIED_SEARCH_RESULT
        )

        response = service.unified_search(name="test-index", query="test query")

        assert response.semantic_results is not None
        assert response.semantic_results.values[0].content == "Found after the reset"
        assert len(httpx_mock.get_requests(url=search_url)) == 2

    @pytest.mark.anyio
    async def test_unified_search_async_resends_a_search_whose_connection_broke(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The agent context tool's path: unified_search_async retries a ReadError."""
        monkeypatch.setattr(
            "uipath.platform.common.retry.exponential_backoff_with_jitter",
            lambda _attempt, _initial: 0.0,
        )
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, "Completed")
        search_url = f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id"
        httpx_mock.add_exception(httpx.ReadError(""), url=search_url)
        httpx_mock.add_response(
            url=search_url, status_code=200, json=self._UNIFIED_SEARCH_RESULT
        )

        response = await service.unified_search_async(
            name="test-index", query="test query"
        )

        assert response.semantic_results is not None
        assert response.semantic_results.values[0].content == "Found after the reset"
        assert len(httpx_mock.get_requests(url=search_url)) == 2

    @pytest.mark.anyio
    async def test_unified_search_async_stops_after_five_broken_searches(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The retry keeps BaseService's budget of five attempts, then raises the ReadError."""
        monkeypatch.setattr(
            "uipath.platform.common.retry.exponential_backoff_with_jitter",
            lambda _attempt, _initial: 0.0,
        )
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, "Completed")
        search_url = f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id"
        httpx_mock.add_exception(httpx.ReadError(""), url=search_url, is_reusable=True)

        with pytest.raises(httpx.ReadError):
            await service.unified_search_async(name="test-index", query="test query")

        assert len(httpx_mock.get_requests(url=search_url)) == 5

    def test_search_resends_a_search_whose_connection_broke(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The deprecated v1 search, used by the vector store retrievers, retries it too."""
        monkeypatch.setattr(
            "uipath.platform.common.retry.exponential_backoff_with_jitter",
            lambda _attempt, _initial: 0.0,
        )
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, "Completed")
        search_url = f"{base_url}{org}{tenant}/ecs_/v1/search"
        httpx_mock.add_exception(httpx.ReadError(""), url=search_url)
        httpx_mock.add_response(url=search_url, status_code=200, json=[])

        assert service.search(name="test-index", query="test query") == []
        assert len(httpx_mock.get_requests(url=search_url)) == 2

    def test_start_deep_rag_does_not_resend_after_a_read_error(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Calls that create something keep BaseService's policy: the service may have the request."""
        self._mock_index_lookup(httpx_mock, base_url, org, tenant, "Completed")
        create_url = f"{base_url}{org}{tenant}/ecs_/v2/indexes/test-index-id/createDeepRag?$select=id,lastDeepRagStatus,createdDate"
        httpx_mock.add_exception(httpx.ReadError(""), url=create_url)

        with pytest.raises(httpx.ReadError):
            service.start_deep_rag(
                index_name="test-index", name="my-deep-rag-task", prompt="Summarize"
            )

        assert len(httpx_mock.get_requests(url=create_url)) == 1

    def test_unified_search_with_scope(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'test-index'&$expand=dataSource",
            status_code=200,
            json={
                "value": [
                    {
                        "id": "test-index-id",
                        "name": "test-index",
                        "lastIngestionStatus": "Completed",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=test-folder-path&skip=0&take=20",
            status_code=200,
            json={
                "PageItems": [
                    {
                        "Key": "test-folder-key",
                        "FullyQualifiedName": "test-folder-path",
                    }
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v1.2/search/test-index-id",
            status_code=200,
            json={
                "semanticResults": {"values": []},
                "explanation": None,
            },
        )

        scope = UnifiedSearchScope(folder="docs", extension=".pdf")

        response = service.unified_search(
            name="test-index",
            query="test query",
            scope=scope,
        )

        assert isinstance(response, UnifiedQueryResult)

        sent_requests = httpx_mock.get_requests()
        search_request = sent_requests[3]
        request_body = json.loads(search_request.content)
        assert "filter" not in request_body
        assert request_body["scope"]["folder"] == "docs"
        assert request_body["scope"]["extension"] == ".pdf"


class TestJobKeyHeader:
    """X-UiPath-JobKey is attached to outbound ECS calls when UIPATH_JOB_KEY is set."""

    _INDEX = ContextGroundingIndex(
        id="test-index-id",
        name="test-index",
        last_ingestion_status="Completed",
    )

    def test_ingest_data_carries_job_key_header(
        self,
        service: ContextGroundingService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(ENV_JOB_KEY, "job-key-ingest")

        with patch.object(service, "request") as mock_request:
            mock_request.return_value = MagicMock()
            service.ingest_data(self._INDEX, folder_key="test-folder-key")

        headers = mock_request.call_args[1]["headers"]
        assert headers[HEADER_JOB_KEY] == "job-key-ingest"

    @pytest.mark.anyio
    async def test_ingest_data_async_carries_job_key_header(
        self,
        service: ContextGroundingService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(ENV_JOB_KEY, "job-key-ingest-async")

        with patch.object(service, "request_async") as mock_request:
            mock_request.return_value = MagicMock()
            await service.ingest_data_async(self._INDEX, folder_key="test-folder-key")

        headers = mock_request.call_args[1]["headers"]
        assert headers[HEADER_JOB_KEY] == "job-key-ingest-async"

    def test_unified_search_carries_job_key_header(
        self,
        service: ContextGroundingService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(ENV_JOB_KEY, "job-key-search")

        with patch(
            "uipath.platform.context_grounding._context_grounding_service._request_search"
        ) as mock_request:
            mock_response = MagicMock()
            mock_response.json.return_value = {
                "semanticResults": {"values": []},
                "explanation": None,
            }
            mock_request.return_value = mock_response
            with patch.object(service, "retrieve", return_value=self._INDEX):
                service.unified_search(
                    name="test-index",
                    query="test query",
                    folder_key="test-folder-key",
                )

        headers = mock_request.call_args[1]["headers"]
        assert headers[HEADER_JOB_KEY] == "job-key-search"

    def test_start_deep_rag_carries_job_key_header(
        self,
        service: ContextGroundingService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(ENV_JOB_KEY, "job-key-deeprag")

        with patch.object(service, "request") as mock_request:
            mock_response = MagicMock()
            mock_response.json.return_value = {
                "id": "new-deep-rag-task-id",
                "lastDeepRagStatus": "Queued",
                "createdDate": "2024-01-15T10:30:00Z",
            }
            mock_request.return_value = mock_response
            service.start_deep_rag(
                index_id="test-index-id",
                name="my-deep-rag-task",
                prompt="Summarize",
                glob_pattern="*.pdf",
                citation_mode=CitationMode.INLINE,
                folder_key="test-folder-key",
            )

        headers = mock_request.call_args[1]["headers"]
        assert headers[HEADER_JOB_KEY] == "job-key-deeprag"

    def test_start_batch_transform_carries_job_key_header(
        self,
        service: ContextGroundingService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(ENV_JOB_KEY, "job-key-batch")

        with patch.object(service, "request") as mock_request:
            mock_response = MagicMock()
            mock_response.json.return_value = {
                "id": "new-batch-id",
                "lastBatchRagStatus": "Queued",
            }
            mock_request.return_value = mock_response
            service.start_batch_transform(
                index_id="test-index-id",
                name="my-batch-task",
                prompt="Extract",
                output_columns=[
                    BatchTransformOutputColumn(name="col1", description="d")
                ],
                enable_web_search_grounding=False,
                folder_key="test-folder-key",
            )

        headers = mock_request.call_args[1]["headers"]
        assert headers[HEADER_JOB_KEY] == "job-key-batch"

    def test_ingest_data_omits_job_key_header_when_env_unset(
        self,
        service: ContextGroundingService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv(ENV_JOB_KEY, raising=False)

        with patch.object(service, "request") as mock_request:
            mock_request.return_value = MagicMock()
            service.ingest_data(self._INDEX, folder_key="test-folder-key")

        headers = mock_request.call_args[1]["headers"]
        assert HEADER_JOB_KEY not in headers


class TestResourceOverride:
    def test_bound_folder_replaces_callers_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: ContextGroundingService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/ecs_/v2/indexes?$filter=Name eq 'eu-index'&$expand=dataSource",
            status_code=200,
            json={"value": [{"id": "eu-index-id", "name": "eu-index"}]},
        )
        overwrite = GenericResourceOverwrite(
            resource_type="index", name="eu-index", folder_path="Finance/EU"
        )
        token = _resource_overwrites.set({"index.test-index": overwrite})
        try:
            with patch.object(
                service._folders_service, "retrieve_key", return_value="eu-folder-key"
            ) as retrieve_key:
                index = service.retrieve(
                    name="test-index", folder_key="callers-folder-key"
                )
        finally:
            _resource_overwrites.reset(token)

        assert index.id == "eu-index-id"
        retrieve_key.assert_called_once_with(folder_path="Finance/EU")
        sent_request = httpx_mock.get_request()
        assert sent_request is not None
        assert sent_request.headers["x-uipath-folderkey"] == "eu-folder-key"
