import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.constants import HEADER_FOLDER_KEY, HEADER_USER_AGENT
from uipath.platform.errors import (
    OperationFailedException,
    OperationNotCompleteException,
    SummarizationNotEnabledError,
    SummarizationTimeoutError,
)
from uipath.platform.orchestrator import AttachmentsService, FolderService
from uipath.platform.summarization import (
    SummarizationRun,
    SummarizationService,
    Summary,
    SummaryFormat,
)

FOLDER_KEY = "61eb0159-86d3-48b7-96ca-3dc76724777f"
RUN_ID = "5d7e1a90-3c4b-4f2e-8a61-0b9c2d4e6f13"
ATTACHMENT_ID = "c2f4a6b8-1d3e-4f50-9a7b-8c6d4e2f0a1b"
SIGNED_URI = "https://storage.example.net/runs/output.json?sig=read-only"

MARKDOWN_OUTPUT = {
    "output": "Invoice INV-2041 bills Northwind Traders [2] for 1,250.00 EUR [1].",
    "mimeType": "text/markdown",
    "attribution": {
        "2": {
            "sources": [
                {
                    "attachmentId": ATTACHMENT_ID,
                    "pageNumber": 2,
                    "pageWidth": 612,
                    "pageHeight": 792,
                    "references": [{"kind": "text", "box": [1, 2, 3, 4]}],
                },
                {"attachmentId": ATTACHMENT_ID, "pageNumber": 1},
            ]
        },
        "1": {"sources": [{"attachmentId": ATTACHMENT_ID, "pageNumber": 1}]},
        "not-a-citation": {"sources": []},
    },
}

JSON_OUTPUT = {
    "output": {"vendorName": "Northwind Traders", "invoiceTotal": 1250},
    "mimeType": "application/json",
    "attribution": {
        "/vendorName": {"sources": [{"pageNumber": 1}]},
        "/invoiceTotal": {"sources": [{"pageNumber": 3}]},
    },
}


@pytest.fixture
def ecs(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/ecs_/v2"


@pytest.fixture
def attachments_service(
    config: UiPathApiConfig, execution_context: UiPathExecutionContext
) -> AttachmentsService:
    return AttachmentsService(config=config, execution_context=execution_context)


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    attachments_service: AttachmentsService,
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
        attachments_service=attachments_service,
        polling_interval=0,
    )


def _run(status: str, **extra: object) -> dict[str, Any]:
    return {"runId": RUN_ID, "status": status, **extra}


def _add_finished_run(
    httpx_mock: HTTPXMock, ecs: str, output: dict[str, Any], *, proxied: bool = False
) -> None:
    httpx_mock.add_response(
        url=f"{ecs}/pipelineruns/{RUN_ID}",
        json=_run("Successful", completedDate="2026-12-08T10:00:00Z"),
    )
    read_uri = f"{ecs}/pipelineruns/{RUN_ID}/blob" if proxied else SIGNED_URI
    httpx_mock.add_response(
        url=f"{ecs}/pipelineruns/{RUN_ID}/getreaduri",
        json={"uri": read_uri, "isProxied": proxied},
    )
    httpx_mock.add_response(url=read_uri, json=output)


