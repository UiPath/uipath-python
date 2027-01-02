import io
import json
import os
import traceback
from pathlib import Path
from typing import Any, Optional

import httpx
import pytest
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from pytest_httpx import HTTPXMock, IteratorStream
from tenacity import wait_none

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common._base_service import BaseService
from uipath.platform.common.retry import (
    extract_retry_after_from_chain,
    is_retryable_platform_exception,
)
from uipath.platform.errors import (
    BucketFileChangedError,
    BucketFileReadError,
    EnrichedException,
)
from uipath.platform.orchestrator._buckets_service import BucketsService


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: pytest.MonkeyPatch,
) -> BucketsService:
    monkeypatch.setenv("UIPATH_FOLDER_PATH", "test-folder-path")
    return BucketsService(config=config, execution_context=execution_context)


@pytest.fixture
def temp_file(tmp_path):
    """Create a temporary file for testing."""
    file_path = tmp_path / "test.txt"
    file_path.write_text("test content")
    return str(file_path)


class TestBucketsService:
    @pytest.mark.parametrize("anyio_backend", ["asyncio", "trio"])
    @pytest.mark.anyio
    async def test_aclose_closes_all_owned_http_clients(
        self, service: BucketsService
    ) -> None:
        await service.aclose()

        assert service._client.is_closed
        assert service._client_async.is_closed
        assert service.custom_client.is_closed
        assert service.custom_client_async.is_closed

    class TestRetrieve:
        def test_retrieve_by_key(
            self,
            httpx_mock: HTTPXMock,
            service: BucketsService,
            base_url: str,
            org: str,
            tenant: str,
        ):
            bucket_key = "bucket-key"
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='{bucket_key}')",
                status_code=200,
                json={
                    "value": [
                        {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                    ]
                },
            )

            bucket = service.retrieve(key=bucket_key)
            assert bucket.id == 123
            assert bucket.name == "test-bucket"
            assert bucket.identifier == "bucket-key"

        def test_retrieve_by_name(
            self,
            httpx_mock: HTTPXMock,
            service: BucketsService,
            base_url: str,
            org: str,
            tenant: str,
        ):
            bucket_name = "test-bucket"
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq '{bucket_name}'&$top=1",
                status_code=200,
                json={
                    "value": [
                        {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                    ]
                },
            )

            bucket = service.retrieve(name=bucket_name)
            assert bucket.id == 123
            assert bucket.name == "test-bucket"
            assert bucket.identifier == "bucket-key"

        @pytest.mark.asyncio
        async def test_retrieve_by_key_async(
            self,
            httpx_mock: HTTPXMock,
            service: BucketsService,
            base_url: str,
            org: str,
            tenant: str,
        ):
            bucket_key = "bucket-key"
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='{bucket_key}')",
                status_code=200,
                json={
                    "value": [
                        {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                    ]
                },
            )

            bucket = await service.retrieve_async(key=bucket_key)
            assert bucket.id == 123
            assert bucket.name == "test-bucket"
            assert bucket.identifier == "bucket-key"

        @pytest.mark.asyncio
        async def test_retrieve_by_name_async(
            self,
            httpx_mock: HTTPXMock,
            service: BucketsService,
            base_url: str,
            org: str,
            tenant: str,
        ):
            bucket_name = "test-bucket"
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq '{bucket_name}'&$top=1",
                status_code=200,
                json={
                    "value": [
                        {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                    ]
                },
            )

            bucket = await service.retrieve_async(name=bucket_name)
            assert bucket.id == 123
            assert bucket.name == "test-bucket"
            assert bucket.identifier == "bucket-key"

    class TestDownload:
        def test_download(
            self,
            httpx_mock: HTTPXMock,
            service: BucketsService,
            base_url: str,
            org: str,
            tenant: str,
            tmp_path: Path,
        ):
            bucket_key = "bucket-key"
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='{bucket_key}')",
                status_code=200,
                json={
                    "value": [
                        {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                    ]
                },
            )

            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetReadUri?path=test-file.txt",
                status_code=200,
                json={
                    "Uri": "https://test-storage.com/test-file.txt",
                    "Headers": {"Keys": [], "Values": []},
                    "RequiresAuth": False,
                },
            )

            httpx_mock.add_response(
                url="https://test-storage.com/test-file.txt",
                status_code=200,
                content=b"test content",
            )

            destination_path = str(tmp_path / "downloaded.txt")
            service.download(
                key=bucket_key,
                blob_file_path="test-file.txt",
                destination_path=destination_path,
            )

            assert os.path.exists(destination_path)
            with open(destination_path, "rb") as f:
                assert f.read() == b"test content"

    class TestUpload:
        def test_upload_from_path(
            self,
            httpx_mock: HTTPXMock,
            service: BucketsService,
            base_url: str,
            org: str,
            tenant: str,
            temp_file: str,
        ):
            bucket_key = "bucket-key"
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='{bucket_key}')",
                status_code=200,
                json={
                    "value": [
                        {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                    ]
                },
            )

            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetWriteUri?path=test-file.txt&contentType=text/plain",
                status_code=200,
                json={
                    "Uri": "https://test-storage.com/test-file.txt",
                    "Headers": {"Keys": [], "Values": []},
                    "RequiresAuth": False,
                },
            )

            httpx_mock.add_response(
                url="https://test-storage.com/test-file.txt",
                status_code=200,
                content=b"test content",
            )

            service.upload(
                key=bucket_key,
                blob_file_path="test-file.txt",
                content_type="text/plain",
                source_path=temp_file,
            )

            sent_requests = httpx_mock.get_requests()
            assert len(sent_requests) == 3

            assert sent_requests[2].method == "PUT"
            assert sent_requests[2].url == "https://test-storage.com/test-file.txt"

            assert b"test content" in sent_requests[2].content

        def test_upload_from_memory(
            self,
            httpx_mock: HTTPXMock,
            service: BucketsService,
            base_url: str,
            org: str,
            tenant: str,
        ):
            bucket_key = "bucket-key"
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='{bucket_key}')",
                status_code=200,
                json={
                    "value": [
                        {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                    ]
                },
            )

            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetWriteUri?path=test-file.txt&contentType=text/plain",
                status_code=200,
                json={
                    "Uri": "https://test-storage.com/test-file.txt",
                    "Headers": {"Keys": [], "Values": []},
                    "RequiresAuth": False,
                },
            )

            httpx_mock.add_response(
                url="https://test-storage.com/test-file.txt",
                status_code=200,
                content=b"test content",
            )

            service.upload(
                key=bucket_key,
                blob_file_path="test-file.txt",
                content_type="text/plain",
                content="test content",
            )

            sent_requests = httpx_mock.get_requests()
            assert len(sent_requests) == 3

            assert sent_requests[2].method == "PUT"
            assert sent_requests[2].url == "https://test-storage.com/test-file.txt"
            assert sent_requests[2].content == b"test content"


