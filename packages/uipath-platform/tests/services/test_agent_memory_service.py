"""Unit tests for the notes and run history methods of MemoryService."""

import inspect
import json
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.errors import EnrichedException
from uipath.platform.memory import MemoryService
from uipath.platform.orchestrator._folder_service import FolderService

TRACE_ID = "8ee7804296b83c3028271ef212ce0360"
SPAN_ID = "892515ad9c39ec8d"


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: pytest.MonkeyPatch,
) -> MemoryService:
    monkeypatch.setenv("UIPATH_FOLDER_KEY", "test-folder-key")
    return MemoryService(
        config=config,
        execution_context=execution_context,
        folders_service=FolderService(
            config=config, execution_context=execution_context
        ),
    )


@pytest.fixture
def api(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/llmopstenant_/api"


@pytest.fixture(params=["", "_async"], ids=["sync", "async"])
def call(request: pytest.FixtureRequest, service: MemoryService) -> Any:
    """Call a method by name, in its sync or its async form."""

    async def _call(name: str, *args: Any, **kwargs: Any) -> Any:
        result = getattr(service, name + request.param)(*args, **kwargs)
        return await result if inspect.isawaitable(result) else result

    return _call


class TestNotes:
    async def test_search_sends_query_and_folder(
        self, httpx_mock: HTTPXMock, call: Any, api: str
    ) -> None:
        httpx_mock.add_response(
            method="POST",
            url=f"{api}/AgentMemoryNotes/search",
            json={
                "hits": [
                    {
                        "key": "refund-limits",
                        "title": "Refund limits",
                        "description": "Who can approve a refund",
                        "snippet": "Above 500 a manager approves",
                        "updatedAt": "2026-12-21T00:00:00+00:00",
                    }
                ],
                "partial": True,
            },
        )

        result = await call("search_notes", "refund", top=3)

        request = httpx_mock.get_requests()[0]
        assert json.loads(request.content) == {"query": "refund", "top": 3}
        assert request.headers["x-uipath-folderkey"] == "test-folder-key"
        assert result.partial is True
        assert result.hits[0].key == "refund-limits"
        assert result.hits[0].snippet == "Above 500 a manager approves"
        assert result.hits[0].updated_at == "2026-12-21T00:00:00+00:00"

    async def test_search_without_query_lists_notes(
        self, httpx_mock: HTTPXMock, call: Any, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/AgentMemoryNotes/search",
            json={"hits": [{"key": "a", "title": "A"}], "partial": False},
        )

        result = await call("search_notes")

        assert json.loads(httpx_mock.get_requests()[0].content) == {"top": 10}
        assert result.hits[0].description == ""
        assert result.hits[0].snippet is None

    async def test_retrieve_returns_body_and_sources(
        self, httpx_mock: HTTPXMock, call: Any, api: str
    ) -> None:
        httpx_mock.add_response(
            method="GET",
            url=f"{api}/AgentMemoryNotes/refund-limits",
            json={
                "key": "refund-limits",
                "title": "Refund limits",
                "description": "Who can approve a refund",
                "body": "Above 500 a manager approves.",
                "sources": [{"folderKey": "f1", "traceId": TRACE_ID}],
                "updatedAt": "2026-12-21T00:00:00+00:00",
            },
        )

        note = await call("retrieve_note", "refund-limits", folder_key="other-folder")

        request = httpx_mock.get_requests()[0]
        assert request.headers["x-uipath-folderkey"] == "other-folder"
        assert note.body == "Above 500 a manager approves."
        assert note.sources[0].trace_id == TRACE_ID

    async def test_retrieve_escapes_the_key(
        self, httpx_mock: HTTPXMock, call: Any, api: str
    ) -> None:
        httpx_mock.add_response(json={"key": "x", "title": "X"})

        await call("retrieve_note", "../Memory?a=b")

        path = httpx_mock.get_requests()[0].url.raw_path.decode()
        assert path.endswith("/api/AgentMemoryNotes/..%2FMemory%3Fa%3Db")

    async def test_missing_note_raises(
        self, httpx_mock: HTTPXMock, call: Any, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/AgentMemoryNotes/gone", status_code=404, json={"status": 404}
        )

        with pytest.raises(EnrichedException) as error:
            await call("retrieve_note", "gone")

        assert error.value.status_code == 404


class TestHistory:
    async def test_search_sends_window(
        self, httpx_mock: HTTPXMock, call: Any, api: str
    ) -> None:
        httpx_mock.add_response(
            method="POST",
            url=f"{api}/AgentMemoryHistory/search",
            json={
                "hits": [
                    {
                        "traceId": TRACE_ID,
                        "spanId": SPAN_ID,
                        "name": "Tool call",
                        "spanType": "toolCall",
                        "startTime": "2026-12-08T16:12:39Z",
                        "snippets": ["order 42 was refunded"],
                    }
                ]
            },
        )

        result = await call("search_history", '"order 42"', top=5, days=90)

        request = httpx_mock.get_requests()[0]
        assert json.loads(request.content) == {
            "query": '"order 42"',
            "top": 5,
            "days": 90,
        }
        assert request.headers["x-uipath-folderkey"] == "test-folder-key"
        hit = result.hits[0]
        assert (hit.trace_id, hit.span_id) == (TRACE_ID, SPAN_ID)
        assert hit.snippets == ["order 42 was refunded"]

    async def test_search_accepts_a_step_without_a_name(
        self, httpx_mock: HTTPXMock, call: Any
    ) -> None:
        hit: dict[str, Any] = {"traceId": TRACE_ID, "spanId": SPAN_ID, "name": None}
        httpx_mock.add_response(json={"hits": [hit]})

        result = await call("search_history", "order")

        assert result.hits[0].name is None

    @pytest.mark.parametrize(
        ("name", "args", "body"),
        [
            (
                "search_history",
                ["order"],
                {
                    "hits": [
                        {
                            "traceId": TRACE_ID,
                            "spanId": SPAN_ID,
                            "snippets": ["order 42 was refunded"],
                        }
                    ]
                },
            ),
            (
                "retrieve_history",
                [TRACE_ID, [SPAN_ID]],
                {
                    "Spans": [
                        {
                            "Id": SPAN_ID,
                            "TraceId": TRACE_ID,
                            "Attributes": "order 42 was refunded",
                        }
                    ]
                },
            ),
        ],
    )
    async def test_results_stay_out_of_the_trace(
        self,
        httpx_mock: HTTPXMock,
        call: Any,
        recorded_spans: InMemorySpanExporter,
        name: str,
        args: list[Any],
        body: dict[str, Any],
    ) -> None:
        """A recorded result would match the next search for the same words."""
        httpx_mock.add_response(json=body)

        result = await call(name, *args)

        assert "order 42 was refunded" in str(result)
        spans = recorded_spans.get_finished_spans()
        assert [span.name for span in spans] == [f"memory_{name}"]
        assert "order 42 was refunded" not in str(dict(spans[0].attributes or {}))

    @pytest.mark.parametrize("capitalized", [True, False])
    async def test_retrieve_accepts_either_key_casing(
        self, httpx_mock: HTTPXMock, call: Any, api: str, capitalized: bool
    ) -> None:
        span = {
            "id": SPAN_ID,
            "traceId": TRACE_ID,
            "parentId": None,
            "name": "Tool call",
            "startTime": "2026-12-08T16:12:39Z",
            "attributes": '{"output": "refunded"}',
            "folderKey": "test-folder-key",
        }
        body: dict[str, Any] = {"spans": [span]}
        if capitalized:
            body = {"Spans": [{k[0].upper() + k[1:]: v for k, v in span.items()}]}
        httpx_mock.add_response(
            method="POST",
            url=f"{api}/Traces/v3/spans/byIds?traceId={TRACE_ID}",
            json=body,
        )

        steps = await call("retrieve_history", TRACE_ID, [SPAN_ID])

        assert json.loads(httpx_mock.get_requests()[0].content) == [SPAN_ID]
        assert [step.span_id for step in steps] == [SPAN_ID]
        assert steps[0].attributes == '{"output": "refunded"}'

    async def test_retrieve_returns_nothing_for_unknown_step(
        self, httpx_mock: HTTPXMock, call: Any
    ) -> None:
        httpx_mock.add_response(json={"Spans": []})

        assert await call("retrieve_history", TRACE_ID, [SPAN_ID]) == []