class TestStart:
    def test_starts_a_run_once_on_an_attachment(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(url=f"{ecs}/processors/runonce", json=_run("Queued"))

        run = service.start(
            prompt="Who billed whom, and the total due.",
            attachment_id=uuid.UUID(ATTACHMENT_ID),
            folder_key=FOLDER_KEY,
        )

        assert isinstance(run, SummarizationRun)
        assert run.run_id == RUN_ID
        assert run.status == "Queued"
        assert run.attachment_id == ATTACHMENT_ID
        assert not run.is_finished

        request = httpx_mock.get_request()
        assert request is not None
        assert request.method == "POST"
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert request.headers[HEADER_USER_AGENT].startswith("UiPath.Python.Sdk/")
        body = json.loads(request.content)
        assert body == {
            "processor": {
                "@odata.type": "#UiPath.Vdbs.Domain.Api.V20Models.SummarizationProcessorCreateRequest",
                "name": "uipath-python-sdk-summarize",
                "prompt": "Who billed whom, and the total due.",
                "strategy": "LayoutAwareSummarize",
                "outputFormat": "Markdown",
            },
            "attachmentReferences": [{"attachmentId": ATTACHMENT_ID}],
        }

    def test_sends_json_schema_variables_model_and_pages(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(url=f"{ecs}/processors/runonce", json=_run("Queued"))
        schema = {"type": "object", "properties": {"vendorName": {"type": "string"}}}

        service.start(
            prompt="Report the vendor for {{customer.name}}.",
            attachment_id=ATTACHMENT_ID,
            output_format=SummaryFormat.JSON,
            output_schema=schema,
            variables={"customer.name": "Contoso"},
            model="gpt-4.1",
            page_range="1-3",
            folder_key=FOLDER_KEY,
        )

        request = httpx_mock.get_request()
        assert request is not None
        body = json.loads(request.content)
        assert body["processor"]["outputFormat"] == "Json"
        assert json.loads(body["processor"]["outputSchema"]) == schema
        assert body["processor"]["modelOverride"] == "gpt-4.1"
        assert body["attachmentReferences"] == [
            {"attachmentId": ATTACHMENT_ID, "pageRange": "1-3"}
        ]
        assert body["variables"] == [{"name": "customer.name", "value": "Contoso"}]

    def test_uploads_a_local_file_as_an_attachment_first(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        attachments_service: AttachmentsService,
        ecs: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        document = tmp_path / "invoice.pdf"
        document.write_bytes(b"%PDF-1.4")
        uploads: list[dict[str, object]] = []

        def fake_upload(**kwargs: object) -> uuid.UUID:
            uploads.append(kwargs)
            return uuid.UUID(ATTACHMENT_ID)

        monkeypatch.setattr(attachments_service, "upload", fake_upload)
        httpx_mock.add_response(url=f"{ecs}/processors/runonce", json=_run("Queued"))

        run = service.start(
            prompt="Summarize it.", source_path=str(document), folder_key=FOLDER_KEY
        )

        assert uploads == [
            {
                "name": "invoice.pdf",
                "source_path": str(document),
                "folder_key": FOLDER_KEY,
            }
        ]
        assert run.attachment_id == ATTACHMENT_ID
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["attachmentReferences"] == [
            {"attachmentId": ATTACHMENT_ID}
        ]

    def test_resolves_a_folder_path_to_its_key(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        ecs: str,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/orchestrator_/api/FoldersNavigation/GetFoldersForCurrentUser?searchText=Finance&skip=0&take=20",
            json={"PageItems": [{"Key": FOLDER_KEY, "FullyQualifiedName": "Finance"}]},
        )
        httpx_mock.add_response(url=f"{ecs}/processors/runonce", json=_run("Queued"))

        service.start(
            prompt="Summarize it.", attachment_id=ATTACHMENT_ID, folder_path="Finance"
        )

        run_once = httpx_mock.get_requests()[-1]
        assert run_once.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    @pytest.mark.parametrize(
        "arguments, message",
        [
            ({}, "exactly one of source_path or attachment_id"),
            (
                {"source_path": "a.pdf", "attachment_id": ATTACHMENT_ID},
                "exactly one of source_path or attachment_id",
            ),
            (
                {"attachment_id": ATTACHMENT_ID, "output_schema": "{}"},
                "needs output_format=SummaryFormat.JSON",
            ),
            (
                {"attachment_id": ATTACHMENT_ID, "variables": {"1st": "x"}},
                "is not valid",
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

    def test_needs_a_folder(
        self, httpx_mock: HTTPXMock, service: SummarizationService
    ) -> None:
        with pytest.raises(ValueError, match="Orchestrator folder"):
            service.start(prompt="Summarize it.", attachment_id=ATTACHMENT_ID)
        assert httpx_mock.get_requests() == []

    def test_uses_the_folder_from_the_environment(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        attachments_service: AttachmentsService,
        ecs: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", FOLDER_KEY)
        service = SummarizationService(
            config=config,
            execution_context=execution_context,
            folders_service=FolderService(
                config=config, execution_context=execution_context
            ),
            attachments_service=attachments_service,
        )
        httpx_mock.add_response(url=f"{ecs}/processors/runonce", json=_run("Queued"))

        service.start(prompt="Summarize it.", attachment_id=ATTACHMENT_ID)

        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    @pytest.mark.parametrize(
        "status_code, content",
        [
            (400, b'{"errorCode":"Summarization_NotEnabled","message":"Not enabled"}'),
            (404, b""),
        ],
    )
    def test_reports_summarize_turned_off(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        ecs: str,
        status_code: int,
        content: bytes,
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce", status_code=status_code, content=content
        )

        with pytest.raises(SummarizationNotEnabledError, match="not turned on"):
            service.start(
                prompt="Summarize it.",
                attachment_id=ATTACHMENT_ID,
                folder_key=FOLDER_KEY,
            )

    async def test_start_async_reports_summarize_turned_off(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            status_code=400,
            json={"errorCode": "Summarization_NotEnabled"},
        )

        with pytest.raises(SummarizationNotEnabledError):
            await service.start_async(
                prompt="Summarize it.",
                attachment_id=ATTACHMENT_ID,
                folder_key=FOLDER_KEY,
            )


class TestRetrieveResult:
    def test_reads_a_markdown_summary_with_its_citations(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_finished_run(httpx_mock, ecs, MARKDOWN_OUTPUT)

        summary = service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

        assert isinstance(summary, Summary)
        assert summary.run_id == RUN_ID
        assert summary.status == "Successful"
        assert summary.mime_type == "text/markdown"
        assert summary.summary == MARKDOWN_OUTPUT["output"]
        assert [c.marker for c in summary.citations] == [1, 2]
        second = summary.citations[1]
        assert second.path is None
        assert second.pages == [1, 2]
        assert second.sources[0].attachment_id == ATTACHMENT_ID
        assert second.sources[0].page == 2
        assert second.sources[0].page_width == 612
        assert second.sources[0].references == [{"kind": "text", "box": [1, 2, 3, 4]}]

        download = httpx_mock.get_requests()[-1]
        assert str(download.url) == SIGNED_URI
        assert "Authorization" not in download.headers

    def test_reads_a_json_summary_cited_by_pointer(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_finished_run(httpx_mock, ecs, JSON_OUTPUT)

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

    def test_reads_a_proxied_output_with_the_callers_token(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_finished_run(httpx_mock, ecs, MARKDOWN_OUTPUT, proxied=True)

        service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

        download = httpx_mock.get_requests()[-1]
        assert download.headers["Authorization"] == "Bearer secret"

    def test_refuses_a_proxied_output_on_another_host(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}", json=_run("Successful")
        )
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}/getreaduri",
            json={"uri": "https://elsewhere.example.net/blob", "isProxied": True},
        )

        with pytest.raises(ValueError, match="another host"):
            service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

    def test_refuses_a_redirect_from_a_proxied_output(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}", json=_run("Successful")
        )
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}/getreaduri",
            json={"uri": f"{ecs}/pipelineruns/{RUN_ID}/blob", "isProxied": True},
        )
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}/blob",
            status_code=302,
            headers={"Location": "https://elsewhere.example.net/blob"},
        )

        with pytest.raises(ValueError, match="redirected"):
            service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

    def test_a_running_run_is_not_complete(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}", json=_run("Running")
        )

        with pytest.raises(OperationNotCompleteException, match="Running"):
            service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)

    def test_a_failed_run_raises_its_reason(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}",
            json=_run("Failed", failureReason="The document has no pages."),
        )

        with pytest.raises(OperationFailedException, match="no pages"):
            service.retrieve_result(RUN_ID, folder_key=FOLDER_KEY)


