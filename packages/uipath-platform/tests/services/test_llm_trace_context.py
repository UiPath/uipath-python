"""Tests for build_trace_context_headers."""

import os
from unittest.mock import patch

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from uipath.platform.chat.llm_trace_context import build_trace_context_headers
from uipath.platform.constants import ENV_PROJECT_KEY


def _make_span():
    """Create a real OTEL span for testing."""
    provider = TracerProvider()
    tracer = provider.get_tracer("test")
    return tracer.start_span("test-span")


class TestTraceparentHeader:
    """x-uipath-traceparent-id is populated from config + span."""

    def test_traceparent_from_config_and_span(self) -> None:
        span = _make_span()
        ctx = span.get_span_context()
        # OTEL span id is 64-bit => 16 hex chars; traceparent carries the trailing flags
        # segment. The gateway's strict W3C parser requires exactly this shape.
        expected_span_id = format(ctx.span_id, "016x")
        config_trace = "abcdef1234567890abcdef1234567890"
        env = {"UIPATH_TRACE_ID": config_trace}
        with (
            patch.dict(os.environ, env),
            patch(
                "uipath.platform.chat.llm_trace_context.trace.get_current_span",
                return_value=span,
            ),
        ):
            headers = build_trace_context_headers()

        assert "x-uipath-traceparent-id" in headers
        value = headers["x-uipath-traceparent-id"]
        assert value == f"00-{config_trace}-{expected_span_id}-01"
        parts = value.split("-")
        assert len(parts) == 4
        assert parts[0] == "00"
        assert len(parts[1]) == 32
        assert len(parts[2]) == 16
        assert parts[3] == "01"

    def test_no_traceparent_without_config_trace_id(self) -> None:
        headers = build_trace_context_headers()
        assert "x-uipath-traceparent-id" not in headers

    def test_traceparent_strips_dashes_from_config_trace_id(self) -> None:
        span = _make_span()
        uuid_trace = "abcdef12-3456-7890-abcd-ef1234567890"
        env = {"UIPATH_TRACE_ID": uuid_trace}
        with (
            patch.dict(os.environ, env),
            patch(
                "uipath.platform.chat.llm_trace_context.trace.get_current_span",
                return_value=span,
            ),
        ):
            headers = build_trace_context_headers()

        value = headers["x-uipath-traceparent-id"]
        parts = value.split("-")
        assert parts[1] == "abcdef1234567890abcdef1234567890"

    def test_no_traceparent_with_invalid_span(self) -> None:
        ctx = SpanContext(
            trace_id=0,
            span_id=0,
            is_remote=False,
            trace_flags=TraceFlags(0),
        )
        span = NonRecordingSpan(ctx)
        env = {"UIPATH_TRACE_ID": "abcdef1234567890abcdef1234567890"}
        with (
            patch.dict(os.environ, env),
            patch(
                "uipath.platform.chat.llm_trace_context.trace.get_current_span",
                return_value=span,
            ),
        ):
            headers = build_trace_context_headers()

        assert "x-uipath-traceparent-id" not in headers