class TestList:
    """Tests for list() method with auto-pagination."""

    def test_list_all_buckets(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test listing buckets returns single page."""
        # Mock single page (100 items)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=100",
            status_code=200,
            json={
                "value": [
                    {"Id": i, "Name": f"bucket-{i}", "Identifier": f"id-{i}"}
                    for i in range(100)
                ]
            },
        )

        # Single page - no auto-pagination
        buckets = list(service.list())
        assert len(buckets) == 100
        assert buckets[0].id == 0
        assert buckets[99].id == 99

    def test_list_with_name_filter(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test filtering by bucket name."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=100&$filter=contains%28tolower%28Name%29%2C+tolower%28%27test%27%29%29",
            status_code=200,
            json={
                "value": [
                    {"Id": 1, "Name": "test-bucket", "Identifier": "id-1"},
                    {"Id": 2, "Name": "another-test", "Identifier": "id-2"},
                ]
            },
        )

        buckets = list(service.list(name="test"))
        assert len(buckets) == 2
        assert buckets[0].name == "test-bucket"

    def test_list_with_folder_path(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test listing with folder context."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=100",
            status_code=200,
            json={"value": [{"Id": 1, "Name": "bucket-1", "Identifier": "id-1"}]},
            match_headers={"x-uipath-folderpath": "Production"},
        )

        buckets = list(service.list(folder_path="Production"))
        assert len(buckets) == 1

    def test_list_empty_results(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test list() with no buckets."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=100",
            status_code=200,
            json={"value": []},
        )

        buckets = list(service.list())
        assert len(buckets) == 0

    def test_list_pagination_stops_on_partial_page(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test pagination stops when fewer items than page size."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=100",
            status_code=200,
            json={
                "value": [
                    {"Id": i, "Name": f"bucket-{i}", "Identifier": f"id-{i}"}
                    for i in range(30)
                ]
            },
        )

        buckets = list(service.list())
        assert len(buckets) == 30
        # Verify only one request was made (no pagination)
        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.asyncio
    async def test_list_async(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test async version of list()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=100",
            status_code=200,
            json={
                "value": [
                    {"Id": i, "Name": f"bucket-{i}", "Identifier": f"id-{i}"}
                    for i in range(10)
                ]
            },
        )

        buckets = []
        for bucket in (await service.list_async()).items:
            buckets.append(bucket)

        assert len(buckets) == 10


class TestExists:
    """Tests for exists() method."""

    def test_exists_bucket_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists() returns True when bucket found."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 1, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        assert service.exists("test-bucket") is True

    def test_exists_bucket_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists() returns False for LookupError."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'nonexistent'&$top=1",
            status_code=200,
            json={"value": []},
        )

        assert service.exists("nonexistent") is False

    def test_exists_propagates_network_errors(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists() propagates non-LookupError exceptions."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'error-bucket'&$top=1",
            status_code=500,
        )

        # Should raise exception (not return False)
        from uipath.platform.errors import EnrichedException

        with pytest.raises(EnrichedException):
            service.exists("error-bucket")

    @pytest.mark.asyncio
    async def test_exists_async(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test async version of exists()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'async-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 1, "Name": "async-bucket", "Identifier": "id-1"}]},
        )

        result = await service.exists_async("async-bucket")
        assert result is True


class TestCreate:
    """Tests for create() method."""

    def test_create_with_auto_uuid(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test create() auto-generates UUID if not provided."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets",
            status_code=201,
            json={"Id": 1, "Name": "new-bucket", "Identifier": "auto-uuid-123"},
            match_content=None,  # We'll check the request separately
        )

        bucket = service.create("new-bucket")
        assert bucket.id == 1
        assert bucket.name == "new-bucket"

        # Verify UUID was in request
        requests = httpx_mock.get_requests()
        assert len(requests) == 1
        import json

        body = json.loads(requests[0].content)
        assert "Identifier" in body
        assert len(body["Identifier"]) > 0  # UUID generated

    def test_create_with_explicit_uuid(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test create() uses provided UUID."""
        custom_uuid = "custom-uuid-456"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets",
            status_code=201,
            json={
                "Id": 1,
                "Name": "new-bucket",
                "Identifier": custom_uuid,
            },
        )

        bucket = service.create("new-bucket", identifier=custom_uuid)
        assert bucket.identifier == custom_uuid

        # Verify exact UUID in request
        requests = httpx_mock.get_requests()
        import json

        body = json.loads(requests[0].content)
        assert body["Identifier"] == custom_uuid

    def test_create_with_description(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test create() includes description."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets",
            status_code=201,
            json={
                "Id": 1,
                "Name": "new-bucket",
                "Identifier": "id-1",
                "Description": "Test description",
            },
        )

        service.create("new-bucket", description="Test description")

        # Verify Description field in request body
        requests = httpx_mock.get_requests()
        import json

        body = json.loads(requests[0].content)
        assert body["Description"] == "Test description"

    def test_create_with_folder_context(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test create() with folder_path."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets",
            status_code=201,
            json={"Id": 1, "Name": "new-bucket", "Identifier": "id-1"},
            match_headers={"x-uipath-folderpath": "Production"},
        )

        bucket = service.create("new-bucket", folder_path="Production")
        assert bucket.id == 1

    def test_create_name_escaping(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test bucket names with special chars don't break creation."""
        bucket_name = "Test's Bucket"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets",
            status_code=201,
            json={"Id": 1, "Name": bucket_name, "Identifier": "id-1"},
        )

        bucket = service.create(bucket_name)
        assert bucket.name == bucket_name

    @pytest.mark.asyncio
    async def test_create_async(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test async version of create()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets",
            status_code=201,
            json={"Id": 1, "Name": "async-bucket", "Identifier": "id-1"},
        )

        bucket = await service.create_async("async-bucket")
        assert bucket.id == 1


class TestDelete:
    """Tests for delete() / delete_async().

    Regression coverage for UV-14977: delete() must build the folder header
    from the folder_path/folder_key arguments (via header_folder), not solely
    from the UIPATH_FOLDER_PATH / UIPATH_FOLDER_KEY env vars.
    """

    def test_delete_by_name_uses_folder_path_arg(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """delete(name=..., folder_path=...) sends the arg folder header on DELETE."""
        # retrieve() locates the bucket in the target folder
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'old-storage'&$top=1",
            status_code=200,
            json={"value": [{"Id": 203380, "Name": "old-storage", "Identifier": "id"}]},
            match_headers={"x-uipath-folderpath": "Playground"},
        )
        # the DELETE must carry the arg folder header (not the env-var fallback)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(203380)",
            method="DELETE",
            status_code=204,
            match_headers={"x-uipath-folderpath": "Playground"},
        )

        service.delete(name="old-storage", folder_path="Playground")

    def test_delete_by_key_uses_folder_key_arg(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """delete(key=..., folder_key=...) sends the arg folder-key header on DELETE."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='bucket-key')",
            status_code=200,
            json={"value": [{"Id": 55, "Name": "kbucket", "Identifier": "bucket-key"}]},
            match_headers={"x-uipath-folderkey": "folder-123"},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(55)",
            method="DELETE",
            status_code=204,
            match_headers={"x-uipath-folderkey": "folder-123"},
        )

        service.delete(key="bucket-key", folder_key="folder-123")

    @pytest.mark.asyncio
    async def test_delete_async_uses_folder_path_arg(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Async version honors the folder_path argument on DELETE."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'old-storage'&$top=1",
            status_code=200,
            json={"value": [{"Id": 99, "Name": "old-storage", "Identifier": "id"}]},
            match_headers={"x-uipath-folderpath": "Playground"},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(99)",
            method="DELETE",
            status_code=204,
            match_headers={"x-uipath-folderpath": "Playground"},
        )

        await service.delete_async(name="old-storage", folder_path="Playground")


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    def test_retrieve_with_quotes_in_name(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test bucket name with single quotes (OData escaping)."""
        bucket_name = "Test's Bucket"
        escaped_name = "Test''s Bucket"  # OData escaping

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq '{escaped_name}'&$top=1",
            status_code=200,
            json={"value": [{"Id": 1, "Name": bucket_name, "Identifier": "id-1"}]},
        )

        bucket = service.retrieve(name=bucket_name)
        assert bucket.name == bucket_name

    def test_retrieve_key_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test retrieve by key raises LookupError."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='nonexistent')",
            status_code=200,
            json={"value": []},
        )

        with pytest.raises(LookupError, match="key 'nonexistent' not found"):
            service.retrieve(key="nonexistent")

    def test_retrieve_name_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test retrieve by name raises LookupError."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'nonexistent'&$top=1",
            status_code=200,
            json={"value": []},
        )

        with pytest.raises(LookupError, match="name 'nonexistent' not found"):
            service.retrieve(name="nonexistent")

    def test_list_handles_odata_collection_wrapper(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test list() handles OData 'value' array correctly."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=100",
            status_code=200,
            json={
                "value": [{"Id": 1, "Name": "bucket-1", "Identifier": "id-1"}],
                "@odata.context": "https://example.com/$metadata#Buckets",
            },
        )

        buckets = list(service.list())
        assert len(buckets) == 1
        assert buckets[0].id == 1


