import asyncio
import io
import json
import logging
import os
import shutil
import threading
import traceback
import uuid
from typing import TYPE_CHECKING, Any, Generator, Tuple

import httpx
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.attachments import Attachment
from uipath.platform.attachments.attachments import AttachmentMode
from uipath.platform.constants import HEADER_USER_AGENT, TEMP_ATTACHMENTS_FOLDER
from uipath.platform.orchestrator._attachments_service import AttachmentsService

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: "MonkeyPatch",
) -> AttachmentsService:
    """Fixture that provides a configured AttachmentsService instance for testing.

    Args:
        config: The Config fixture with test configuration settings.
        execution_context: The UiPathExecutionContext fixture with test execution context.
        monkeypatch: PyTest MonkeyPatch fixture for environment modification.

    Returns:
        AttachmentsService: A configured instance of AttachmentsService.
    """
    monkeypatch.setenv("UIPATH_FOLDER_PATH", "test-folder-path")
    return AttachmentsService(config=config, execution_context=execution_context)


@pytest.fixture
def temp_file(tmp_path: Any) -> Generator[Tuple[str, str, str], None, None]:
    """Creates a temporary file for testing file uploads and downloads.

    Args:
        tmp_path: PyTest fixture providing a temporary directory.

    Returns:
        A tuple containing the file content, file name, and file path.
    """
    content = "Test content"
    name = f"test_file_{uuid.uuid4()}.txt"
    path = os.path.join(tmp_path, name)

    with open(path, "w") as f:
        f.write(content)

    yield content, name, path

    # Clean up the file after the test
    if os.path.exists(path):
        os.remove(path)


@pytest.fixture
def temp_attachments_dir(tmp_path: Any) -> Generator[str, None, None]:
    """Create a temporary directory for attachments and clean it up after the test.

    Args:
        tmp_path: Pytest's temporary directory fixture.

    Returns:
        The path to the temporary directory.
    """
    test_temp_dir = os.path.join(tmp_path, TEMP_ATTACHMENTS_FOLDER)
    os.makedirs(test_temp_dir, exist_ok=True)

    yield test_temp_dir

    # Clean up the directory after the test
    if os.path.exists(test_temp_dir):
        shutil.rmtree(test_temp_dir)


@pytest.fixture
def local_attachment_file(
    temp_attachments_dir: str,
) -> Generator[Tuple[uuid.UUID, str, str], None, None]:
    """Creates a local attachment file in the temporary attachments directory.

    Args:
        temp_attachments_dir: The temporary attachments directory.

    Returns:
        A tuple containing the attachment ID, file name, and file content.
    """
    attachment_id = uuid.uuid4()
    file_name = "test_local_file.txt"
    file_content = "Local test content"

    # Create the local file with the format {uuid}_{filename}
    file_path = os.path.join(temp_attachments_dir, f"{attachment_id}_{file_name}")
    with open(file_path, "w") as f:
        f.write(file_content)

    yield attachment_id, file_name, file_content

    # Cleanup is handled by temp_attachments_dir fixture


@pytest.fixture
def blob_uri_response() -> dict[str, Any]:
    """Provides a mock response for blob access requests.

    Returns:
        Dict[str, Any]: A mock API response with blob storage access details.
    """
    return {
        "Id": "12345678-1234-1234-1234-123456789012",
        "Name": "test_file.txt",
        "BlobFileAccess": {
            "Uri": "https://test-storage.com/test-container/test-blob",
            "Headers": {
                "Keys": ["x-ms-blob-type", "Content-Type"],
                "Values": ["BlockBlob", "application/octet-stream"],
            },
            "RequiresAuth": False,
        },
    }