class TestWaitAndSummarize:
    def test_wait_polls_until_the_run_finishes(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}", json=_run("Running")
        )
        _add_finished_run(httpx_mock, ecs, MARKDOWN_OUTPUT)

        summary = service.wait(RUN_ID, folder_key=FOLDER_KEY)

        assert summary.status == "Successful"
        polls = [r for r in httpx_mock.get_requests() if r.url.path.endswith(RUN_ID)]
        assert len(polls) == 2

    def test_wait_gives_up_with_the_run_id_to_resume(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}", json=_run("Running")
        )

        with pytest.raises(SummarizationTimeoutError) as raised:
            service.wait(RUN_ID, timeout=0, folder_key=FOLDER_KEY)

        assert raised.value.run_id == RUN_ID
        assert raised.value.status == "Running"
        assert isinstance(raised.value, TimeoutError)

    def test_summarize_starts_one_run_and_reads_its_summary(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(url=f"{ecs}/processors/runonce", json=_run("Queued"))
        _add_finished_run(httpx_mock, ecs, JSON_OUTPUT)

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
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(url=f"{ecs}/processors/runonce", json=_run("Queued"))
        httpx_mock.add_response(
            url=f"{ecs}/pipelineruns/{RUN_ID}", json=_run("Running")
        )
        _add_finished_run(httpx_mock, ecs, MARKDOWN_OUTPUT)

        summary = await service.summarize_async(
            prompt="Summarize it.", attachment_id=ATTACHMENT_ID, folder_key=FOLDER_KEY
        )

        assert summary.summary == MARKDOWN_OUTPUT["output"]
        assert [c.marker for c in summary.citations] == [1, 2]

    async def test_wait_async_gives_up_with_the_run_id(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        httpx_mock.add_response(url=f"{ecs}/pipelineruns/{RUN_ID}", json=_run("Queued"))

        with pytest.raises(SummarizationTimeoutError) as raised:
            await service.wait_async(RUN_ID, timeout=0, folder_key=FOLDER_KEY)

        assert raised.value.run_id == RUN_ID

    def test_the_sdk_exposes_the_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from uipath.platform import UiPath

        sdk = UiPath(base_url="https://test.uipath.com/org/tenant", secret="secret")

        assert isinstance(sdk.summarization, SummarizationService)