class TestListFiles:
    """Tests for list_files() method (REST ListFiles API)."""

    def test_list_files_basic(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test basic file listing with list_files()."""
        # Mock bucket retrieve
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # Mock ListFiles response
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?takeHint=500",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "data/file1.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    },
                    {
                        "fullPath": "data/file2.txt",
                        "contentType": "text/plain",
                        "size": 200,
                        "lastModified": "2024-01-02T00:00:00Z",
                    },
                ],
                "continuationToken": None,
            },
        )

        result = service.list_files(name="test-bucket")

        files = result.items
        token = result.continuation_token
        assert token is None  # No more pages
        assert len(files) == 2
        assert files[0].path == "data/file1.txt"
        assert files[0].size == 100
        assert files[1].path == "data/file2.txt"
        assert files[1].size == 200

    def test_list_files_with_prefix(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test list_files() with prefix filter."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=data&takeHint=500",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "data/file1.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                ],
                "continuationToken": None,
            },
        )

        result = service.list_files(name="test-bucket", prefix="data")

        files = result.items
        token = result.continuation_token
        assert token is None
        assert len(files) == 1
        assert files[0].path == "data/file1.txt"

    def test_list_files_pagination(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test list_files() handles pagination with continuationToken."""
        # Mock bucket retrieval (called twice - once for each page)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # First page
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?takeHint=500",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": f"/file{i}.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                    for i in range(500)
                ],
                "continuationToken": "page2token",
            },
        )

        # Second page
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?continuationToken=page2token&takeHint=500",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": f"/file{i}.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                    for i in range(500, 550)
                ],
                "continuationToken": None,
            },
        )

        # Manual pagination
        all_files = []
        token = None

        # First page
        result = service.list_files(name="test-bucket", continuation_token=token)

        files = result.items
        token = result.continuation_token
        assert len(files) == 500
        assert token == "page2token"
        all_files.extend(files)

        # Second page
        result = service.list_files(name="test-bucket", continuation_token=token)

        files = result.items
        token = result.continuation_token
        assert len(files) == 50
        assert token is None  # No more pages
        all_files.extend(files)

        assert len(all_files) == 550

    def test_list_files_empty(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test list_files() with empty bucket."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'empty-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 456, "Name": "empty-bucket", "Identifier": "id-2"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/456/ListFiles?takeHint=500",
            status_code=200,
            json={"items": [], "continuationToken": None},
        )

        result = service.list_files(name="empty-bucket")

        files = result.items
        token = result.continuation_token
        assert token is None  # No more pages
        assert len(files) == 0

    @pytest.mark.asyncio
    async def test_list_files_async(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test async version of list_files()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?takeHint=500",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "async-file.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                ],
                "continuationToken": None,
            },
        )

        result = await service.list_files_async(name="test-bucket")
        files = result.items
        token = result.continuation_token
        assert token is None  # No more pages
        assert len(files) == 1
        assert files[0].path == "async-file.txt"


