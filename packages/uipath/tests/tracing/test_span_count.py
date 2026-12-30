"""Every write of a job's span says how many spans the job has sent so far."""

import json
from typing import Any, Iterator

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from pytest_httpx import HTTPXMock

from uipath.core.tracing.types import UiPathTraceSettings
from uipath.tracing import LiveTrackingSpanProcessor, LlmOpsHttpExporter
from uipath.tracing._span_counter import span_counter

COUNT = "uipath.spanCount"
TRACE_ID = "6d85e05c-ec91-41e4-8f68-b4b0d3c5d4b4"


@pytest.fixture(autouse=True)
def job(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("UIPATH_URL", "https://test.uipath.com/org/tenant/")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("UIPATH_JOB_KEY", "11111111-1111-1111-1111-111111111111")
    monkeypatch.setenv("UIPATH_TRACE_ID", TRACE_ID)
    monkeypatch.setattr("uipath.tracing._otel_exporters.time.sleep", lambda _: None)
    span_counter.clear()
    yield
    span_counter.clear()


@pytest.fixture
def writes(httpx_mock: HTTPXMock) -> list[dict[str, Any]]:
    """The spans in the order the service got them; a span named ``lost`` always fails."""
    received: list[dict[str, Any]] = []

    def receive(request: httpx.Request) -> httpx.Response:
        spans = json.loads(request.content)
        if any(span["Name"] == "lost" for span in spans):
            return httpx.Response(503)
        received.extend(spans)
        return httpx.Response(200)

    httpx_mock.add_callback(receive, is_reusable=True, is_optional=True)
    return received


def _count(span: dict[str, Any]) -> int | None:
    return json.loads(span["Attributes"]).get(COUNT)


def _provider(
    settings: UiPathTraceSettings | None = None,
) -> tuple[TracerProvider, LiveTrackingSpanProcessor]:
    provider = TracerProvider()
    processor = LiveTrackingSpanProcessor(LlmOpsHttpExporter(), settings=settings)
    provider.add_span_processor(processor)
    return provider, processor


def _ended(writes: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return next(w for w in writes if w["Name"] == name and w["EndTime"])


def test_the_main_span_ends_with_the_number_of_all_spans(
    writes: list[dict[str, Any]],
) -> None:
    provider, processor = _provider()
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("main"):
        for i in range(30):
            with tracer.start_as_current_span(f"tool-{i}"):
                pass
    processor.shutdown()

    assert len(writes) == 62
    assert _count(_ended(writes, "main")) == 31


def test_a_span_that_is_never_accepted_is_still_counted(
    writes: list[dict[str, Any]],
) -> None:
    provider, processor = _provider()
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("main"):
        with tracer.start_as_current_span("lost"):
            pass
    processor.shutdown()

    assert {w["Name"] for w in writes} == {"main"}
    assert _count(_ended(writes, "main")) == 2


def test_a_child_shows_that_the_main_span_exists(writes: list[dict[str, Any]]) -> None:
    provider, processor = _provider()
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("lost"):
        with tracer.start_as_current_span("tool"):
            pass
    processor.shutdown()

    assert _count(_ended(writes, "tool")) == 2


def test_only_spans_that_are_sent_count(writes: list[dict[str, Any]]) -> None:
    provider, processor = _provider(
        UiPathTraceSettings(
            span_filter=lambda s: bool(s.attributes and s.attributes.get("mine"))
        )
    )
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("main", attributes={"mine": True}):
        with tracer.start_as_current_span("http"):
            pass
    processor.shutdown()

    assert _count(_ended(writes, "main")) == 1


def test_a_second_exporter_shares_the_count(writes: list[dict[str, Any]]) -> None:
    provider, processor = _provider()
    tracer = provider.get_tracer("test")
    direct = LlmOpsHttpExporter()
    with tracer.start_as_current_span("main") as main:
        with TracerProvider().get_tracer("other").start_as_current_span("direct") as d:
            direct.upsert_span(d)  # type: ignore[arg-type]
            direct.upsert_span(d)  # type: ignore[arg-type]
        direct.upsert_span(main)  # type: ignore[arg-type]
    processor.shutdown()

    assert _count(_ended(writes, "main")) == 2


def test_two_jobs_in_one_trace_have_their_own_count(
    writes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = LlmOpsHttpExporter()
    tracer = TracerProvider().get_tracer("test")
    for name, job_key in (("parent", "job-1"), ("sub-agent", "job-2")):
        monkeypatch.setenv("UIPATH_JOB_KEY", job_key)
        with tracer.start_as_current_span(name) as span:
            pass
        exporter.export([span])  # type: ignore[list-item]

    assert [_count(w) for w in writes] == [1, 1]


def test_a_run_outside_a_job_sends_no_count(
    writes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UIPATH_JOB_KEY")
    provider, processor = _provider()
    with provider.get_tracer("test").start_as_current_span("main"):
        pass
    processor.shutdown()

    assert [_count(w) for w in writes] == [None, None]


def test_the_next_job_of_the_process_starts_again(
    writes: list[dict[str, Any]],
) -> None:
    for _ in range(2):
        provider, processor = _provider()
        with provider.get_tracer("test").start_as_current_span("main"):
            pass
        processor.shutdown()

    assert [_count(w) for w in writes] == [1, 1, 1, 1]
