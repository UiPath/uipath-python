import json
import threading
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.constants import HEADER_FOLDER_KEY, HEADER_USER_AGENT
from uipath.platform.errors import (
    DocumentsProblem,
    EnrichedException,
    FolderNotFoundException,
    OperationFailedException,
    OperationNotCompleteException,
    SummarizationNotEnabledError,
    SummarizationTimeoutError,
)
from uipath.platform.orchestrator import FolderService
from uipath.platform.summarization import (
    SummarizationRun,
    SummarizationService,
    Summary,
    SummaryFormat,
)

FOLDER_KEY = "61eb0159-86d3-48b7-96ca-3dc76724777f"
RUN_ID = "5d7e1a90-3c4b-4f2e-8a61-0b9c2d4e6f13"
ATTACHMENT_ID = "c2f4a6b8-1d3e-4f50-9a7b-8c6d4e2f0a1b"
DOCUMENT_ID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
VERSION = "api-version=1.0"

MARKDOWN_RESULT = {
    "MimeType": "text/markdown",
    "Summary": "Invoice INV-2041 bills Northwind Traders [1] for 1,250.00 EUR [2].",
    "Citations": [
        {
            "Marker": 1,
            "Path": None,
            "Attribution": [
                {
                    "Page": 2,
                    "Box": {"X": 1, "Y": 2, "Width": 3, "Height": 4},
                    "Text": "Northwind Traders",
                    "TextOffset": 10,
                    "TextLength": 17,
                },
                {
                    "Page": 1,
                    "Box": None,
                    "Text": None,
                    "TextOffset": None,
                    "TextLength": None,
                },
            ],
        },
        {"Marker": 2, "Path": None, "Attribution": [{"Page": 1}]},
    ],
}

JSON_RESULT = {
    "MimeType": "application/json",
    "Summary": {"vendorName": "Northwind Traders", "invoiceTotal": 1250},
    "Citations": [
        {"Marker": None, "Path": "/vendorName", "Attribution": [{"Page": 1}]},
        {"Marker": None, "Path": "/invoiceTotal", "Attribution": [{"Page": 3}]},
    ],
}


@pytest.fixture
def api(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/documents_"


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: pytest.MonkeyPatch,
) -> SummarizationService:
    monkeypatch.delenv("UIPATH_FOLDER_KEY", raising=False)
    monkeypatch.delenv("UIPATH_FOLDER_PATH", raising=False)
    return SummarizationService(
        config=config,
        execution_context=execution_context,
        folders_service=FolderService(
            config=config, execution_context=execution_context
        ),
        polling_interval=0,
    )


def _run(status: str, **extra: object) -> dict[str, Any]:
    return {
        "RunId": RUN_ID,
        "Capability": "Summarize",
        "Status": status,
        "Engine": None,
        "Result": None,
        "Digitization": None,
        "RunUrl": f"https://test.uipath.com/org/tenant/documents_/runs/{RUN_ID}?{VERSION}",
        "Error": None,
        "CreatedAt": "2026-12-14T10:00:00+00:00",
        "CompletedAt": None,
        **extra,
    }


def _problem(status: int, code: str, retry: str, **extra: object) -> dict[str, Any]:
    return {
        "Type": f"https://docs.uipath.com/documents/errors/{code}",
        "Title": "Problem",
        "Status": status,
        "Code": code,
        "Retry": retry,
        **extra,
    }


def _summarize_url(api: str) -> str:
    return f"{api}/summarize?{VERSION}"


def _run_url(api: str) -> str:
    return f"{api}/runs/{RUN_ID}?{VERSION}"


def _add_finished_run(httpx_mock: HTTPXMock, api: str, result: dict[str, Any]) -> None:
    httpx_mock.add_response(
        url=_run_url(api),
        json=_run("Succeeded", Result=result, CompletedAt="2026-12-14T10:01:00+00:00"),
    )