class TestGetFiles:
    """Tests for get_files() method (OData GetFiles API)."""

    def test_get_files_basic(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test basic file listing with get_files()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": "file1.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                    },
                    {
                        "FullPath": "file2.txt",
                        "ContentType": "text/plain",
                        "Size": 200,
                        "IsDirectory": False,
                    },
                ]
            },
        )

        files = list(service.get_files(name="test-bucket"))
        assert len(files) == 2
        assert files[0].path == "file1.txt"
        assert files[0].size == 100
        assert files[1].path == "file2.txt"
        assert files[1].size == 200

    def test_get_files_with_glob(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test get_files() with glob pattern."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&fileNameGlob=%2A.txt&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": "file1.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                    }
                ]
            },
        )

        files = list(service.get_files(name="test-bucket", file_name_glob="*.txt"))
        assert len(files) == 1
        assert files[0].path == "file1.txt"

    def test_get_files_with_recursive(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test get_files() with recursive flag."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=docs&recursive=true&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": "docs/file1.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                    },
                    {
                        "FullPath": "docs/subdir/file2.txt",
                        "ContentType": "text/plain",
                        "Size": 200,
                        "IsDirectory": False,
                    },
                ]
            },
        )

        files = list(
            service.get_files(name="test-bucket", prefix="docs", recursive=True)
        )
        assert len(files) == 2
        assert files[1].path == "docs/subdir/file2.txt"

    def test_get_files_filters_directories(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test get_files() filters out directories."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": "file1.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                    },
                    {
                        "FullPath": "folder1",
                        "ContentType": None,
                        "Size": 0,
                        "IsDirectory": True,
                    },
                    {
                        "FullPath": "file2.txt",
                        "ContentType": "text/plain",
                        "Size": 200,
                        "IsDirectory": False,
                    },
                ]
            },
        )

        files = list(service.get_files(name="test-bucket"))
        # Should only get 2 files, directory should be filtered out
        assert len(files) == 2
        assert all(not f.is_directory for f in files)

    def test_get_files_pagination(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test get_files() handles pagination with $skip and $top."""
        # Mock bucket retrieval (called twice - once for each page)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # First page (full page of 500)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": f"file{i}.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                    }
                    for i in range(500)
                ]
            },
        )

        # Second page (partial page of 50)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24skip=500&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": f"file{i}.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                    }
                    for i in range(500, 550)
                ]
            },
        )

        # Manual pagination to get all files across both pages
        all_files = []
        skip = 0
        while True:
            result = service.get_files(name="test-bucket", skip=skip)
            all_files.extend(result.items)
            if not result.has_more:
                break
            skip += result.top

        assert len(all_files) == 550

    def test_get_files_empty(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test get_files() with empty bucket."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'empty-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 456, "Name": "empty-bucket", "Identifier": "id-2"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(456)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=500",
            status_code=200,
            json={"value": []},
        )

        files = list(service.get_files(name="empty-bucket"))
        assert len(files) == 0

    def test_get_files_without_last_modified(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test get_files() handles missing lastModified field."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": "file1.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                        # Note: No LastModified field (GetFiles doesn't provide it)
                    }
                ]
            },
        )

        files = list(service.get_files(name="test-bucket"))
        assert len(files) == 1
        assert files[0].last_modified is None  # Should be None, not error

    @pytest.mark.asyncio
    async def test_get_files_async(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test async version of get_files()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=500",
            status_code=200,
            json={
                "value": [
                    {
                        "FullPath": "async-file.txt",
                        "ContentType": "text/plain",
                        "Size": 100,
                        "IsDirectory": False,
                    }
                ]
            },
        )

        result = await service.get_files_async(name="test-bucket")
        files = result.items
        assert len(files) == 1
        assert files[0].path == "async-file.txt"


class TestExistsFile:
    """Tests for exists_file() method."""

    @pytest.mark.parametrize("blob_file_path", ["data/file.txt", "/data/file.txt"])
    def test_exists_file_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
        blob_file_path: str,
    ):
        """Test exists_file() returns True when file is found."""
        # Mock bucket retrieve
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # Mock ListFiles response with matching file (take_hint=1 for performance)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Fdata%2Ffile.txt&takeHint=1",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "data/file.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                ],
                "continuationToken": None,
            },
        )

        result = service.exists_file(name="test-bucket", blob_file_path=blob_file_path)
        assert result is True

    def test_exists_file_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists_file() returns False when file is not found."""
        # Mock bucket retrieve
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # Mock ListFiles response with no matching files
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Fnonexistent.txt&takeHint=1",
            status_code=200,
            json={"items": [], "continuationToken": None},
        )

        result = service.exists_file(
            name="test-bucket", blob_file_path="nonexistent.txt"
        )
        assert result is False

    def test_exists_file_bucket_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists_file() raises LookupError when bucket doesn't exist."""
        # Mock bucket retrieve returning empty (bucket not found)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'nonexistent-bucket'&$top=1",
            status_code=200,
            json={"value": []},
        )

        # Should raise LookupError, not return False
        with pytest.raises(LookupError, match="Bucket.*not found"):
            service.exists_file(
                name="nonexistent-bucket", blob_file_path="some-file.txt"
            )

    def test_exists_file_short_circuit_on_match(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists_file() stops iteration on first match (short-circuit)."""
        # Mock bucket retrieve
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # Mock first page with matching file
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Ftarget.txt&takeHint=1",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "target.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                ],
                "continuationToken": "next-page-token",  # Has more pages
            },
        )

        # Should not request second page since file was found on first page
        result = service.exists_file(name="test-bucket", blob_file_path="target.txt")
        assert result is True

        # Verify only 2 requests were made (retrieve + first page)
        # NOT 3 requests (which would include second page)
        requests = httpx_mock.get_requests()
        assert len(requests) == 2

    def test_exists_file_searches_across_pages(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists_file() searches across multiple pages if needed."""
        # Mock bucket retrieve
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # First page - no match
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Ftarget.txt&takeHint=1",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "other-file.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                ],
                "continuationToken": "page2",
            },
        )

        # Second page - found
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Ftarget.txt&continuationToken=page2&takeHint=1",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "target.txt",
                        "contentType": "text/plain",
                        "size": 200,
                        "lastModified": "2024-01-02T00:00:00Z",
                    }
                ],
                "continuationToken": None,
            },
        )

        result = service.exists_file(name="test-bucket", blob_file_path="target.txt")
        assert result is True

        # Should have made 3 requests (retrieve + page1 + page2)
        requests = httpx_mock.get_requests()
        assert len(requests) == 3

    def test_exists_file_with_folder_context(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test exists_file() with folder_path parameter."""
        # Mock bucket retrieve with folder path
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Ffile.txt&takeHint=1",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "file.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                ],
                "continuationToken": None,
            },
        )

        result = service.exists_file(
            name="test-bucket", blob_file_path="file.txt", folder_path="Production"
        )
        assert result is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("blob_file_path", ["async-file.txt", "/async-file.txt"])
    async def test_exists_file_async(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
        blob_file_path: str,
    ):
        """Test async version of exists_file()."""
        # Mock bucket retrieve
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        # Mock ListFiles response
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Fasync-file.txt&takeHint=1",
            status_code=200,
            json={
                "items": [
                    {
                        "fullPath": "async-file.txt",
                        "contentType": "text/plain",
                        "size": 100,
                        "lastModified": "2024-01-01T00:00:00Z",
                    }
                ],
                "continuationToken": None,
            },
        )

        result = await service.exists_file_async(
            name="test-bucket", blob_file_path=blob_file_path
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_exists_file_async_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test async version returns False when file not found."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            status_code=200,
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/api/Buckets/123/ListFiles?prefix=%2Fmissing.txt&takeHint=1",
            status_code=200,
            json={"items": [], "continuationToken": None},
        )

        result = await service.exists_file_async(
            name="test-bucket", blob_file_path="missing.txt"
        )
        assert result is False

    def test_exists_file_empty_path_raises_error(self, service: BucketsService):
        """Test exists_file() raises ValueError for empty blob_file_path."""
        with pytest.raises(ValueError, match="blob_file_path cannot be empty"):
            service.exists_file(name="test-bucket", blob_file_path="")

    def test_exists_file_whitespace_path_raises_error(self, service: BucketsService):
        """Test exists_file() raises ValueError for whitespace-only blob_file_path."""
        with pytest.raises(ValueError, match="blob_file_path cannot be empty"):
            service.exists_file(name="test-bucket", blob_file_path="   ")

    @pytest.mark.asyncio
    async def test_exists_file_async_empty_path_raises_error(
        self, service: BucketsService
    ):
        """Test async version raises ValueError for empty blob_file_path."""
        with pytest.raises(ValueError, match="blob_file_path cannot be empty"):
            await service.exists_file_async(name="test-bucket", blob_file_path="")

    @pytest.mark.asyncio
    async def test_exists_file_async_whitespace_path_raises_error(
        self, service: BucketsService
    ):
        """Test async version raises ValueError for whitespace-only blob_file_path."""
        with pytest.raises(ValueError, match="blob_file_path cannot be empty"):
            await service.exists_file_async(name="test-bucket", blob_file_path="  ")


class TestTopParameterValidation:
    """Test top parameter validation for methods using 'top' parameter."""

    # -------------------- list() tests --------------------

    def test_list_top_exceeds_maximum(self, service: BucketsService):
        """Test that top > 1000 raises ValueError for list()."""
        with pytest.raises(ValueError, match=r"top must be <= 1000.*requested: 1001"):
            service.list(top=1001)

    def test_list_top_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 1000 is allowed for list()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=1000",
            json={"value": [], "@odata.count": 0},
        )
        result = service.list(top=1000)
        assert result is not None
        assert len(result.items) == 0

    def test_list_top_below_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 999 is allowed for list()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=999",
            json={"value": [], "@odata.count": 0},
        )
        result = service.list(top=999)
        assert result is not None

    # -------------------- list_async() tests --------------------

    @pytest.mark.asyncio
    async def test_list_async_top_exceeds_maximum(self, service: BucketsService):
        """Test that top > 1000 raises ValueError for list_async()."""
        with pytest.raises(ValueError, match=r"top must be <= 1000.*requested: 2000"):
            await service.list_async(top=2000)

    @pytest.mark.asyncio
    async def test_list_async_top_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 1000 is allowed for list_async()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=1000",
            json={"value": [], "@odata.count": 0},
        )
        result = await service.list_async(top=1000)
        assert result is not None

    @pytest.mark.asyncio
    async def test_list_async_top_below_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 999 is allowed for list_async()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=0&$top=999",
            json={"value": [], "@odata.count": 0},
        )
        result = await service.list_async(top=999)
        assert result is not None

    # -------------------- get_files() tests --------------------

    def test_get_files_top_exceeds_maximum(self, service: BucketsService):
        """Test that top > 1000 raises ValueError for get_files()."""
        with pytest.raises(ValueError, match=r"top must be <= 1000"):
            service.get_files(name="test-bucket", top=1001)

    def test_get_files_top_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 1000 is allowed for get_files()."""
        # Mock bucket retrieval
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        # Mock file retrieval with GetFiles endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=1000",
            json={"value": []},
        )
        result = service.get_files(name="test-bucket", top=1000)
        assert result is not None

    def test_get_files_top_below_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 999 is allowed for get_files()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=999",
            json={"value": []},
        )
        result = service.get_files(name="test-bucket", top=999)
        assert result is not None

    # -------------------- get_files_async() tests --------------------

    @pytest.mark.asyncio
    async def test_get_files_async_top_exceeds_maximum(self, service: BucketsService):
        """Test that top > 1000 raises ValueError for get_files_async()."""
        with pytest.raises(ValueError, match=r"top must be <= 1000"):
            await service.get_files_async(name="test-bucket", top=1001)

    @pytest.mark.asyncio
    async def test_get_files_async_top_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 1000 is allowed for get_files_async()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=1000",
            json={"value": []},
        )
        result = await service.get_files_async(name="test-bucket", top=1000)
        assert result is not None

    @pytest.mark.asyncio
    async def test_get_files_async_top_below_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that top = 999 is allowed for get_files_async()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24top=999",
            json={"value": []},
        )
        result = await service.get_files_async(name="test-bucket", top=999)
        assert result is not None

    # -------------------- skip parameter validation tests --------------------

    def test_list_skip_exceeds_maximum(self, service: BucketsService):
        """Test that skip > 10000 raises ValueError for list()."""
        with pytest.raises(
            ValueError, match=r"skip must be <= 10000.*requested: 10001"
        ):
            service.list(skip=10001)

    def test_list_skip_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that skip = 10000 is allowed for list()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=10000&$top=100",
            json={"value": [], "@odata.count": 0},
        )
        result = service.list(skip=10000)
        assert result is not None

    def test_list_skip_below_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that skip = 9999 is allowed for list()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=9999&$top=100",
            json={"value": [], "@odata.count": 0},
        )
        result = service.list(skip=9999)
        assert result is not None

    @pytest.mark.asyncio
    async def test_list_async_skip_exceeds_maximum(self, service: BucketsService):
        """Test that skip > 10000 raises ValueError for list_async()."""
        with pytest.raises(
            ValueError, match=r"skip must be <= 10000.*requested: 20000"
        ):
            await service.list_async(skip=20000)

    @pytest.mark.asyncio
    async def test_list_async_skip_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that skip = 10000 is allowed for list_async()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=10000&$top=100",
            json={"value": [], "@odata.count": 0},
        )
        result = await service.list_async(skip=10000)
        assert result is not None

    def test_get_files_skip_exceeds_maximum(self, service: BucketsService):
        """Test that skip > 10000 raises ValueError for get_files()."""
        with pytest.raises(ValueError, match=r"skip must be <= 10000"):
            service.get_files(name="test-bucket", skip=10001)

    def test_get_files_skip_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that skip = 10000 is allowed for get_files()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24skip=10000&%24top=500",
            json={"value": []},
        )
        result = service.get_files(name="test-bucket", skip=10000)
        assert result is not None

    @pytest.mark.asyncio
    async def test_get_files_async_skip_exceeds_maximum(self, service: BucketsService):
        """Test that skip > 10000 raises ValueError for get_files_async()."""
        with pytest.raises(ValueError, match=r"skip must be <= 10000"):
            await service.get_files_async(name="test-bucket", skip=10001)

    @pytest.mark.asyncio
    async def test_get_files_async_skip_at_maximum(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that skip = 10000 is allowed for get_files_async()."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$filter=Name eq 'test-bucket'&$top=1",
            json={"value": [{"Id": 123, "Name": "test-bucket", "Identifier": "id-1"}]},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetFiles?directory=%2F&%24skip=10000&%24top=500",
            json={"value": []},
        )
        result = await service.get_files_async(name="test-bucket", skip=10000)
        assert result is not None

    def test_combined_max_skip_and_top(
        self,
        service: BucketsService,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ):
        """Test that skip=10000 and top=1000 work together (combined boundary)."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets?$skip=10000&$top=1000",
            json={"value": [], "@odata.count": 0},
        )
        result = service.list(skip=10000, top=1000)
        assert result is not None


class TestOpen:
    BUCKET_KEY = "bucket-key"
    BLOB_FILE_PATH = "loans/loan-123.pdf"
    BLOB_URL = "https://test-storage.com/loans/loan-123.pdf"
    UPLOAD_URL = "https://test-du.com/digitization/start"
    CONTENT = b"%PDF-1.7\n" + bytes(range(256)) * 1024  # spans several 64 KiB chunks
    ETAG = {"ETag": '"v1"'}

    @pytest.fixture
    def read_uri_url(self, base_url: str, org: str, tenant: str) -> str:
        return (
            f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)"
            f"/UiPath.Server.Configuration.OData.GetReadUri?path={self.BLOB_FILE_PATH}"
        )

    @pytest.fixture
    def orchestrator(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        read_uri_url: str,
    ):
        """Mock the bucket lookup and the read-URL lookups for the file."""

        def mock(
            *,
            requires_auth: bool = False,
            read_uri_lookups: int = 1,
            uri: Optional[str] = None,
        ) -> None:
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='{self.BUCKET_KEY}')",
                json={
                    "value": [{"Id": 123, "Name": "Loans", "Identifier": "bucket-key"}]
                },
            )
            for _ in range(read_uri_lookups):
                httpx_mock.add_response(
                    url=read_uri_url,
                    json={
                        "Uri": uri or self.BLOB_URL,
                        "Headers": {
                            "Keys": ["x-ms-blob-type"],
                            "Values": ["BlockBlob"],
                        },
                        "RequiresAuth": requires_auth,
                    },
                )

        return mock

    @pytest.fixture
    def http_spans(self, httpx_mock: HTTPXMock):
        """The spans of httpx instrumentation, as the agents runtime sets it up.

        Instrumented after `httpx_mock`, so that it wraps the mocked transport.
        """
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        instrumentor = HTTPXClientInstrumentor()
        instrumentor.instrument(tracer_provider=provider)
        try:
            yield exporter
        finally:
            instrumentor.uninstrument()

    def open(self, service: BucketsService):
        return service.open(key=self.BUCKET_KEY, blob_file_path=self.BLOB_FILE_PATH)

    def test_reads_the_file_from_one_download(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator()
        httpx_mock.add_response(url=self.BLOB_URL, content=self.CONTENT)

        with self.open(service) as file:
            assert file.name == "loan-123.pdf"
            assert file.read() == self.CONTENT

        [download] = httpx_mock.get_requests(url=self.BLOB_URL)
        assert "range" not in download.headers
        assert "authorization" not in download.headers
        assert download.headers["accept-encoding"] == "identity"
        assert download.headers["x-ms-blob-type"] == "BlockBlob"

    def test_the_read_url_is_looked_up_when_the_download_starts(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        read_uri_url: str,
    ):
        """A URL looked up by open() could expire before the first read."""
        orchestrator()
        httpx_mock.add_response(url=self.BLOB_URL, content=self.CONTENT)

        with self.open(service) as file:
            assert httpx_mock.get_requests(url=read_uri_url) == []
            assert file.read() == self.CONTENT

        assert len(httpx_mock.get_requests(url=read_uri_url)) == 1

    def test_the_size_comes_from_the_download_the_read_continues(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator()
        httpx_mock.add_response(url=self.BLOB_URL, content=self.CONTENT)

        with self.open(service) as file:
            assert file.seek(0, os.SEEK_END) == len(self.CONTENT)
            file.seek(0)
            assert file.read() == self.CONTENT

        assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 1

    def test_rewinding_downloads_again_from_a_new_url(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        read_uri_url: str,
    ):
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL, headers=self.ETAG, content=self.CONTENT, is_reusable=True
        )

        with self.open(service) as file:
            assert file.read() == self.CONTENT
            file.seek(0)
            assert file.read() == self.CONTENT

        assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 2
        assert len(httpx_mock.get_requests(url=read_uri_url)) == 2

    def test_seeking_ahead_downloads_a_range(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator()
        start, size = 70_000, len(self.CONTENT)
        httpx_mock.add_response(
            url=self.BLOB_URL,
            match_headers={"Range": f"bytes={start}-"},
            status_code=206,
            headers={"Content-Range": f"bytes {start}-{size - 1}/{size}"},
            content=self.CONTENT[start:],
        )

        with self.open(service) as file:
            file.seek(start)
            assert file.read() == self.CONTENT[start:]
            assert file.seek(0, os.SEEK_END) == size

    def test_seeking_ahead_when_the_storage_ignores_the_range(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator()
        start = 70_000
        httpx_mock.add_response(
            url=self.BLOB_URL,
            match_headers={"Range": f"bytes={start}-"},
            content=self.CONTENT,
        )

        with self.open(service) as file:
            file.seek(start)
            assert file.read() == self.CONTENT[start:]

    def test_storage_that_requires_auth_gets_the_platform_credentials(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        secret: str,
    ):
        orchestrator(requires_auth=True)
        httpx_mock.add_response(url=self.BLOB_URL, content=self.CONTENT)

        with self.open(service) as file:
            assert file.read() == self.CONTENT

        [download] = httpx_mock.get_requests(url=self.BLOB_URL)
        assert download.headers["authorization"] == f"Bearer {secret}"

    def test_a_failed_download_raises(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator()
        httpx_mock.add_response(url=self.BLOB_URL, status_code=404, text="BlobNotFound")

        with self.open(service) as file:
            with pytest.raises(EnrichedException) as error:
                file.read()

        assert error.value.status_code == 404

    def test_a_download_is_not_retried_by_the_reader(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        """Whoever reads the file retries, so a storage 503 is retried at one layer."""
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(url=self.BLOB_URL, status_code=503)
        httpx_mock.add_response(url=self.BLOB_URL, content=self.CONTENT)

        with self.open(service) as file:
            with pytest.raises(EnrichedException) as error:
                file.read()
            assert error.value.status_code == 503
            assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 1
            assert file.read() == self.CONTENT  # the caller's retry

    def test_uploads_with_its_size_and_resends_whole_on_retry(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        """The way `sdk.documents` uploads it: httpx `files=`, sent again on a retry."""
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL, headers=self.ETAG, content=self.CONTENT, is_reusable=True
        )
        httpx_mock.add_response(url=self.UPLOAD_URL, method="POST", status_code=503)
        httpx_mock.add_response(url=self.UPLOAD_URL, method="POST")

        with self.open(service) as file, httpx.Client() as client:
            for status_code in (503, 200):
                response = client.post(self.UPLOAD_URL, files={"File": file})
                assert response.status_code == status_code

        uploads = httpx_mock.get_requests(url=self.UPLOAD_URL)
        assert len(uploads) == 2
        for upload in uploads:
            body = upload.read()
            assert "transfer-encoding" not in upload.headers
            assert int(upload.headers["content-length"]) == len(body)
            assert self.CONTENT in body
            assert b'filename="loan-123.pdf"' in body
            assert b"Content-Type: application/pdf" in body

    def test_a_failed_download_is_started_again_by_the_next_read(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        """A rewind after a failure before the first chunk must not read as the end."""

        class ResetBeforeFirstChunk(httpx.SyncByteStream):
            def __iter__(self):
                raise httpx.ReadError("connection reset")
                yield b""  # makes this a generator

        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL,
            headers={**self.ETAG, "Content-Length": str(len(self.CONTENT))},
            stream=ResetBeforeFirstChunk(),
        )
        httpx_mock.add_response(
            url=self.BLOB_URL, headers=self.ETAG, content=self.CONTENT
        )

        with self.open(service) as file:
            with pytest.raises(BucketFileReadError, match="loan-123.pdf") as error:
                file.read()
            assert isinstance(error.value.__cause__, httpx.ReadError)
            file.seek(0)
            assert file.read() == self.CONTENT

        assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 2

    def test_without_a_reported_size_the_end_is_found_by_reading(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator()
        httpx_mock.add_response(
            url=self.BLOB_URL, stream=IteratorStream([self.CONTENT])
        )

        with self.open(service) as file:
            with pytest.raises(io.UnsupportedOperation):  # no size reported yet
                file.seek(0, os.SEEK_END)
            assert file.read() == self.CONTENT
            assert file.read() == b""
            assert file.seek(0, os.SEEK_END) == len(self.CONTENT)

        assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 1

    def test_reading_past_the_end_before_any_read_returns_nothing(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator()
        size = len(self.CONTENT)
        httpx_mock.add_response(
            url=self.BLOB_URL,
            match_headers={"Range": f"bytes={size + 10}-"},
            status_code=416,
            headers={"Content-Range": f"bytes */{size}"},
        )

        with self.open(service) as file:
            file.seek(size + 10)
            assert file.read() == b""
            assert file.seek(0, os.SEEK_END) == size

    def test_storage_that_requires_auth_gets_the_current_token(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A token renewed during the job replaces the one the client was built with."""
        orchestrator(requires_auth=True)
        httpx_mock.add_response(url=self.BLOB_URL, content=self.CONTENT)
        service._config.secret_from_environment = True
        monkeypatch.setattr(service, "_current_secret", lambda: "renewed-token")

        with self.open(service) as file:
            assert file.read() == self.CONTENT

        [download] = httpx_mock.get_requests(url=self.BLOB_URL)
        assert download.headers["authorization"] == "Bearer renewed-token"

    @pytest.mark.parametrize(
        "replacement",
        [
            pytest.param({"ETag": '"v2"'}, id="new-etag"),
            pytest.param({"ETag": '"v1"', "size": 999}, id="new-size"),
        ],
    )
    def test_a_file_replaced_in_the_bucket_fails_the_next_download(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        replacement: dict[str, Any],
    ):
        """A rewind or retried upload must not cut off or mix two versions."""
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL, headers={"ETag": '"v1"'}, content=self.CONTENT
        )
        httpx_mock.add_response(
            url=self.BLOB_URL,
            headers={"ETag": replacement["ETag"]},
            content=b"%" * replacement.get("size", len(self.CONTENT) + 10),
        )

        with self.open(service) as file:
            assert file.read() == self.CONTENT
            file.seek(0)
            with pytest.raises(BucketFileChangedError, match="loan-123.pdf"):
                file.read()

    def test_a_later_download_gives_the_size_when_the_first_did_not(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        orchestrator(read_uri_lookups=2)
        start, size = 70_000, len(self.CONTENT)
        httpx_mock.add_response(
            url=self.BLOB_URL, headers=self.ETAG, stream=IteratorStream([self.CONTENT])
        )
        httpx_mock.add_response(
            url=self.BLOB_URL,
            match_headers={"Range": f"bytes={start}-"},
            status_code=206,
            headers={**self.ETAG, "Content-Range": f"bytes {start}-{size - 1}/{size}"},
            content=self.CONTENT[start:],
        )

        with self.open(service) as file:
            assert file.read(10) == self.CONTENT[:10]
            with pytest.raises(io.UnsupportedOperation):  # no size reported yet
                file.seek(0, os.SEEK_END)
            file.seek(start)
            assert file.read(10) == self.CONTENT[start : start + 10]
            # Known from the 206's Content-Range, before reaching the end.
            assert file.seek(0, os.SEEK_END) == size

    def test_an_error_response_is_closed_when_reading_its_body_fails(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        class TimesOutWhileReading(httpx.SyncByteStream):
            closed = False

            def __iter__(self):
                raise httpx.ReadTimeout("timed out reading the error body")
                yield b""  # makes this a generator

            def close(self):
                self.closed = True

        orchestrator()
        body = TimesOutWhileReading()
        httpx_mock.add_response(url=self.BLOB_URL, status_code=503, stream=body)

        with self.open(service) as file:
            with pytest.raises(BucketFileReadError) as error:
                file.read()

        assert isinstance(error.value.__cause__, httpx.ReadTimeout)
        assert body.closed

    def test_a_failed_download_keeps_the_signature_out_of_the_error(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        """The query string of a read URL is its signature, which gives access."""
        signed_url = f"{self.BLOB_URL}?sv=2024&se=2099&sig=SECRET"
        orchestrator(uri=signed_url)
        httpx_mock.add_response(
            url=signed_url, status_code=503, headers={"Retry-After": "7"}
        )

        with self.open(service) as file:
            with pytest.raises(EnrichedException) as error:
                file.read()

        assert "SECRET" not in "".join(traceback.format_exception(error.value))
        assert error.value.url == self.BLOB_URL
        cause = error.value.__cause__
        assert isinstance(cause, httpx.HTTPStatusError)
        assert cause.request.url == self.BLOB_URL
        # What the retry of whoever reads the file needs.
        assert error.value.status_code == 503
        assert is_retryable_platform_exception(error.value)
        assert extract_retry_after_from_chain(error.value) == 7

    @pytest.mark.parametrize("status_code", [200, 403])
    def test_the_signature_stays_out_of_http_spans(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        http_spans: InMemorySpanExporter,
        status_code: int,
    ):
        """HTTP client spans record the URL; OTel redacts `sig`, not every signature."""
        signed_url = f"{self.BLOB_URL}?X-Amz-Credential=KEY&X-Amz-Signature=SECRET"
        orchestrator(uri=signed_url)
        httpx_mock.add_response(
            url=signed_url, status_code=status_code, content=self.CONTENT
        )

        with self.open(service) as file:
            if status_code == 200:
                assert file.read() == self.CONTENT
            else:
                with pytest.raises(EnrichedException):
                    file.read()

        spans = [span.to_json() for span in http_spans.get_finished_spans()]
        # The other requests are traced: the instrumentation is on.
        assert any("GetReadUri" in span for span in spans)
        assert not any("SECRET" in span for span in spans)

    def test_the_read_url_lookup_is_not_retried_by_the_reader(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        read_uri_url: str,
    ):
        """Whoever reads the file retries, so a lookup 503 is retried at one layer."""
        orchestrator(read_uri_lookups=0)
        httpx_mock.add_response(
            url=read_uri_url, status_code=503, headers={"Retry-After": "0"}
        )

        with self.open(service) as file:
            with pytest.raises(EnrichedException) as error:
                file.read()

        assert error.value.status_code == 503
        assert len(httpx_mock.get_requests(url=read_uri_url)) == 1

    def test_a_lookup_failure_is_retried_at_one_layer_by_an_upload(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        read_uri_url: str,
    ):
        """The upload's five attempts make five lookups, not five each."""
        orchestrator(read_uri_lookups=0)
        httpx_mock.add_response(
            url=read_uri_url,
            status_code=503,
            headers={"Retry-After": "0"},
            is_reusable=True,
        )

        with self.open(service) as file:
            with pytest.raises(EnrichedException):
                service.request(
                    "POST", "/du_/api/digitization/start", files={"File": file}
                )

        assert len(httpx_mock.get_requests(url=read_uri_url)) == 5

    def test_an_upload_retries_a_dropped_download_with_the_whole_file(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A platform upload, as `sdk.documents` makes, sends the file again."""

        class ResetAfterFirstChunk(httpx.SyncByteStream):
            def __init__(self, content: bytes):
                self.content = content

            def __iter__(self):
                yield self.content[:1000]
                raise httpx.ReadError("connection reset")

        monkeypatch.setattr(BaseService.request.retry, "wait", wait_none())  # type: ignore[attr-defined]
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL,
            headers={**self.ETAG, "Content-Length": str(len(self.CONTENT))},
            stream=ResetAfterFirstChunk(self.CONTENT),
        )
        httpx_mock.add_response(
            url=self.BLOB_URL, headers=self.ETAG, content=self.CONTENT
        )
        upload_url = f"{base_url}{org}{tenant}/du_/api/digitization/start"
        httpx_mock.add_response(url=upload_url, method="POST", is_reusable=True)

        with self.open(service) as file:
            service.request("POST", "/du_/api/digitization/start", files={"File": file})

        upload = httpx_mock.get_requests(url=upload_url)[-1]
        body = upload.read()
        assert int(upload.headers["content-length"]) == len(body)
        assert self.CONTENT in body
        assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 2

    def test_a_download_that_ends_before_the_end_of_the_file_raises(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        """A storage can send less of the file than the range asked for."""
        orchestrator()
        start, size = 70_000, len(self.CONTENT)
        httpx_mock.add_response(
            url=self.BLOB_URL,
            match_headers={"Range": f"bytes={start}-"},
            status_code=206,
            headers={
                **self.ETAG,
                "Content-Range": f"bytes {start}-{start + 999}/{size}",
            },
            content=self.CONTENT[start : start + 1000],
        )

        with self.open(service) as file:
            file.seek(start)
            with pytest.raises(BucketFileReadError, match="before the end of the file"):
                file.read()

    def test_without_an_etag_a_rewind_downloads_the_whole_file_again(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        """A download from the start has the whole file, so it can't mix versions."""
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL, content=self.CONTENT, is_reusable=True
        )

        with self.open(service) as file:
            assert file.read() == self.CONTENT
            file.seek(0)
            assert file.read() == self.CONTENT

        assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 2

    def test_without_an_etag_the_file_is_not_downloaded_again_from_the_middle(
        self, httpx_mock: HTTPXMock, service: BucketsService, orchestrator
    ):
        """Bytes of two versions of the same size can't be told apart."""
        orchestrator(read_uri_lookups=2)
        start, size = 70_000, len(self.CONTENT)
        httpx_mock.add_response(url=self.BLOB_URL, content=self.CONTENT)
        httpx_mock.add_response(
            url=self.BLOB_URL,
            match_headers={"Range": f"bytes={start}-"},
            status_code=206,
            headers={"Content-Range": f"bytes {start}-{size - 1}/{size}"},
            content=self.CONTENT[start:],
        )

        with self.open(service) as file:
            assert file.read() == self.CONTENT
            file.seek(start)
            with pytest.raises(BucketFileChangedError) as error:
                file.read()

        assert not error.value.verified
        assert "ETag" in str(error.value)

    @pytest.mark.parametrize(
        "replacement",
        [
            pytest.param(CONTENT + b"%" * 10, id="larger"),
            pytest.param(CONTENT[:-10], id="shorter"),
        ],
    )
    def test_without_an_etag_or_size_a_replacement_of_another_length_fails(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        replacement: bytes,
    ):
        """The length is checked as the download is read: neither cut nor short."""
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL, stream=IteratorStream([self.CONTENT])
        )
        httpx_mock.add_response(url=self.BLOB_URL, stream=IteratorStream([replacement]))

        with self.open(service) as file:
            assert file.read() == self.CONTENT
            file.seek(0)
            with pytest.raises(BucketFileChangedError) as error:
                file.read()

        assert error.value.verified

    def test_an_upload_retries_a_dropped_download_without_a_version_or_size(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        orchestrator,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A storage that streams with no ETag or size still gets the retry."""

        class ResetAfterFirstChunk(httpx.SyncByteStream):
            def __init__(self, content: bytes):
                self.content = content

            def __iter__(self):
                yield self.content[:1000]
                raise httpx.ReadError("connection reset")

        monkeypatch.setattr(BaseService.request.retry, "wait", wait_none())  # type: ignore[attr-defined]
        orchestrator(read_uri_lookups=2)
        httpx_mock.add_response(
            url=self.BLOB_URL, stream=ResetAfterFirstChunk(self.CONTENT)
        )
        httpx_mock.add_response(
            url=self.BLOB_URL, stream=IteratorStream([self.CONTENT])
        )
        upload_url = f"{base_url}{org}{tenant}/du_/api/digitization/start"
        httpx_mock.add_response(url=upload_url, method="POST", is_reusable=True)

        with self.open(service) as file:
            service.request("POST", "/du_/api/digitization/start", files={"File": file})

        upload = httpx_mock.get_requests(url=upload_url)[-1]
        assert upload.headers["transfer-encoding"] == "chunked"  # no size to send
        assert self.CONTENT in upload.read()
        assert len(httpx_mock.get_requests(url=self.BLOB_URL)) == 2


class TestBucketUploads:
    @pytest.fixture
    def upload_responses(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
    ) -> str:
        upload_url = "https://test-storage.com/test-file.bin"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='bucket-key')",
            json={
                "value": [
                    {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                ]
            },
            is_reusable=True,
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetWriteUri?path=test-file.bin&contentType=application/octet-stream",
            json={
                "Uri": upload_url,
                "Headers": {"Keys": [], "Values": []},
                "RequiresAuth": False,
            },
            is_reusable=True,
        )
        httpx_mock.add_response(
            url=upload_url,
            method="PUT",
            status_code=201,
            is_reusable=True,
        )
        return upload_url

    async def test_uploads_stream_source_files_with_content_length(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        upload_responses: str,
        tmp_path: Path,
    ) -> None:
        content = b"0123456789abcdef" * 9000
        source_file = tmp_path / "test-file.bin"
        source_file.write_bytes(content)

        service.upload(
            key="bucket-key",
            blob_file_path="test-file.bin",
            source_path=str(source_file),
        )
        await service.upload_async(
            key="bucket-key",
            blob_file_path="test-file.bin",
            source_path=str(source_file),
        )

        puts = [
            request
            for request in httpx_mock.get_requests(url=upload_responses)
            if request.method == "PUT"
        ]
        assert len(puts) == 2
        for put in puts:
            assert "transfer-encoding" not in put.headers
            assert put.headers["content-length"] == str(len(content))
            assert put.content == content

    async def test_upload_spans_redact_content_and_source_path(
        self,
        httpx_mock: HTTPXMock,
        recorded_spans: InMemorySpanExporter,
        service: BucketsService,
        upload_responses: str,
        tmp_path: Path,
    ) -> None:
        content = b"\x00\xff" * 4096
        source_file = tmp_path / "secret-draft.bin"
        source_file.write_bytes(content)
        source_file = source_file.rename(tmp_path / "test-file.bin")

        service.upload(
            key="bucket-key", blob_file_path="test-file.bin", content=content
        )
        await service.upload_async(
            key="bucket-key", blob_file_path="test-file.bin", content=content
        )
        service.upload(
            key="bucket-key",
            blob_file_path="test-file.bin",
            source_path=str(source_file),
        )
        await service.upload_async(
            key="bucket-key",
            blob_file_path="test-file.bin",
            source_path=str(source_file),
        )

        spans = [
            span
            for span in recorded_spans.get_finished_spans()
            if span.name == "buckets_upload"
        ]
        assert len(spans) == 4
        source_paths = []
        for span in spans:
            assert span.attributes is not None
            raw_input = str(span.attributes["input.value"])
            assert len(raw_input) < 1024
            assert "\\u0000" not in raw_input
            inputs = json.loads(raw_input)
            assert inputs["content"] == "<Redacted Binary Content>"
            source_paths.append(inputs["source_path"])
        assert source_paths.count(f"<File at {source_file}>") == 2
        assert source_paths.count("<File at None>") == 2

    @pytest.mark.parametrize("source", ["content", "file"])
    @pytest.mark.parametrize("status_code", [403, 503])
    async def test_upload_raises_when_the_blob_rejects_it(
        self,
        httpx_mock: HTTPXMock,
        service: BucketsService,
        base_url: str,
        org: str,
        tenant: str,
        tmp_path: Path,
        source: str,
        status_code: int,
    ) -> None:
        signed_url = "https://test-storage.com/test-file.bin?sv=2024&sig=SECRETSIG"
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets/UiPath.Server.Configuration.OData.GetByKey(identifier='bucket-key')",
            json={
                "value": [
                    {"Id": 123, "Name": "test-bucket", "Identifier": "bucket-key"}
                ]
            },
            is_reusable=True,
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Buckets(123)/UiPath.Server.Configuration.OData.GetWriteUri?path=test-file.bin&contentType=application/octet-stream",
            json={
                "Uri": signed_url,
                "Headers": {"Keys": [], "Values": []},
                "RequiresAuth": False,
            },
            is_reusable=True,
        )
        httpx_mock.add_response(
            url=signed_url,
            method="PUT",
            status_code=status_code,
            is_reusable=True,
        )
        arguments: dict[str, Any] = {"content": b"draft"}
        if source == "file":
            source_file = tmp_path / "test-file.bin"
            source_file.write_bytes(b"draft")
            arguments = {"source_path": str(source_file)}

        with pytest.raises(httpx.HTTPStatusError) as sync_raised:
            service.upload(
                key="bucket-key", blob_file_path="test-file.bin", **arguments
            )
        with pytest.raises(httpx.HTTPStatusError) as async_raised:
            await service.upload_async(
                key="bucket-key", blob_file_path="test-file.bin", **arguments
            )

        for raised in (sync_raised, async_raised):
            assert str(status_code) in str(raised.value)
            assert "SECRETSIG" not in str(raised.value)