class TestBaggageHeader:
    """x-uipath-tracebaggage is populated from UiPathConfig."""

    def setup_method(self) -> None:
        from uipath.platform.common._span_utils import _read_config_id

        _read_config_id.cache_clear()

    def test_all_env_vars_present(self) -> None:
        env = {
            "UIPATH_FOLDER_KEY": "folder-abc",
            ENV_PROJECT_KEY: "agent-123",
            "UIPATH_PROCESS_UUID": "process-789",
            "UIPATH_JOB_KEY": "job-456",
        }
        with patch.dict(os.environ, env, clear=True):
            headers = build_trace_context_headers()

        baggage = headers["x-uipath-tracebaggage"]
        assert "folderKey=folder-abc" in baggage
        assert "agentId=agent-123" in baggage
        assert "processKey=process-789" in baggage
        assert "jobKey=job-456" in baggage

    def test_partial_env_vars(self) -> None:
        env = {"UIPATH_FOLDER_KEY": "folder-only"}
        with patch.dict(os.environ, env, clear=True):
            headers = build_trace_context_headers()

        baggage = headers["x-uipath-tracebaggage"]
        assert "folderKey=folder-only" in baggage

    def test_agent_id_from_reference_context_when_no_project_id(self) -> None:
        from uipath.platform.common._reference_context import (
            ReferenceContext,
            ReferenceContextAccessor,
        )

        agent = "11111111-1111-1111-1111-111111111111"
        ctx = (
            ReferenceContext()
            .add("process", "22222222-2222-2222-2222-222222222222")
            .add("agent", agent)
        )
        token = ReferenceContextAccessor.set(ctx)
        try:
            with patch.dict(os.environ, {}, clear=True):
                headers = build_trace_context_headers()
        finally:
            ReferenceContextAccessor.reset(token)

        assert f"agentId={agent}" in headers["x-uipath-tracebaggage"]

    def test_project_id_wins_over_reference_context(self) -> None:
        from uipath.platform.common._reference_context import (
            ReferenceContext,
            ReferenceContextAccessor,
        )

        ctx = ReferenceContext().add("agent", "11111111-1111-1111-1111-111111111111")
        token = ReferenceContextAccessor.set(ctx)
        try:
            with patch.dict(os.environ, {ENV_PROJECT_KEY: "real-agent-id"}, clear=True):
                headers = build_trace_context_headers()
        finally:
            ReferenceContextAccessor.reset(token)

        assert "agentId=real-agent-id" in headers["x-uipath-tracebaggage"]
        assert "11111111" not in headers["x-uipath-tracebaggage"]

    def test_agent_id_from_project_key_env(self) -> None:
        env = {ENV_PROJECT_KEY: "real-agent-id"}
        with patch.dict(os.environ, env, clear=True):
            headers = build_trace_context_headers()

        baggage = headers["x-uipath-tracebaggage"]
        assert "agentId=real-agent-id" in baggage

    def test_no_agent_id_without_env_vars(self) -> None:
        env = {"UIPATH_FOLDER_KEY": "f1"}
        with patch.dict(os.environ, env, clear=True):
            headers = build_trace_context_headers()

        baggage = headers["x-uipath-tracebaggage"]
        assert "agentId" not in baggage
        assert "folderKey=f1" in baggage

    def test_no_baggage_without_env_vars(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            headers = build_trace_context_headers()

        assert "x-uipath-tracebaggage" not in headers

    def test_baggage_comma_separated(self) -> None:
        env = {
            "UIPATH_FOLDER_KEY": "f1",
            ENV_PROJECT_KEY: "a1",
        }
        with patch.dict(os.environ, env, clear=True):
            headers = build_trace_context_headers()

        baggage = headers["x-uipath-tracebaggage"]
        parts = baggage.split(",")
        assert len(parts) == 2  # folderKey + agentId

    def test_extra_baggage_included(self) -> None:
        env = {"UIPATH_FOLDER_KEY": "f1"}
        with patch.dict(os.environ, env, clear=True):
            headers = build_trace_context_headers(extra_baggage=["source=agents"])

        baggage = headers["x-uipath-tracebaggage"]
        assert "source=agents" in baggage
        assert "folderKey=f1" in baggage

    def test_extra_baggage_only(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            headers = build_trace_context_headers(
                extra_baggage=["source=agents", "custom=value"]
            )

        baggage = headers["x-uipath-tracebaggage"]
        assert baggage == "source=agents,custom=value"


class TestBothHeaders:
    """With an active span and env vars, both headers are present."""

    def test_both_headers_present(self) -> None:
        span = _make_span()
        env = {
            "UIPATH_FOLDER_KEY": "folder-abc",
            "UIPATH_TRACE_ID": "abcdef1234567890abcdef1234567890",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch(
                "uipath.platform.chat.llm_trace_context.trace.get_current_span",
                return_value=span,
            ),
        ):
            headers = build_trace_context_headers()

        assert "x-uipath-traceparent-id" in headers
        assert headers["x-uipath-traceparent-id"].startswith(
            "00-abcdef1234567890abcdef1234567890-"
        )
        assert "x-uipath-tracebaggage" in headers