class TestAttachmentsService:
    """Test suite for the AttachmentsService class."""

    def test_upload_with_file_path(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        temp_file: Tuple[str, str, str],
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test uploading an attachment from a file path.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            temp_file: Temporary file fixture tuple (content, name, path).
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        content, file_name, file_path = temp_file

        # Mock the create attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments",
            method="POST",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob upload
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="PUT",
            status_code=201,
        )

        # Act
        attachment_key = service.upload(
            name=file_name,
            source_path=file_path,
        )

        # Assert
        assert attachment_key == uuid.UUID(blob_uri_response["Id"])

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2

        # Check the first request to create the attachment
        create_request = requests[0]
        assert create_request is not None
        assert create_request.method == "POST"
        assert (
            create_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments"
        )
        assert json.loads(create_request.content) == {"Name": file_name}
        assert HEADER_USER_AGENT in create_request.headers
        assert create_request.headers[HEADER_USER_AGENT].startswith(
            f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.AttachmentsService.upload/{version}"
        )

        # Check the second request to upload the content
        upload_request = requests[1]
        assert upload_request is not None
        assert upload_request.method == "PUT"
        assert upload_request.url == blob_uri_response["BlobFileAccess"]["Uri"]
        assert "x-ms-blob-type" in upload_request.headers
        assert upload_request.headers["x-ms-blob-type"] == "BlockBlob"

    def test_upload_with_content(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test uploading an attachment with in-memory content.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        content = "Test content in memory"
        file_name = "text_content.txt"

        # Mock the create attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments",
            method="POST",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob upload
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="PUT",
            status_code=201,
        )

        # Act
        attachment_key = service.upload(
            name=file_name,
            content=content,
        )

        # Assert
        assert attachment_key == uuid.UUID(blob_uri_response["Id"])

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2

        # Check the first request to create the attachment
        create_request = requests[0]
        assert create_request is not None
        assert create_request.method == "POST"
        assert (
            create_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments"
        )
        assert json.loads(create_request.content) == {"Name": file_name}
        assert HEADER_USER_AGENT in create_request.headers

        # Check the second request to upload the content
        upload_request = requests[1]
        assert upload_request is not None
        assert upload_request.method == "PUT"
        assert upload_request.url == blob_uri_response["BlobFileAccess"]["Uri"]
        assert "x-ms-blob-type" in upload_request.headers
        assert upload_request.headers["x-ms-blob-type"] == "BlockBlob"
        assert upload_request.content == content.encode("utf-8")

    def test_upload_validation_errors(
        self,
        service: AttachmentsService,
    ) -> None:
        """Test validation errors when uploading attachments.

        Args:
            service: AttachmentsService fixture.
        """
        # Test missing both content and source_path
        with pytest.raises(ValueError, match="Content or source_path is required"):
            service.upload(name="test.txt")  # type: ignore

        # Test providing both content and source_path
        with pytest.raises(
            ValueError, match="Content and source_path are mutually exclusive"
        ):
            service.upload(
                name="test.txt", content="test content", source_path="/path/to/file.txt"
            )  # type: ignore

    @pytest.mark.asyncio
    async def test_upload_async_with_content(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test asynchronously uploading an attachment with in-memory content.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        content = "Test content in memory"
        file_name = "text_content.txt"

        # Mock the create attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments",
            method="POST",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob upload
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="PUT",
            status_code=201,
        )

        # Act
        attachment_key = await service.upload_async(
            name=file_name,
            content=content,
        )

        # Assert
        assert attachment_key == uuid.UUID(blob_uri_response["Id"])

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2
        assert requests is not None
        # Check the first request to create the attachment
        create_request = requests[0]
        assert create_request is not None
        assert create_request.method == "POST"
        assert create_request is not None
        assert (
            create_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments"
        )
        assert HEADER_USER_AGENT in create_request.headers

    def test_download(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        tmp_path: Any,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test downloading an attachment.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            tmp_path: Temporary directory fixture.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
        destination_path = os.path.join(tmp_path, "downloaded_file.txt")
        file_content = b"Downloaded file content"
        expected_name = blob_uri_response["Name"]

        # Mock the get attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="GET",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob download
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="GET",
            status_code=200,
            content=file_content,
        )

        # Act
        result = service.download(
            key=attachment_key,
            destination_path=destination_path,
        )

        # Assert
        assert result == expected_name
        assert os.path.exists(destination_path)
        with open(destination_path, "rb") as f:
            assert f.read() == file_content

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2
        assert requests is not None
        # Check the first request to get the attachment metadata
        get_request = requests[0]
        assert get_request is not None
        assert get_request.method == "GET"
        assert get_request is not None
        assert (
            get_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})"
        )
        assert HEADER_USER_AGENT in get_request.headers

        # Check the second request to download the content
        download_request = requests[1]
        assert download_request is not None
        assert download_request.method == "GET"
        assert download_request is not None

    def test_the_signature_stays_out_of_the_httpx_log(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        tmp_path: Any,
        blob_uri_response: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """httpx logs every request URL at INFO, query string included."""
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
        signed_url = "https://test-storage.com/test-container/test-blob?sig=SECRET"
        blob_uri_response["BlobFileAccess"]["Uri"] = signed_url
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            json=blob_uri_response,
        )
        httpx_mock.add_response(url=signed_url, content=b"content")

        with caplog.at_level(logging.INFO, logger="httpx"):
            service.download(
                key=attachment_key,
                destination_path=os.path.join(tmp_path, "downloaded_file.txt"),
            )

        lines = [r.getMessage() for r in caplog.records if r.name == "httpx"]
        assert any(
            "GET https://test-storage.com/test-container/test-blob " in line
            for line in lines
        )
        assert "SECRET" not in "\n".join(lines)

    @pytest.mark.asyncio
    async def test_download_async(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        tmp_path: Any,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test asynchronously downloading an attachment.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            tmp_path: Temporary directory fixture.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
        destination_path = os.path.join(tmp_path, "downloaded_file_async.txt")
        file_content = b"Downloaded file content async"
        expected_name = blob_uri_response["Name"]

        # Mock the get attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="GET",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob download
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="GET",
            status_code=200,
            content=file_content,
        )

        # Act
        result = await service.download_async(
            key=attachment_key,
            destination_path=destination_path,
        )

        # Assert
        assert result == expected_name
        assert os.path.exists(destination_path)
        with open(destination_path, "rb") as f:
            assert f.read() == file_content

    def test_delete(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test deleting an attachment.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
        """
        # Arrange
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")

        # Mock the delete attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="DELETE",
            status_code=204,
        )

        # Act
        service.delete(key=attachment_key)

        # Verify the request
        request = httpx_mock.get_request()
        assert request is not None
        assert request.method == "DELETE"
        assert request is not None
        assert (
            request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})"
        )
        assert HEADER_USER_AGENT in request.headers
        assert request.headers[HEADER_USER_AGENT].startswith(
            f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.AttachmentsService.delete/{version}"
        )

    @pytest.mark.asyncio
    async def test_delete_async(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
    ) -> None:
        """Test asynchronously deleting an attachment.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
        """
        # Arrange
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")

        # Mock the delete attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="DELETE",
            status_code=204,
        )

        # Act
        await service.delete_async(key=attachment_key)

        # Verify the request
        request = httpx_mock.get_request()
        assert request is not None
        assert request.method == "DELETE"
        assert request is not None
        assert (
            request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})"
        )
        assert HEADER_USER_AGENT in request.headers
        assert request.headers[HEADER_USER_AGENT].startswith(
            f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.AttachmentsService.delete_async/{version}"
        )

    def test_download_local_fallback(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        tmp_path: Any,
        temp_attachments_dir: str,
        local_attachment_file: Tuple[uuid.UUID, str, str],
    ) -> None:
        """Test downloading an attachment with local fallback.

        This test verifies the fallback mechanism when an attachment is not found in UiPath
        but exists in the local temporary storage.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            tmp_path: Temporary directory fixture.
            temp_attachments_dir: Fixture for temporary attachments directory.
            local_attachment_file: Fixture providing an attachment file in the temporary directory.
        """
        # Arrange
        attachment_id, file_name, file_content = local_attachment_file
        destination_path = os.path.join(tmp_path, "downloaded_file.txt")

        # Replace the temp_dir in the service to use our test directory
        service._temp_dir = temp_attachments_dir

        # Mock the 404 response for UiPath attachment
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_id})",
            method="GET",
            status_code=404,
            json={"error": "Attachment not found"},
        )

        # Act
        result = service.download(
            key=attachment_id,
            destination_path=destination_path,
        )

        # Assert
        assert result == file_name
        assert os.path.exists(destination_path)

        with open(destination_path, "r") as f:
            assert f.read() == file_content

    @pytest.mark.asyncio
    async def test_download_async_local_fallback(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        tmp_path: Any,
        temp_attachments_dir: str,
        local_attachment_file: Tuple[uuid.UUID, str, str],
    ) -> None:
        """Test asynchronously downloading an attachment with local fallback.

        This test verifies the fallback mechanism when an attachment is not found in UiPath
        but exists in the local temporary storage, using the async method.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            tmp_path: Temporary directory fixture.
            temp_attachments_dir: Fixture for temporary attachments directory.
            local_attachment_file: Fixture providing an attachment file in the temporary directory.
        """
        # Arrange
        attachment_id, file_name, file_content = local_attachment_file
        destination_path = os.path.join(tmp_path, "downloaded_file_async.txt")

        # Replace the temp_dir in the service to use our test directory
        service._temp_dir = temp_attachments_dir

        # Mock the 404 response for UiPath attachment
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_id})",
            method="GET",
            status_code=404,
            json={"error": "Attachment not found"},
        )

        # Act
        result = await service.download_async(
            key=attachment_id,
            destination_path=destination_path,
        )

        # Assert
        assert result == file_name
        assert os.path.exists(destination_path)

        with open(destination_path, "r") as f:
            assert f.read() == file_content

    def test_delete_local_fallback(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        temp_attachments_dir: str,
        local_attachment_file: Tuple[uuid.UUID, str, str],
    ) -> None:
        """Test deleting an attachment with local fallback.

        This test verifies the fallback mechanism when an attachment is not found in UiPath
        but exists in the local temporary storage.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            temp_attachments_dir: Fixture for temporary attachments directory.
            local_attachment_file: Fixture providing an attachment file in the temporary directory.
        """
        # Arrange
        attachment_id, file_name, _ = local_attachment_file

        # Replace the temp_dir in the service to use our test directory
        service._temp_dir = temp_attachments_dir

        # Verify the file exists before deletion
        expected_path = os.path.join(
            temp_attachments_dir, f"{attachment_id}_{file_name}"
        )
        assert os.path.exists(expected_path)

        # Mock the 404 response for UiPath attachment
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_id})",
            method="DELETE",
            status_code=404,
            json={"error": "Attachment not found"},
        )

        # Act
        service.delete(key=attachment_id)

        # Assert - verify the file was deleted
        assert not os.path.exists(expected_path)

    @pytest.mark.asyncio
    async def test_delete_async_local_fallback(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        temp_attachments_dir: str,
        local_attachment_file: Tuple[uuid.UUID, str, str],
    ) -> None:
        """Test asynchronously deleting an attachment with local fallback.

        This test verifies the fallback mechanism when an attachment is not found in UiPath
        but exists in the local temporary storage, using the async method.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            temp_attachments_dir: Fixture for temporary attachments directory.
            local_attachment_file: Fixture providing an attachment file in the temporary directory.
        """
        # Arrange
        attachment_id, file_name, _ = local_attachment_file

        # Replace the temp_dir in the service to use our test directory
        service._temp_dir = temp_attachments_dir

        # Verify the file exists before deletion
        expected_path = os.path.join(
            temp_attachments_dir, f"{attachment_id}_{file_name}"
        )
        assert os.path.exists(expected_path)

        # Mock the 404 response for UiPath attachment
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_id})",
            method="DELETE",
            status_code=404,
            json={"error": "Attachment not found"},
        )

        # Act
        await service.delete_async(key=attachment_id)

        # Assert - verify the file was deleted
        assert not os.path.exists(expected_path)

    def test_delete_not_found_throws_exception(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Test that deleting a non-existent attachment throws an exception.

        This test verifies that when an attachment is not found in UiPath
        and not found locally, an exception is raised.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
        """
        # Arrange
        attachment_id = uuid.uuid4()

        # Set a non-existent temp dir to ensure no local files are found
        service._temp_dir = "non_existent_dir"

        # Mock the 404 response for UiPath attachment
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_id})",
            method="DELETE",
            status_code=404,
            json={"error": "Attachment not found"},
        )

        # Act & Assert
        with pytest.raises(
            Exception,
            match=f"Attachment with key {attachment_id} not found in UiPath or local storage",
        ):
            service.delete(key=attachment_id)

    @pytest.mark.asyncio
    async def test_delete_async_not_found_throws_exception(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """Test that asynchronously deleting a non-existent attachment throws an exception.

        This test verifies that when an attachment is not found in UiPath
        and not found locally, an exception is raised when using the async method.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
        """
        # Arrange
        attachment_id = uuid.uuid4()

        # Set a non-existent temp dir to ensure no local files are found
        service._temp_dir = "non_existent_dir"

        # Mock the 404 response for UiPath attachment
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_id})",
            method="DELETE",
            status_code=404,
            json={"error": "Attachment not found"},
        )

        # Act & Assert
        with pytest.raises(
            Exception,
            match=f"Attachment with key {attachment_id} not found in UiPath or local storage",
        ):
            await service.delete_async(key=attachment_id)

    def test_open_read_mode(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test opening an attachment in READ mode.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
        file_content = b"Test file content for reading"
        attachment = Attachment(  # type: ignore[call-arg]
            ID=attachment_key,
            FullName="test_file.txt",
            MimeType="text/plain",
        )

        # Mock the get attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="GET",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob download
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="GET",
            status_code=200,
            content=file_content,
        )

        # Act & Assert
        with service.open(attachment=attachment, mode=AttachmentMode.READ) as (
            resource,
            response,
        ):
            assert resource.id == uuid.UUID(blob_uri_response["Id"])
            assert response.status_code == 200
            content = response.read()
            assert content == file_content

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2

        # Check the first request to get the attachment metadata
        get_request = requests[0]
        assert get_request is not None
        assert get_request.method == "GET"
        assert (
            get_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})"
        )
        assert HEADER_USER_AGENT in get_request.headers

        # Check the second request to stream the content
        stream_request = requests[1]
        assert stream_request is not None
        assert stream_request.method == "GET"
        assert stream_request.url == blob_uri_response["BlobFileAccess"]["Uri"]

    @pytest.mark.parametrize("mode", ["sync", "async"])
    async def test_a_failed_open_keeps_the_signature_out_of_the_error(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        blob_uri_response: dict[str, Any],
        mode: str,
    ) -> None:
        """httpx's own status error names the URL, query string included."""
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
        signed_url = "https://test-storage.com/test-container/test-blob?sig=SECRET"
        blob_uri_response["BlobFileAccess"]["Uri"] = signed_url
        attachment = Attachment(  # type: ignore[call-arg]
            ID=attachment_key, FullName="test_file.txt", MimeType="text/plain"
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            json=blob_uri_response,
        )
        httpx_mock.add_response(url=signed_url, status_code=403)

        with pytest.raises(Exception, match="Attachment access failed") as error:
            if mode == "async":
                async with service.open_async(
                    attachment=attachment, mode=AttachmentMode.READ
                ) as (_, response):
                    response.raise_for_status()
            else:
                with service.open(attachment=attachment, mode=AttachmentMode.READ) as (
                    _,
                    response,
                ):
                    response.raise_for_status()

        assert "403" in str(error.value)
        assert "https://test-storage.com/test-container/test-blob" in str(error.value)
        # The cause keeps the status and response for callers, without the URL.
        cause = error.value.__cause__
        assert isinstance(cause, httpx.HTTPStatusError)
        assert cause.response.status_code == 403
        assert "SECRET" not in str(cause.request.url)
        # The whole chain, as a traceback prints it.
        assert "SECRET" not in "".join(traceback.format_exception(error.value))

    def test_an_unrelated_error_inside_open_keeps_its_cause(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Only the blob stream's own status error is rebuilt."""
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
        attachment = Attachment(  # type: ignore[call-arg]
            ID=attachment_key, FullName="test_file.txt", MimeType="text/plain"
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            json=blob_uri_response,
        )
        httpx_mock.add_response(url=blob_uri_response["BlobFileAccess"]["Uri"])
        other = httpx.Response(
            404, request=httpx.Request("GET", "https://api.example.com/other")
        )

        with pytest.raises(Exception, match="Attachment access failed") as error:
            with service.open(attachment=attachment, mode=AttachmentMode.READ):
                other.raise_for_status()

        assert error.value.__cause__ is not None
        assert "https://api.example.com/other" in str(error.value)

    def test_open_write_mode(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test opening an attachment in WRITE mode.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        file_name = "test_write_file.txt"
        file_content = b"Content to write"
        attachment = Attachment(  # type: ignore[call-arg]
            ID=uuid.uuid4(),
            FullName=file_name,
            MimeType="text/plain",
        )

        # Mock the create attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments",
            method="POST",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob upload
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="PUT",
            status_code=201,
        )

        # Act & Assert
        with service.open(
            attachment=attachment, mode=AttachmentMode.WRITE, content=file_content
        ) as (resource, response):
            assert resource.id == uuid.UUID(blob_uri_response["Id"])
            assert response.status_code == 201

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2

        # Check the first request to create the attachment
        create_request = requests[0]
        assert create_request is not None
        assert create_request.method == "POST"
        assert (
            create_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments"
        )
        assert json.loads(create_request.content) == {"Name": file_name}
        assert HEADER_USER_AGENT in create_request.headers

        # Check the second request to upload the content
        upload_request = requests[1]
        assert upload_request is not None
        assert upload_request.method == "PUT"
        assert upload_request.url == blob_uri_response["BlobFileAccess"]["Uri"]

    @pytest.mark.asyncio
    async def test_open_async_read_mode(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test asynchronously opening an attachment in READ mode.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
        file_content = b"Test file content for async reading"
        attachment = Attachment(  # type: ignore[call-arg]
            ID=attachment_key,
            FullName="test_file_async.txt",
            MimeType="text/plain",
        )

        # Mock the get attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="GET",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob download
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="GET",
            status_code=200,
            content=file_content,
        )

        # Act & Assert
        async with service.open_async(
            attachment=attachment, mode=AttachmentMode.READ
        ) as (resource, response):
            assert resource.id == uuid.UUID(blob_uri_response["Id"])
            assert response.status_code == 200
            content = await response.aread()
            assert content == file_content

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2

        # Check the first request to get the attachment metadata
        get_request = requests[0]
        assert get_request is not None
        assert get_request.method == "GET"
        assert (
            get_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})"
        )
        assert HEADER_USER_AGENT in get_request.headers

        # Check the second request to stream the content
        stream_request = requests[1]
        assert stream_request is not None
        assert stream_request.method == "GET"
        assert stream_request.url == blob_uri_response["BlobFileAccess"]["Uri"]

    @pytest.mark.asyncio
    async def test_open_async_write_mode(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        base_url: str,
        org: str,
        tenant: str,
        version: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        """Test asynchronously opening an attachment in WRITE mode.

        Args:
            httpx_mock: HTTPXMock fixture for mocking HTTP requests.
            service: AttachmentsService fixture.
            base_url: Base URL fixture for the API endpoint.
            org: Organization fixture for the API path.
            tenant: Tenant fixture for the API path.
            version: Version fixture for the user agent header.
            blob_uri_response: Mock response fixture for blob operations.
        """
        # Arrange
        file_name = "test_write_file_async.txt"
        file_content = b"Content to write async"
        attachment = Attachment(  # type: ignore[call-arg]
            ID=uuid.uuid4(),
            FullName=file_name,
            MimeType="text/plain",
        )

        # Mock the create attachment endpoint
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments",
            method="POST",
            status_code=200,
            json=blob_uri_response,
        )

        # Mock the blob upload
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="PUT",
            status_code=201,
        )

        # Act & Assert
        async with service.open_async(
            attachment=attachment, mode=AttachmentMode.WRITE, content=file_content
        ) as (resource, response):
            assert resource.id == uuid.UUID(blob_uri_response["Id"])
            assert response.status_code == 201

        # Verify the requests
        requests = httpx_mock.get_requests()
        assert requests is not None
        assert len(requests) == 2

        # Check the first request to create the attachment
        create_request = requests[0]
        assert create_request is not None
        assert create_request.method == "POST"
        assert (
            create_request.url
            == f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments"
        )
        assert json.loads(create_request.content) == {"Name": file_name}
        assert HEADER_USER_AGENT in create_request.headers

        # Check the second request to upload the content
        upload_request = requests[1]
        assert upload_request is not None
        assert upload_request.method == "PUT"
        assert upload_request.url == blob_uri_response["BlobFileAccess"]["Uri"]