class TestStart:
    def test_starts_a_run_on_an_attachment(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )

        run = service.start(
            prompt="Who billed whom, and the total due.",
            attachment_id=uuid.UUID(ATTACHMENT_ID),
            folder_key=FOLDER_KEY,
        )

        assert isinstance(run, SummarizationRun)
        assert run.run_id == RUN_ID
        assert run.status == "Queued"
        assert run.capability == "Summarize"
        assert run.attachment_id == ATTACHMENT_ID
        assert run.document_id is None
        assert not run.is_finished

        request = httpx_mock.get_request()
        assert request is not None
        assert request.method == "POST"
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert request.headers[HEADER_USER_AGENT].startswith("UiPath.Python.Sdk/")
        assert json.loads(request.content) == {
            "Document": {"AttachmentId": ATTACHMENT_ID},
            "Config": {
                "Prompt": "Who billed whom, and the total due.",
                "Format": "Markdown",
            },
        }

    def test_sends_a_document_id_json_schema_and_pages(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )
        schema = {"type": "object", "properties": {"vendorName": {"type": "string"}}}

        run = service.start(
            prompt="Report the vendor.",
            document_id=DOCUMENT_ID,
            output_format=SummaryFormat.JSON,
            output_schema=json.dumps(schema),
            page_range="1-3",
            folder_key=FOLDER_KEY,
        )

        assert run.document_id == DOCUMENT_ID
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {
            "Document": {"DocumentId": DOCUMENT_ID, "PageRange": "1-3"},
            "Config": {
                "Prompt": "Report the vendor.",
                "Format": "Json",
                "OutputSchema": schema,
            },
        }

    def test_uploads_a_local_file_first(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        api: str,
        tmp_path: Path,
    ) -> None:
        document = tmp_path / "invoice.pdf"
        document.write_bytes(b"%PDF-1.4")
        httpx_mock.add_response(
            url=f"{api}/upload?{VERSION}",
            status_code=201,
            json={
                "DocumentId": DOCUMENT_ID,
                "Size": 8,
                "CreatedAt": "2026-12-14T10:00:00+00:00",
                "ExpiresAt": "2026-12-15T10:00:00+00:00",
            },
        )
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )

        run = service.start(
            prompt="Summarize it.", source_path=str(document), folder_key=FOLDER_KEY
        )

        assert run.document_id == DOCUMENT_ID
        upload, start = httpx_mock.get_requests()
        assert upload.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert upload.headers["Content-Type"].startswith("multipart/form-data")
        assert b'name="file"; filename="invoice.pdf"' in upload.content
        assert b"Content-Type: application/pdf" in upload.content
        assert b"%PDF-1.4" in upload.content
        assert json.loads(start.content)["Document"] == {"DocumentId": DOCUMENT_ID}

    def test_resolves_a_folder_path_to_its_key(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        api: str,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=Finance&skip=0&take=20",
            json={"PageItems": [{"Key": FOLDER_KEY, "FullyQualifiedName": "Finance"}]},
        )
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )

        service.start(
            prompt="Summarize it.", attachment_id=ATTACHMENT_ID, folder_path="Finance"
        )

        start = httpx_mock.get_requests()[-1]
        assert start.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    @pytest.mark.parametrize(
        "arguments, message",
        [
            ({}, "exactly one of source_path, document_id, or attachment_id"),
            (
                {"source_path": "a.pdf", "attachment_id": ATTACHMENT_ID},
                "exactly one of",
            ),
            (
                {"document_id": DOCUMENT_ID, "attachment_id": ATTACHMENT_ID},
                "exactly one of",
            ),
            (
                {"attachment_id": ATTACHMENT_ID, "output_schema": "{}"},
                "needs output_format=SummaryFormat.JSON",
            ),
            (
                {
                    "attachment_id": ATTACHMENT_ID,
                    "output_format": SummaryFormat.JSON,
                    "output_schema": "{not json",
                },
                "not valid JSON",
            ),
            (
                {
                    "attachment_id": ATTACHMENT_ID,
                    "output_format": SummaryFormat.JSON,
                    "output_schema": "[]",
                },
                "must be a JSON object",
            ),
        ],
    )
    def test_refuses_an_invalid_run_before_any_call(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        arguments: dict[str, Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.start(prompt="Summarize it.", folder_key=FOLDER_KEY, **arguments)
        assert httpx_mock.get_requests() == []

    def test_runs_in_the_personal_workspace_without_a_folder(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )

        service.start(prompt="Summarize it.", attachment_id=ATTACHMENT_ID)

        request = httpx_mock.get_request()
        assert request is not None
        assert HEADER_FOLDER_KEY not in request.headers

    def test_refuses_a_folder_path_that_names_no_folder(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            service._folders_service, "retrieve_key", lambda folder_path: None
        )

        with pytest.raises(FolderNotFoundException, match="Folder Missing not found"):
            service.start(
                prompt="Summarize it.",
                attachment_id=ATTACHMENT_ID,
                folder_path="Missing",
            )
        assert httpx_mock.get_requests() == []

    def test_refuses_both_a_folder_key_and_a_folder_path(
        self, httpx_mock: HTTPXMock, service: SummarizationService
    ) -> None:
        with pytest.raises(ValueError, match="folder_key or folder_path, not both"):
            service.start(
                prompt="Summarize it.",
                attachment_id=ATTACHMENT_ID,
                folder_key=FOLDER_KEY,
                folder_path="Finance",
            )
        with pytest.raises(ValueError, match="folder_key or folder_path, not both"):
            service.retrieve(RUN_ID, folder_key=FOLDER_KEY, folder_path="Finance")
        assert httpx_mock.get_requests() == []

    def test_does_not_resend_the_start_after_a_read_timeout(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_exception(
            httpx.ReadTimeout("The read operation timed out"), url=_summarize_url(api)
        )

        with pytest.raises(httpx.ReadTimeout):
            service.start(prompt="Summarize it.", attachment_id=ATTACHMENT_ID)
        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.parametrize("status", [502, 503, 504, 524])
    def test_does_not_resend_the_start_after_a_gateway_error(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        api: str,
        status: int,
    ) -> None:
        httpx_mock.add_response(url=_summarize_url(api), status_code=status)

        with pytest.raises(EnrichedException) as exc_info:
            service.start(prompt="Summarize it.", attachment_id=ATTACHMENT_ID)
        assert exc_info.value.status_code == status
        assert len(httpx_mock.get_requests()) == 1

    async def test_does_not_resend_the_async_start_after_a_read_timeout(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_exception(
            httpx.ReadTimeout("The read operation timed out"), url=_summarize_url(api)
        )

        with pytest.raises(httpx.ReadTimeout):
            await service.start_async(
                prompt="Summarize it.", attachment_id=ATTACHMENT_ID
            )
        assert len(httpx_mock.get_requests()) == 1

    def test_still_retries_a_start_the_api_refused_before_taking_it(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        api: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _seconds: None)
        url = _summarize_url(api)
        httpx_mock.add_exception(httpx.ConnectError("connection reset"), url=url)
        httpx_mock.add_response(url=url, status_code=429, headers={"retry-after": "0"})
        httpx_mock.add_response(url=url, json=_run("Queued"))

        run = service.start(prompt="Summarize it.", attachment_id=ATTACHMENT_ID)

        assert run.run_id == RUN_ID
        assert len(httpx_mock.get_requests()) == 3

    def test_uses_the_folder_from_the_environment(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        api: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", FOLDER_KEY)
        service = SummarizationService(
            config=config,
            execution_context=execution_context,
            folders_service=FolderService(
                config=config, execution_context=execution_context
            ),
        )
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )

        service.start(prompt="Summarize it.", attachment_id=ATTACHMENT_ID)

        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_reports_summarize_turned_off(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api),
            status_code=403,
            json=_problem(
                403,
                "capability-disabled-for-tenant",
                "Never",
                Detail="Summarization is not enabled.",
            ),
        )

        with pytest.raises(SummarizationNotEnabledError, match="turned off") as raised:
            service.start(
                prompt="Summarize it.",
                attachment_id=ATTACHMENT_ID,
                folder_key=FOLDER_KEY,
            )
        assert "Summarization is not enabled." in str(raised.value)
        assert isinstance(raised.value.__cause__, EnrichedException)

    async def test_start_async_reports_summarize_turned_off(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api),
            status_code=403,
            json=_problem(403, "capability-disabled-for-tenant", "Never"),
        )

        with pytest.raises(SummarizationNotEnabledError):
            await service.start_async(
                prompt="Summarize it.",
                attachment_id=ATTACHMENT_ID,
                folder_key=FOLDER_KEY,
            )

    def test_other_refusals_carry_the_problem(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api),
            status_code=400,
            json=_problem(
                400,
                "settings-invalid",
                "FixInput",
                Detail="'items' must be an object.",
                Pointer="/Config/OutputSchema/properties/lines/items",
            ),
        )

        with pytest.raises(EnrichedException) as raised:
            service.start(
                prompt="Summarize it.",
                attachment_id=ATTACHMENT_ID,
                output_format=SummaryFormat.JSON,
                output_schema={"type": "object"},
                folder_key=FOLDER_KEY,
            )

        problem = DocumentsProblem.from_exception(raised.value)
        assert problem is not None
        assert problem.code == "settings-invalid"
        assert problem.retry == "FixInput"
        assert problem.pointer == "/Config/OutputSchema/properties/lines/items"
        info = raised.value.error_info
        assert info is not None
        assert info.error_code == "settings-invalid"
        assert info.message == "'items' must be an object."

    def test_upload_returns_the_document(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        api: str,
        tmp_path: Path,
    ) -> None:
        document = tmp_path / "scan.tiff"
        document.write_bytes(b"II*\x00")
        httpx_mock.add_response(
            url=f"{api}/upload?{VERSION}",
            status_code=201,
            json={"DocumentId": DOCUMENT_ID, "Size": 4},
        )

        uploaded = service.upload(str(document), folder_key=FOLDER_KEY)

        assert uploaded.document_id == DOCUMENT_ID
        assert uploaded.size == 4

    async def test_upload_async_reads_the_file_off_the_event_loop(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        api: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        document = tmp_path / "scan.tiff"
        document.write_bytes(b"II*\x00")
        httpx_mock.add_response(
            url=f"{api}/upload?{VERSION}",
            status_code=201,
            json={"DocumentId": DOCUMENT_ID, "Size": 4},
        )
        read_bytes = Path.read_bytes
        reading_threads: list[int] = []

        def record_thread(path: Path) -> bytes:
            if path == document:
                reading_threads.append(threading.get_ident())
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", record_thread)

        uploaded = await service.upload_async(str(document), folder_key=FOLDER_KEY)

        assert uploaded.document_id == DOCUMENT_ID
        assert len(reading_threads) == 1
        assert reading_threads[0] != threading.get_ident()
        request = httpx_mock.get_request()
        assert request is not None
        assert b'name="file"; filename="scan.tiff"' in request.content
        assert b"II*\x00" in request.content


class TestRetrieveResult:
    def test_reads_a_markdown_summary_with_its_citations(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_finished_run(httpx_mock, api, MARKDOWN_RESULT)

        summary = service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

        assert isinstance(summary, Summary)
        assert summary.run_id == RUN_ID
        assert summary.status == "Succeeded"
        assert summary.mime_type == "text/markdown"
        assert summary.summary == MARKDOWN_RESULT["Summary"]
        assert [c.marker for c in summary.citations] == [1, 2]
        first = summary.citations[0]
        assert first.path is None
        assert first.pages == [1, 2]
        region = first.attribution[0]
        assert region.page == 2
        assert region.box is not None
        assert (region.box.x, region.box.width) == (1, 3)
        assert region.text == "Northwind Traders"
        assert (region.text_offset, region.text_length) == (10, 17)
        assert first.attribution[1].box is None

        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_reads_a_json_summary_cited_by_pointer(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_finished_run(httpx_mock, api, JSON_RESULT)

        summary = service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

        assert summary.summary == {
            "vendorName": "Northwind Traders",
            "invoiceTotal": 1250,
        }
        assert [(c.path, c.pages) for c in summary.citations] == [
            ("/vendorName", [1]),
            ("/invoiceTotal", [3]),
        ]
        assert all(c.marker is None for c in summary.citations)

    def test_a_running_run_is_not_complete(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(url=_run_url(api), json=_run("Running"))

        with pytest.raises(OperationNotCompleteException, match="Running"):
            service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

    def test_a_failed_run_raises_its_error(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_run_url(api),
            json=_run(
                "Failed",
                Error=_problem(
                    422,
                    "document-unreadable",
                    "Never",
                    Detail="The document has no pages.",
                ),
                CompletedAt="2026-12-14T10:01:00+00:00",
            ),
        )

        with pytest.raises(
            OperationFailedException,
            match="document-unreadable: The document has no pages.",
        ):
            service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

    def test_refuses_a_run_of_another_capability(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_run_url(api),
            json=_run("Succeeded", Capability="Digitize", Result={"PageCount": 1}),
        )

        with pytest.raises(ValueError, match="Digitize run"):
            service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

    def test_refuses_a_run_id_that_is_not_a_guid(
        self, httpx_mock: HTTPXMock, service: SummarizationService
    ) -> None:
        with pytest.raises(ValueError, match="Invalid run id"):
            service.retrieve("../upload", folder_key=FOLDER_KEY)
        assert httpx_mock.get_requests() == []

    def test_a_missing_run_carries_the_problem(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_run_url(api),
            status_code=404,
            json=_problem(404, "run-not-found", "Never"),
        )

        with pytest.raises(EnrichedException) as raised:
            service.retrieve(RUN_ID, folder_key=FOLDER_KEY)

        problem = DocumentsProblem.from_exception(raised.value)
        assert problem is not None
        assert problem.code == "run-not-found"


class TestWaitAndSummarize:
    def test_wait_polls_until_the_run_finishes(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_run_url(api), json=_run("Running"), headers={"Retry-After": "5"}
        )
        _add_finished_run(httpx_mock, api, MARKDOWN_RESULT)

        summary = service.wait(RUN_ID, folder_key=FOLDER_KEY)

        assert summary.status == "Succeeded"
        assert len(httpx_mock.get_requests()) == 2

    def test_wait_gives_up_with_the_run_id_to_resume(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(url=_run_url(api), json=_run("Running"))

        with pytest.raises(SummarizationTimeoutError) as raised:
            service.wait(RUN_ID, timeout=0, folder_key=FOLDER_KEY)

        assert raised.value.run_id == RUN_ID
        assert raised.value.status == "Running"
        assert isinstance(raised.value, TimeoutError)

    def test_summarize_starts_one_run_and_reads_its_summary(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )
        _add_finished_run(httpx_mock, api, JSON_RESULT)

        summary = service.summarize(
            prompt="Report the vendor.",
            attachment_id=ATTACHMENT_ID,
            output_format=SummaryFormat.JSON,
            folder_key=FOLDER_KEY,
        )

        assert summary.summary["vendorName"] == "Northwind Traders"
        starts = [r for r in httpx_mock.get_requests() if r.method == "POST"]
        assert len(starts) == 1

    async def test_summarize_async(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=_summarize_url(api), status_code=202, json=_run("Queued")
        )
        httpx_mock.add_response(url=_run_url(api), json=_run("Running"))
        _add_finished_run(httpx_mock, api, MARKDOWN_RESULT)

        summary = await service.summarize_async(
            prompt="Summarize it.", document_id=DOCUMENT_ID, folder_key=FOLDER_KEY
        )

        assert summary.summary == MARKDOWN_RESULT["Summary"]
        assert [c.marker for c in summary.citations] == [1, 2]

    async def test_wait_async_gives_up_with_the_run_id(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(url=_run_url(api), json=_run("Queued"))

        with pytest.raises(SummarizationTimeoutError) as raised:
            await service.wait_async(RUN_ID, timeout=0, folder_key=FOLDER_KEY)

        assert raised.value.run_id == RUN_ID

    def test_the_sdk_exposes_the_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from uipath.platform import UiPath

        sdk = UiPath(base_url="https://test.uipath.com/org/tenant", secret="secret")

        assert isinstance(sdk.summarization, SummarizationService)