def test_attachments_service_conforms_to_attachments_protocol(
    service: AttachmentsService,
) -> None:
    """AttachmentsService must satisfy AttachmentsProtocol (workspace hydration).

    The static annotation makes mypy verify the upload_async overloads line up;
    the isinstance check covers the runtime_checkable contract.
    """
    from uipath.core.workspace import AttachmentsProtocol

    conforming: AttachmentsProtocol = service
    assert isinstance(conforming, AttachmentsProtocol)


class TestBlobTransfers:
    @pytest.fixture
    def attachment_api(self, base_url: str, org: str, tenant: str) -> str:
        return f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments"

    @pytest.mark.parametrize("source", ["content", "file"])
    async def test_upload_raises_when_the_blob_rejects_it(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
        tmp_path: Any,
        source: str,
    ) -> None:
        source_file = tmp_path / "draft.md"
        source_file.write_text("draft")
        arguments: dict[str, Any] = (
            {"content": "draft"}
            if source == "content"
            else {"source_path": str(source_file)}
        )
        for _ in range(2):
            httpx_mock.add_response(
                url=attachment_api, method="POST", json=blob_uri_response
            )
            httpx_mock.add_response(
                url=blob_uri_response["BlobFileAccess"]["Uri"],
                method="PUT",
                status_code=403,
            )

        with pytest.raises(Exception, match="403"):
            service.upload(name="draft.md", **arguments)
        with pytest.raises(Exception, match="403"):
            await service.upload_async(name="draft.md", **arguments)

    @pytest.mark.parametrize("source", ["content", "file"])
    async def test_upload_async_lets_other_tasks_run_during_the_blob_put(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
        tmp_path: Any,
        source: str,
    ) -> None:
        source_file = tmp_path / "draft.md"
        source_file.write_text("draft")
        arguments: dict[str, Any] = (
            {"content": "draft"}
            if source == "content"
            else {"source_path": str(source_file)}
        )
        other_task_ran = asyncio.Event()

        async def slow_put(request: Any) -> Any:
            await asyncio.wait_for(other_task_ran.wait(), 5)
            return httpx.Response(201)

        httpx_mock.add_response(
            url=attachment_api, method="POST", json=blob_uri_response
        )
        httpx_mock.add_callback(
            slow_put, url=blob_uri_response["BlobFileAccess"]["Uri"], method="PUT"
        )

        upload = asyncio.create_task(service.upload_async(name="draft.md", **arguments))
        await asyncio.sleep(0)
        other_task_ran.set()

        assert await upload == uuid.UUID(blob_uri_response["Id"])

    async def test_download_raises_without_writing_the_error_body(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
        tmp_path: Any,
    ) -> None:
        key = uuid.UUID(blob_uri_response["Id"])
        for _ in range(2):
            httpx_mock.add_response(
                url=f"{attachment_api}({key})", method="GET", json=blob_uri_response
            )
            httpx_mock.add_response(
                url=blob_uri_response["BlobFileAccess"]["Uri"],
                method="GET",
                status_code=403,
                content=b"<Error>AuthorizationFailure</Error>",
            )
        sync_destination = tmp_path / "sync.md"
        async_destination = tmp_path / "async.md"

        with pytest.raises(Exception) as sync_raised:
            service.download(key=key, destination_path=str(sync_destination))
        with pytest.raises(Exception) as async_raised:
            await service.download_async(
                key=key, destination_path=str(async_destination)
            )

        assert "403" in str(sync_raised.value.__cause__)
        assert "403" in str(async_raised.value.__cause__)
        assert not sync_destination.exists()
        assert not async_destination.exists()

    async def test_upload_and_download_accept_null_blob_headers(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
        tmp_path: Any,
    ) -> None:
        key = uuid.UUID(blob_uri_response["Id"])
        blob_uri = blob_uri_response["BlobFileAccess"]["Uri"]
        blob_uri_response["BlobFileAccess"]["Headers"] = {"Keys": None, "Values": None}
        for _ in range(2):
            httpx_mock.add_response(
                url=attachment_api, method="POST", json=blob_uri_response
            )
            httpx_mock.add_response(url=blob_uri, method="PUT", status_code=201)
            httpx_mock.add_response(
                url=f"{attachment_api}({key})", method="GET", json=blob_uri_response
            )
            httpx_mock.add_response(url=blob_uri, method="GET", content=b"body")

        assert service.upload(name="a.txt", content="body") == key
        assert await service.upload_async(name="a.txt", content="body") == key
        service.download(key=key, destination_path=str(tmp_path / "sync.txt"))
        await service.download_async(
            key=key, destination_path=str(tmp_path / "async.txt")
        )

        assert (tmp_path / "sync.txt").read_bytes() == b"body"
        assert (tmp_path / "async.txt").read_bytes() == b"body"

    async def test_a_failed_upload_does_not_reveal_the_blob_signature(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        signed = (
            "https://acct.blob.core.windows.net/c/draft.md?sv=2024&sp=cw&sig=SECRETSIG"
        )
        blob_uri_response["BlobFileAccess"]["Uri"] = signed
        for _ in range(2):
            httpx_mock.add_response(
                url=attachment_api, method="POST", json=blob_uri_response
            )
            httpx_mock.add_response(url=signed, method="PUT", status_code=503)

        with pytest.raises(Exception) as sync_raised:
            service.upload(name="draft.md", content="draft")
        with pytest.raises(Exception) as async_raised:
            await service.upload_async(name="draft.md", content="draft")

        for raised in (sync_raised, async_raised):
            assert "503" in str(raised.value)
            assert "SECRETSIG" not in str(raised.value)

    async def test_download_restores_a_blob_that_needs_auth(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
        tmp_path: Any,
    ) -> None:
        key = uuid.UUID(blob_uri_response["Id"])
        blob_uri_response["BlobFileAccess"]["RequiresAuth"] = True
        for _ in range(2):
            httpx_mock.add_response(
                url=f"{attachment_api}({key})", method="GET", json=blob_uri_response
            )
            httpx_mock.add_response(
                url=blob_uri_response["BlobFileAccess"]["Uri"],
                method="GET",
                content=b"draft",
            )

        service.download(key=key, destination_path=str(tmp_path / "sync.md"))
        await service.download_async(
            key=key, destination_path=str(tmp_path / "async.md")
        )

        assert (tmp_path / "sync.md").read_bytes() == b"draft"
        assert (tmp_path / "async.md").read_bytes() == b"draft"

    async def test_an_async_blob_uri_asks_the_jobs_host_off_the_event_loop(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        job_host: Any,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
    ) -> None:
        key = uuid.UUID(blob_uri_response["Id"])
        blob_uri_response["BlobFileAccess"]["RequiresAuth"] = True
        httpx_mock.add_response(
            url=f"{attachment_api}({key})", method="GET", json=blob_uri_response
        )

        info = await service.get_blob_file_access_uri_async(key=key)

        assert info.headers["Authorization"] == "Bearer host-token-2"
        assert len(job_host.asking_threads) == 2
        assert threading.get_ident() not in job_host.asking_threads

    async def test_a_failed_blob_transfer_does_not_restore_a_local_copy(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
        tmp_path: Any,
        temp_attachments_dir: str,
        local_attachment_file: Tuple[uuid.UUID, str, str],
    ) -> None:
        key, _, _ = local_attachment_file
        service._temp_dir = temp_attachments_dir
        blob_url = "https://acct.blob.core.windows.net/c/attachment-404-draft"
        blob_uri_response["BlobFileAccess"]["Uri"] = blob_url
        for _ in range(2):
            httpx_mock.add_response(
                url=f"{attachment_api}({key})", method="GET", json=blob_uri_response
            )
            httpx_mock.add_response(url=blob_url, method="GET", status_code=503)
        sync_destination = tmp_path / "sync.md"
        async_destination = tmp_path / "async.md"

        with pytest.raises(Exception) as sync_raised:
            service.download(key=key, destination_path=str(sync_destination))
        with pytest.raises(Exception) as async_raised:
            await service.download_async(
                key=key, destination_path=str(async_destination)
            )

        assert "503" in str(sync_raised.value.__cause__)
        assert "503" in str(async_raised.value.__cause__)
        assert not sync_destination.exists()
        assert not async_destination.exists()

    async def test_a_failed_delete_does_not_remove_the_local_copy(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        temp_attachments_dir: str,
    ) -> None:
        key = uuid.UUID("40404040-4040-4040-4040-404040404040")
        local_copy = os.path.join(temp_attachments_dir, f"{key}_draft.md")
        with open(local_copy, "w") as file:
            file.write("draft")
        service._temp_dir = temp_attachments_dir
        for _ in range(2):
            httpx_mock.add_response(
                url=f"{attachment_api}({key})", method="DELETE", status_code=400
            )

        with pytest.raises(Exception) as sync_raised:
            service.delete(key=key)
        with pytest.raises(Exception) as async_raised:
            await service.delete_async(key=key)

        assert "400" in str(sync_raised.value.__cause__)
        assert "400" in str(async_raised.value.__cause__)
        assert os.path.exists(local_copy)

    async def test_upload_async_reads_the_source_file_off_the_event_loop(
        self,
        httpx_mock: HTTPXMock,
        service: AttachmentsService,
        attachment_api: str,
        blob_uri_response: dict[str, Any],
        tmp_path: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source_file = tmp_path / "draft.md"
        source_file.write_bytes(b"draft")
        opened_on: list[threading.Thread] = []
        real_open = io.open

        def recording_open(file: Any, *args: Any, **kwargs: Any) -> Any:
            if str(file) == str(source_file):
                opened_on.append(threading.current_thread())
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr(io, "open", recording_open)
        httpx_mock.add_response(
            url=attachment_api, method="POST", json=blob_uri_response
        )
        httpx_mock.add_response(
            url=blob_uri_response["BlobFileAccess"]["Uri"],
            method="PUT",
            status_code=201,
        )

        await service.upload_async(name="draft.md", source_path=str(source_file))

        assert opened_on
        assert threading.current_thread() not in opened_on
        assert httpx_mock.get_requests()[-1].content == b"draft"


@pytest.mark.parametrize(
    ("requires_auth", "expected_auth"),
    [(False, None), (True, "Bearer {secret}")],
)
async def test_blob_file_access_info_has_the_download_headers(
    httpx_mock: HTTPXMock,
    service: AttachmentsService,
    base_url: str,
    org: str,
    tenant: str,
    secret: str,
    blob_uri_response: dict[str, Any],
    requires_auth: bool,
    expected_auth: str | None,
) -> None:
    attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
    blob_uri_response["BlobFileAccess"]["RequiresAuth"] = requires_auth
    for _ in range(2):
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="GET",
            json=blob_uri_response,
        )

    infos = [
        service.get_blob_file_access_uri(key=attachment_key),
        await service.get_blob_file_access_uri_async(key=attachment_key),
    ]

    for info in infos:
        assert info.uri == blob_uri_response["BlobFileAccess"]["Uri"]
        assert info.headers["x-ms-blob-type"] == "BlockBlob"
        assert info.headers.get("Authorization") == (
            expected_auth.format(secret=secret) if expected_auth else None
        )


async def test_blob_file_access_spans_do_not_expose_the_auth_headers(
    httpx_mock: HTTPXMock,
    recorded_spans: InMemorySpanExporter,
    service: AttachmentsService,
    base_url: str,
    org: str,
    tenant: str,
    secret: str,
    blob_uri_response: dict[str, Any],
) -> None:
    attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
    blob_uri_response["BlobFileAccess"]["RequiresAuth"] = True
    for _ in range(2):
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
            method="GET",
            json=blob_uri_response,
        )

    service.get_blob_file_access_uri(key=attachment_key)
    await service.get_blob_file_access_uri_async(key=attachment_key)

    spans = [
        span
        for span in recorded_spans.get_finished_spans()
        if span.name == "attachments_get_blob_uri"
    ]
    assert len(spans) == 2
    for span in spans:
        assert span.attributes is not None
        output = span.attributes["output.value"]
        assert isinstance(output, str)
        assert secret not in output
        assert json.loads(output) == {
            "redacted": "Output data not logged for privacy/security"
        }


async def test_blob_file_access_info_without_headers(
    httpx_mock: HTTPXMock,
    service: AttachmentsService,
    base_url: str,
    org: str,
    tenant: str,
) -> None:
    attachment_key = uuid.UUID("12345678-1234-1234-1234-123456789012")
    httpx_mock.add_response(
        url=f"{base_url}{org}{tenant}/orchestrator_/odata/Attachments({attachment_key})",
        method="GET",
        json={
            "Name": "scan.pdf",
            "BlobFileAccess": {"Uri": "https://orchestrator.example/offload"},
        },
    )

    info = await service.get_blob_file_access_uri_async(key=attachment_key)

    assert info.headers == {}
