import json
import os
import unittest
from unittest.mock import MagicMock, patch

import httpx
import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult

from tests.conftest import (
    HOST_TOKEN,
    JOB_START,
    START_TOKEN,
    FakeClock,
    FakeJobTokenHost,
    jwt_token,
)
from uipath._utils._ssl_context import get_httpx_client_kwargs
from uipath.platform.common._span_utils import SpanSource, SpanStatus
from uipath.platform.constants import (
    HEADER_INTERNAL_ACCOUNT_ID,
    HEADER_INTERNAL_TENANT_ID,
)
from uipath.tracing._otel_exporters import LlmOpsHttpExporter


@pytest.fixture
def mock_env_vars():
    """Fixture to set and clean up environment variables for testing."""
    original_values = {}

    # Save original values
    for var in ["UIPATH_URL", "UIPATH_ACCESS_TOKEN"]:
        original_values[var] = os.environ.get(var)

    # Set test values
    os.environ["UIPATH_URL"] = "https://test.uipath.com/org/tenant/"
    os.environ["UIPATH_ACCESS_TOKEN"] = "test-token"

    yield

    # Restore original values
    for var, value in original_values.items():
        if value is None:
            if var in os.environ:
                del os.environ[var]
        else:
            os.environ[var] = value


@pytest.fixture
def mock_span():
    """Create a mock ReadableSpan for testing."""
    span = MagicMock(spec=ReadableSpan)
    # Ensure span doesn't get filtered by _should_drop_span (whitelist approach)
    # Only spans with uipath.custom_instrumentation=True are kept
    span.attributes = {"uipath.custom_instrumentation": True}
    return span


@pytest.fixture
def exporter(mock_env_vars):
    """Create an exporter instance for testing."""
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
        # Mock _build_url to include query parameters as in the actual implementation
        exporter._build_url = MagicMock(  # type: ignore
            return_value="https://test.uipath.com/org/tenant/llmopstenant_/api/Traces/v3/spans?traceId=test-trace-id&source=CodedAgents"
        )
        yield exporter


def test_init_with_env_vars(mock_env_vars):
    """Test initialization with environment variables."""
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()

        assert exporter.base_url == "https://test.uipath.com/org/tenant/llmopstenant_"
        assert exporter.auth_token == "test-token"
        assert exporter.headers == {
            "Content-Type": "application/json",
            "Authorization": "Bearer test-token",
        }


def test_init_with_default_url():
    """Test initialization with default URL when environment variable is not set."""
    with (
        patch("uipath.tracing._otel_exporters.httpx.Client"),
        patch.dict(os.environ, {"UIPATH_ACCESS_TOKEN": "test-token"}, clear=True),
    ):
        exporter = LlmOpsHttpExporter()

        assert (
            exporter.base_url
            == "https://cloud.uipath.com/dummyOrg/dummyTennant/llmopstenant_"
        )
        assert exporter.auth_token == "test-token"


def test_export_success(exporter, mock_span):
    """Test successful export of spans."""
    mock_uipath_span = MagicMock()
    mock_uipath_span.to_dict.return_value = {"span": "data", "TraceId": "test-trace-id"}

    with patch(
        "uipath.tracing._otel_exporters._SpanUtils.otel_span_to_uipath_span",
        return_value=mock_uipath_span,
    ):
        mock_response = MagicMock()
        mock_response.status_code = 200
        exporter.http_client.post.return_value = mock_response

        result = exporter.export([mock_span])

        assert result == SpanExportResult.SUCCESS
        exporter._build_url.assert_called_once_with(
            [{"span": "data", "TraceId": "test-trace-id"}]
        )
        exporter.http_client.post.assert_called_once_with(
            "https://test.uipath.com/org/tenant/llmopstenant_/api/Traces/v3/spans?traceId=test-trace-id&source=CodedAgents",
            json=[{"span": "data", "TraceId": "test-trace-id"}],
        )


def test_export_failure(exporter, mock_span):
    """Test export failure with multiple retries."""
    mock_uipath_span = MagicMock()
    mock_uipath_span.to_dict.return_value = {"span": "data"}

    with patch(
        "uipath.tracing._otel_exporters._SpanUtils.otel_span_to_uipath_span",
        return_value=mock_uipath_span,
    ):
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal Server Error"
        exporter.http_client.post.return_value = mock_response

        with patch("uipath.tracing._otel_exporters.time.sleep") as mock_sleep:
            result = exporter.export([mock_span])

        assert result == SpanExportResult.FAILURE
        assert exporter.http_client.post.call_count == 4  # Default max_retries is 3
        assert (
            mock_sleep.call_count == 3
        )  # Should sleep between retries (except after the last one)


def test_export_exception(exporter, mock_span):
    """Test export with exceptions during HTTP request."""
    mock_uipath_span = MagicMock()
    mock_uipath_span.to_dict.return_value = {"span": "data"}

    with patch(
        "uipath.tracing._otel_exporters._SpanUtils.otel_span_to_uipath_span",
        return_value=mock_uipath_span,
    ):
        exporter.http_client.post.side_effect = Exception("Connection error")

        with patch("uipath.tracing._otel_exporters.time.sleep"):
            result = exporter.export([mock_span])

        assert result == SpanExportResult.FAILURE
        assert exporter.http_client.post.call_count == 4  # Default max_retries is 3


def test_force_flush(exporter):
    """Test force_flush returns True."""
    assert exporter.force_flush() is True


def _exporter_seeing_auth(seen: list[str | None]) -> LlmOpsHttpExporter:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200)

    exporter = LlmOpsHttpExporter()
    exporter.http_client.close()
    exporter.http_client = httpx.Client(
        **get_httpx_client_kwargs(headers=exporter.headers),
        transport=httpx.MockTransport(handler),
    )
    return exporter


_SPANS_URL = "https://test.uipath.com/org/tenant/llmopstenant_/api/Traces/v3/spans"


def test_send_keeps_the_starting_token_when_no_host_is_installed(
    mock_env_vars: None,
) -> None:
    seen: list[str | None] = []
    exporter = _exporter_seeing_auth(seen)

    os.environ["UIPATH_ACCESS_TOKEN"] = "changed-token"
    exporter._send_with_retries(_SPANS_URL, [])

    assert seen == ["Bearer test-token"]
    assert exporter.auth_token == "test-token"


def test_send_uses_the_starting_token_while_fresh_then_the_hosts_token(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    seen: list[str | None] = []
    exporter = _exporter_seeing_auth(seen)

    exporter._send_with_retries(_SPANS_URL, [])
    job_clock.advance(3400)
    exporter._send_with_retries(_SPANS_URL, [])
    exporter._send_with_retries(_SPANS_URL, [])

    assert job_token_host.requests == [None]
    assert seen == [
        f"Bearer {START_TOKEN}",
        f"Bearer {HOST_TOKEN}",
        f"Bearer {HOST_TOKEN}",
    ]
    assert exporter.auth_token == HOST_TOKEN
    assert exporter.headers["Authorization"] == f"Bearer {HOST_TOKEN}"
    assert exporter.http_client.headers["Authorization"] == f"Bearer {HOST_TOKEN}"


def test_send_keeps_the_hosts_token_when_the_host_fails_near_its_expiry(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    host_token = jwt_token("host", JOB_START + 3600 + 600)
    seen: list[str | None] = []
    exporter = _exporter_seeing_auth(seen)
    job_clock.advance(3400)
    job_token_host.answer = lambda scopes: host_token
    exporter._send_with_retries(_SPANS_URL, [])

    def fail(scopes: str | None) -> str:
        raise RuntimeError("host unavailable")

    job_token_host.answer = fail
    job_clock.advance(600)
    exporter._send_with_retries(_SPANS_URL, [])

    assert job_token_host.requests == [None, None]
    assert seen == [f"Bearer {host_token}", f"Bearer {host_token}"]
    assert exporter.auth_token == host_token


def test_send_keeps_the_hosts_token_once_the_getter_gives_back_the_starting_token(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    seen: list[str | None] = []
    exporter = _exporter_seeing_auth(seen)
    job_clock.advance(3400)
    exporter._send_with_retries(_SPANS_URL, [])

    # The starting token has expired; the host's token is valid for another hour.
    job_clock.advance(300)
    job_token_host.uninstall()
    exporter._send_with_retries(_SPANS_URL, [])

    assert seen == [f"Bearer {HOST_TOKEN}", f"Bearer {HOST_TOKEN}"]
    assert exporter.auth_token == HOST_TOKEN


def test_send_keeps_a_token_other_than_the_jobs_without_asking_the_host(
    monkeypatch: pytest.MonkeyPatch,
    job_token_host: FakeJobTokenHost,
    job_clock: FakeClock,
) -> None:
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "caller-token")
    seen: list[str | None] = []
    exporter = _exporter_seeing_auth(seen)
    job_clock.advance(3400)

    exporter._send_with_retries(_SPANS_URL, [])

    assert job_token_host.requests == []
    assert seen == ["Bearer caller-token"]


def test_a_retry_sends_the_jobs_token_of_that_moment(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    seen: list[str | None] = []

    def fail_once(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        if len(seen) == 1:
            job_clock.advance(3400)
            return httpx.Response(503)
        return httpx.Response(200)

    exporter = LlmOpsHttpExporter()
    exporter.http_client.close()
    exporter.http_client = httpx.Client(
        **get_httpx_client_kwargs(headers=exporter.headers),
        transport=httpx.MockTransport(fail_once),
    )

    with patch("uipath.tracing._otel_exporters.time.sleep"):
        result = exporter._send_with_retries(_SPANS_URL, [])

    assert result == SpanExportResult.SUCCESS
    assert seen == [f"Bearer {START_TOKEN}", f"Bearer {HOST_TOKEN}"]


def test_shutdown_closes_http_client(mock_env_vars):
    with patch("uipath.tracing._otel_exporters.httpx.Client") as mock_client_class:
        mock_client = MagicMock()
        mock_client_class.return_value = mock_client

        exporter = LlmOpsHttpExporter()
        exporter.shutdown()

        mock_client.close.assert_called_once_with()


def test_get_base_url():
    """Test _get_base_url method with different environment configurations."""
    # Test with environment variable set
    with patch.dict(
        os.environ, {"UIPATH_URL": "https://custom.uipath.com/org/tenant/"}, clear=True
    ):
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()
            assert (
                exporter.base_url
                == "https://custom.uipath.com/org/tenant/llmopstenant_"
            )

    # Test with environment variable set but with no trailing slash
    with patch.dict(
        os.environ, {"UIPATH_URL": "https://custom.uipath.com/org/tenant"}, clear=True
    ):
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()
            assert (
                exporter.base_url
                == "https://custom.uipath.com/org/tenant/llmopstenant_"
            )

    # Test with no environment variable
    with patch.dict(os.environ, {}, clear=True):
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()
            assert (
                exporter.base_url
                == "https://cloud.uipath.com/dummyOrg/dummyTennant/llmopstenant_"
            )

    # Test UIPATH_TRACE_BASE_URL takes precedence over UIPATH_URL
    with patch.dict(
        os.environ,
        {
            "UIPATH_TRACE_BASE_URL": "https://custom-trace.example.com/my_prefix",
            "UIPATH_URL": "https://custom.uipath.com/org/tenant",
        },
        clear=True,
    ):
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()
            assert exporter.base_url == "https://custom-trace.example.com/my_prefix"

    # Test UIPATH_TRACE_BASE_URL strips trailing slash
    with patch.dict(
        os.environ,
        {"UIPATH_TRACE_BASE_URL": "https://custom-trace.example.com/prefix/"},
        clear=True,
    ):
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()
            assert exporter.base_url == "https://custom-trace.example.com/prefix"


def test_internal_headers_set_when_trace_base_url_present():
    """Test that internal tenant/account headers are set when UIPATH_TRACE_BASE_URL is configured."""
    with patch.dict(
        os.environ,
        {
            "UIPATH_TRACE_BASE_URL": "http://localhost:8888/llmops_",
            "UIPATH_ACCESS_TOKEN": "test-token",
            "UIPATH_TENANT_ID": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "UIPATH_ORGANIZATION_ID": "11111111-2222-3333-4444-555555555555",
        },
        clear=True,
    ):
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()

            assert (
                exporter.headers[HEADER_INTERNAL_TENANT_ID]
                == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            )
            assert (
                exporter.headers[HEADER_INTERNAL_ACCOUNT_ID]
                == "11111111-2222-3333-4444-555555555555"
            )


def test_internal_headers_not_set_without_trace_base_url():
    """Test that internal headers are NOT set when UIPATH_TRACE_BASE_URL is absent (cloud mode)."""
    with patch.dict(
        os.environ,
        {
            "UIPATH_URL": "https://cloud.uipath.com/org/tenant",
            "UIPATH_ACCESS_TOKEN": "test-token",
            "UIPATH_TENANT_ID": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "UIPATH_ORGANIZATION_ID": "11111111-2222-3333-4444-555555555555",
        },
        clear=True,
    ):
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()

            assert HEADER_INTERNAL_TENANT_ID not in exporter.headers
            assert HEADER_INTERNAL_ACCOUNT_ID not in exporter.headers


def test_send_with_retries_success():
    """Test _send_with_retries method with successful response."""
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()

        mock_response = MagicMock()
        mock_response.status_code = 200
        exporter.http_client.post.return_value = mock_response  # type: ignore

        result = exporter._send_with_retries("http://example.com", [{"span": "data"}])

        assert result == SpanExportResult.SUCCESS
        exporter.http_client.post.assert_called_once_with(  # type: ignore
            "http://example.com", json=[{"span": "data"}]
        )


def test_build_url_uses_v3_endpoint(mock_env_vars):
    """_build_url must point to /api/Traces/v3/spans, not /api/Traces/spans."""
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    span_list = [{"TraceId": "ab" * 16}]
    url = exporter._build_url(span_list)
    assert "/api/Traces/v3/spans" in url
    # Ensure the v2 path (without /v3/) is not present
    assert "/api/Traces/spans" not in url.replace("/api/Traces/v3/spans", "")


def test_build_url_uses_span_source_agents(mock_env_vars):
    """_build_url must render the span's Source (Agents), not the hardcoded CodedAgents."""
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    span_list = [{"TraceId": "ab" * 16, "Source": SpanSource.AGENTS}]
    url = exporter._build_url(span_list)
    assert "&source=Agents" in url
    assert "&source=CodedAgents" not in url
    assert "/api/Traces/v3/spans" in url


def test_build_url_uses_span_source_coded_agents(mock_env_vars):
    """An explicit CodedAgents Source still renders CodedAgents."""
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    span_list = [{"TraceId": "ab" * 16, "Source": SpanSource.CODED_AGENTS}]
    url = exporter._build_url(span_list)
    assert "&source=CodedAgents" in url


def test_build_url_defaults_to_coded_agents_when_source_missing(mock_env_vars):
    """When the span dict has no Source key, default to CodedAgents (back-compat)."""
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    span_list = [{"TraceId": "ab" * 16}]
    url = exporter._build_url(span_list)
    assert "&source=CodedAgents" in url


def test_agent_builder_span_yields_source_agents(mock_env_vars):
    """A span with uipath.source=1 must flow through to &source=Agents in the URL.

    Drives a real span dict through otel_span_to_uipath_span().to_dict() rather
    than hand-building it, guarding the whole attribute->Source->URL path.
    """
    from opentelemetry.trace import SpanContext, StatusCode

    from uipath.platform.common import _SpanUtils

    # otel_span_to_uipath_span reads the context via get_span_context() and
    # formats trace_id/span_id as hex, so provide a real SpanContext.
    span = MagicMock(spec=ReadableSpan)
    span.get_span_context.return_value = SpanContext(
        trace_id=0xABCDEF1234567890ABCDEF1234567890,
        span_id=0x1234567890ABCDEF,
        is_remote=False,
    )
    span.parent = None
    span.name = "agent-span"
    span.status.status_code = StatusCode.OK
    span.status.description = None
    span.attributes = {
        "uipath.custom_instrumentation": True,
        "uipath.source": 1,  # SourceEnum.Agents
    }
    span.events = []
    span.links = []
    span.start_time = 0
    span.end_time = 1

    span_dict = _SpanUtils.otel_span_to_uipath_span(
        span, serialize_attributes=False
    ).to_dict(serialize_attributes=False)
    assert str(span_dict["Source"]) == "Agents"

    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    url = exporter._build_url([span_dict])
    assert "&source=Agents" in url


def test_determine_status_ok_returns_string(mock_env_vars):
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    assert exporter._determine_status(None) == "Ok"
    assert exporter._determine_status(None) == SpanStatus.OK


def test_determine_status_error_returns_string(mock_env_vars):
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    assert exporter._determine_status("some error") == "Error"
    assert exporter._determine_status("some error") == SpanStatus.ERROR


def test_determine_status_graph_interrupt_returns_running(mock_env_vars):
    with patch("uipath.tracing._otel_exporters.httpx.Client"):
        exporter = LlmOpsHttpExporter()
    # GraphInterrupt is a HITL pause (still in-progress), not a terminal abort.
    assert exporter._determine_status("GraphInterrupt()") == "Running"
    assert exporter._determine_status("GraphInterrupt()") == SpanStatus.RUNNING


class TestLangchainExporter(unittest.TestCase):
    def setUp(self):
        self.exporter = LlmOpsHttpExporter()

    def test_process_span_with_dict_attributes(self):
        """
        Tests that the span is processed correctly when Attributes is a dictionary.
        When attributes start as dict, they remain as dict (optimized path).
        """
        span_data = {
            "Id": "501e2c8c-066a-43a8-8e14-7a8d51773a13",
            "TraceId": "8b706075-9bfc-452c-be10-766aa8827c35",
            "ParentId": "607b554d-f340-4cb7-9793-501d21c25bc1",
            "Name": "UiPathChat",
            "StartTime": "2025-09-18T14:35:47.523Z",
            "EndTime": "2025-09-18T14:35:48.988Z",
            "Attributes": {
                "input.value": '{"messages": [[{"lc": 1, "type": "constructor", "id": ["langchain", "schema", "messages", "HumanMessage"], "kwargs": {"content": "Test content", "type": "human"}}]]}',
                "output.value": '{"generations": []}',
                "llm.model_name": "gpt-4o-mini-2024-07-18",
                "openinference.span.kind": "LLM",
            },
            "Status": 1,
        }

        self.exporter._process_span_attributes(span_data)

        self.assertEqual(span_data["SpanType"], "completion")
        self.assertIn("Attributes", span_data)

        # When input is dict, output stays as dict (optimized path)
        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)
        self.assertIsInstance(attributes, dict)
        self.assertEqual(attributes["model"], "gpt-4o-mini-2024-07-18")
        self.assertIn("input", attributes)
        self.assertIn("output", attributes)

    def test_process_span_with_json_string_attributes(self):
        """
        Tests that the span is processed correctly when Attributes is a JSON string.
        """
        attributes_dict = {
            "input.value": '{"messages": [[{"lc": 1, "type": "constructor", "id": ["langchain", "schema", "messages", "HumanMessage"], "kwargs": {"content": "Test content", "type": "human"}}]]}',
            "output.value": '{"generations": []}',
            "llm.model_name": "gpt-4o-mini-2024-07-18",
            "openinference.span.kind": "LLM",
        }
        span_data = {
            "Id": "501e2c8c-066a-43a8-8e14-7a8d51773a13",
            "TraceId": "8b706075-9bfc-452c-be10-766aa8827c35",
            "ParentId": "607b554d-f340-4cb7-9793-501d21c25bc1",
            "Name": "UiPathChat",
            "StartTime": "2025-09-18T14:35:47.523Z",
            "EndTime": "2025-09-18T14:35:48.988Z",
            "Attributes": json.dumps(attributes_dict),
            "Status": 1,
        }

        self.exporter._process_span_attributes(span_data)

        self.assertEqual(span_data["SpanType"], "completion")
        self.assertIn("Attributes", span_data)

        attributes_value = span_data["Attributes"]
        assert isinstance(attributes_value, str)
        attributes = json.loads(attributes_value)
        self.assertEqual(attributes["model"], "gpt-4o-mini-2024-07-18")
        self.assertIn("input", attributes)
        self.assertIn("output", attributes)

    def test_process_tool_span(self):
        """
        Tests that a tool span is processed correctly.
        When attributes start as dict, they remain as dict (optimized path).
        """
        span_data = {
            "Id": "b667e7d7-913f-4e99-8d95-1a7660e40edd",
            "TraceId": "8b706075-9bfc-452c-be10-766aa8827c35",
            "ParentId": "607b554d-f340-4cb7-9793-501d21c25bc1",
            "Name": "get_current_time",
            "StartTime": "2025-09-18T14:35:48.992Z",
            "EndTime": "2025-09-18T14:35:48.993Z",
            "Attributes": {
                "input.value": "{}",
                "output.value": "2025-09-18 14:35:48",
                "tool.name": "get_current_time",
                "openinference.span.kind": "TOOL",
            },
            "Status": 1,
        }

        self.exporter._process_span_attributes(span_data)

        self.assertEqual(span_data["SpanType"], "toolCall")
        self.assertIn("Attributes", span_data)

        # When input is dict, output stays as dict (optimized path)
        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)
        self.assertIsInstance(attributes, dict)
        self.assertEqual(attributes["toolName"], "get_current_time")
        self.assertEqual(attributes["arguments"], {})
        self.assertEqual(attributes["result"], "2025-09-18 14:35:48")
        self.assertIn("input.value", attributes)
        self.assertIn("output.value", attributes)

    def test_process_span_attributes_tool_call(self):
        span_data = {
            "PermissionStatus": 0,
            "Id": "7ec33180-5fe5-49ec-87aa-03d5a1e9ccc7",
            "TraceId": "fde81e6a-cb40-496a-bff1-939b061dd6c9",
            "ParentId": "0babf3dd-aff3-4961-a8b3-1e7f64259832",
            "Name": "get_current_time",
            "StartTime": "2025-09-18T14:58:31.417Z",
            "EndTime": "2025-09-18T14:58:31.418Z",
            "Attributes": {
                "input.value": "{}",
                "output.value": "2025-09-18 14:58:31",
                "tool.name": "get_current_time",
                "tool.description": "Get the current date and time.",
                "session.id": "0b3cf051-6446-4467-a9a1-3b4b699f476b",
                "metadata": '{"thread_id": "0b3cf051-6446-4467-a9a1-3b4b699f476b", "langgraph_step": 1, "langgraph_node": "make_tool_calls", "langgraph_triggers": ["branch:to:make_tool_calls"], "langgraph_path": ["__pregel_pull", "make_tool_calls"], "langgraph_checkpoint_ns": "make_tool_calls:efdce94a-e49a-99f3-180a-f1b3e44f08f7", "checkpoint_ns": "make_tool_calls:efdce94a-e49a-99f3-180a-f1b3e44f08f7"}',
                "openinference.span.kind": "TOOL",
            },
            "Status": 1,
            "OrganizationId": "b7006b1c-11c3-4a80-802e-fee0ebf9c360",
            "TenantId": "6961a069-3392-40ca-bf5d-276f4e54c8ff",
            "ExpiryTimeUtc": None,
            "FolderKey": "d0e09040-5997-44e1-93b7-4087689521b7",
            "Source": 0,
            "SpanType": "OpenTelemetry",
            "ProcessKey": "65965c09-87e3-4fa3-a7be-3fdb3955bd47",
            "JobKey": "0b3cf051-6446-4467-a9a1-3b4b699f476b",
            "ReferenceId": None,
            "VerbosityLevel": 2,
            "ExecutionType": None,
            "UpdatedAt": "2025-09-18T14:58:36.891Z",
        }

        self.exporter._process_span_attributes(span_data)
        self.assertEqual(span_data["SpanType"], "toolCall")

        # When input is dict, output stays as dict (optimized path)
        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)
        self.assertIsInstance(attributes, dict)
        self.assertEqual(attributes["toolName"], "get_current_time")
        self.assertEqual(attributes["input"], {})
        self.assertEqual(attributes["output"], "2025-09-18 14:58:31")

    def test_tool_span_mapping_issue(self):
        """
        Test the specific TOOL span that fails to map correctly.
        This reproduces the issue where TOOL spans don't get properly mapped.
        """
        span_data = {
            "PermissionStatus": 0,
            "Id": "79398bc6-f01f-424b-9238-342d71f38d3e",
            "TraceId": "731b01dd-ae81-4681-ad27-a56d33e80fe1",
            "ParentId": "2529b799-c3b9-4506-8e00-6824f6b5c30a",
            "Name": "get_current_time",
            "StartTime": "2025-09-18T15:14:19.639Z",
            "EndTime": "2025-09-18T15:14:19.640Z",
            "Attributes": {
                "input.value": "{}",
                "output.value": "2025-09-18 15:14:19",
                "tool.name": "get_current_time",
                "tool.description": "Get the current date and time.",
                "session.id": "8364fdaf-3915-414b-9f64-f90a62a7454c",
                "metadata": '{"thread_id": "8364fdaf-3915-414b-9f64-f90a62a7454c", "langgraph_step": 1, "langgraph_node": "make_tool_calls", "langgraph_triggers": ["branch:to:make_tool_calls"], "langgraph_path": ["__pregel_pull", "make_tool_calls"], "langgraph_checkpoint_ns": "make_tool_calls:1758151e-7e11-2f93-d853-06bf123710ca", "checkpoint_ns": "make_tool_calls:1758151e-7e11-2f93-d853-06bf123710ca"}',
                "openinference.span.kind": "TOOL",
            },
            "Status": 1,
            "OrganizationId": "b7006b1c-11c3-4a80-802e-fee0ebf9c360",
            "TenantId": "6961a069-3392-40ca-bf5d-276f4e54c8ff",
            "ExpiryTimeUtc": None,
            "FolderKey": "d0e09040-5997-44e1-93b7-4087689521b7",
            "Source": 0,
            "SpanType": "OpenTelemetry",
            "ProcessKey": "65965c09-87e3-4fa3-a7be-3fdb3955bd47",
            "JobKey": "8364fdaf-3915-414b-9f64-f90a62a7454c",
            "ReferenceId": None,
            "VerbosityLevel": 2,
            "ExecutionType": None,
            "UpdatedAt": "2025-09-18T15:14:20.482Z",
        }

        self.exporter._process_span_attributes(span_data)

        # SpanType should be mapped to toolCall
        self.assertEqual(span_data["SpanType"], "toolCall")

        # Attributes should be processed
        self.assertIn("Attributes", span_data)

        # When input is dict, output stays as dict (optimized path)
        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)
        self.assertIsInstance(attributes, dict)

        # These are the expected attributes for a tool call
        self.assertEqual(attributes["toolName"], "get_current_time")
        self.assertEqual(attributes["type"], "toolCall")
        self.assertEqual(attributes["arguments"], {})
        self.assertEqual(attributes["result"], "2025-09-18 15:14:19")
        self.assertEqual(attributes["toolType"], "Integration")
        self.assertNotIn("error", attributes)  # error should be absent when no error

        # input.value should be mapped to input
        self.assertIn("input", attributes)
        self.assertEqual(attributes["input"], {})

    def test_tool_span_preserves_existing_tool_type(self):
        """Test that existing toolType in attributes is preserved, not overwritten."""
        span_data = {
            "Id": "test-span-id",
            "TraceId": "test-trace-id",
            "Attributes": {
                "openinference.span.kind": "TOOL",
                "tool.name": "my_custom_tool",
                "input.value": "{}",
                "output.value": '"result"',
                "toolType": "Escalation",
            },
        }

        self.exporter._process_span_attributes(span_data)

        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)
        self.assertEqual(attributes["toolType"], "Escalation")

    def test_llm_span_mapping_consistency(self):
        """
        Test that LLM spans are consistently mapped to completion type.
        This verifies the fix for flaky span type mapping.
        """
        span_data = {
            "PermissionStatus": 0,
            "Id": "8198780d-9d79-4270-b69d-aaf012189c50",
            "TraceId": "78e8f5a6-d694-456f-a639-ab161ac8ac5b",
            "ParentId": "c8c6e2bb-241b-429a-8471-95da8693a28f",
            "Name": "UiPathChat",
            "StartTime": "2025-09-18T15:25:36.486Z",
            "EndTime": "2025-09-18T15:25:37.720Z",
            "Attributes": {
                "input.value": '{"messages": []}',
                "output.value": '{"generations": []}',
                "llm.model_name": "gpt-4o-mini-2024-07-18",
                "llm.token_count.prompt": 219,
                "llm.token_count.completion": 66,
                "llm.token_count.total": 285,
                "openinference.span.kind": "LLM",
            },
            "Status": 1,
            "OrganizationId": "b7006b1c-11c3-4a80-802e-fee0ebf9c360",
            "TenantId": "6961a069-3392-40ca-bf5d-276f4e54c8ff",
            "ExpiryTimeUtc": None,
            "FolderKey": "d0e09040-5997-44e1-93b7-4087689521b7",
            "Source": 0,
            "SpanType": "OpenTelemetry",
            "ProcessKey": "65965c09-87e3-4fa3-a7be-3fdb3955bd47",
            "JobKey": "04ecd5b3-72ef-4302-beae-7d21a94ab0de",
            "ReferenceId": None,
            "VerbosityLevel": 2,
            "ExecutionType": None,
            "UpdatedAt": "2025-09-18T15:25:38.591Z",
        }

        self.exporter._process_span_attributes(span_data)

        # Verify LLM span gets mapped to completion
        self.assertEqual(span_data["SpanType"], "completion")

        # Verify attributes are processed
        self.assertIn("Attributes", span_data)

        # When input is dict, output stays as dict (optimized path)
        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)
        self.assertIsInstance(attributes, dict)

        # Verify LLM-specific attributes are present
        self.assertEqual(attributes["model"], "gpt-4o-mini-2024-07-18")
        self.assertIn("usage", attributes)
        usage = attributes["usage"]
        assert isinstance(usage, dict)
        self.assertEqual(usage["promptTokens"], 219)
        self.assertEqual(usage["completionTokens"], 66)
        self.assertEqual(usage["totalTokens"], 285)

    def test_unknown_span_type_preserved(self):
        """
        Test that spans with UNKNOWN or unrecognized openinference.span.kind
        are still exported and don't get dropped.

        This tests the real-world case from the logs where PydanticOutputParser
        spans have openinference.span.kind=UNKNOWN and should be preserved.
        """
        # Original span data from actual logs
        span_data = {
            "Id": "7325f1a7-71ea-4ec1-82c0-266b0a7242a7",
            "TraceId": "3d53656e-8523-4917-8c58-686ab29b98da",
            "ParentId": "0d173f1f-015e-47b5-80c4-b63111b63536",
            "Name": "PydanticOutputParser",
            "StartTime": "2025-10-29T12:34:48.379494",
            "EndTime": "2025-10-29T12:34:48.380852",
            "Attributes": {
                "input.value": '{"content": "```json\\n{\\"label\\": \\"security\\", \\"confidence\\": 0.95}\\n```", "additional_kwargs": {}, "response_metadata": {"token_usage": {"completion_tokens": 19, "prompt_tokens": 333, "total_tokens": 352}}}',
                "input.mime_type": "application/json",
                "output.value": '{"label": "security", "confidence": 0.95}',
                "output.mime_type": "application/json",
                "session.id": "default",
                "metadata": '{"thread_id": "default", "langgraph_step": 2, "langgraph_node": "classify"}',
                "openinference.span.kind": "UNKNOWN",
            },
            "Status": 1,
            "SpanType": "OpenTelemetry",
        }

        self.exporter._process_span_attributes(span_data)

        self.assertEqual(span_data["SpanType"], "UNKNOWN")
        self.assertIn("Attributes", span_data)

        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)

        self.assertIn("input", attributes)
        self.assertIn("output", attributes)

        self.assertEqual(attributes["input.mime_type"], "application/json")
        self.assertEqual(attributes["output.mime_type"], "application/json")

        input_val = attributes["input"]
        assert isinstance(input_val, dict)
        self.assertIn("content", input_val)

        output_val = attributes["output"]
        assert isinstance(output_val, dict)
        self.assertEqual(output_val["label"], "security")
        self.assertEqual(output_val["confidence"], 0.95)

    def test_json_strings_parsed_to_objects(self):
        """Test that JSON-encoded strings starting with { or [ are parsed to objects.

        OTEL only accepts primitives, so agents serialize dicts/lists to JSON strings.
        The exporter should parse these back to objects before final serialization.
        """
        span_data = {
            "Id": "test-span-id",
            "TraceId": "test-trace-id",
            "ParentId": None,
            "Name": "Test span",
            "StartTime": "2025-01-01T00:00:00Z",
            "EndTime": "2025-01-01T00:00:01Z",
            "Attributes": {
                "type": "agentRun",
                "inputSchema": '{"type": "object", "properties": {}}',
                "outputSchema": '{"type": "object", "properties": {"content": {"type": "string"}}}',
                "settings": '{"maxTokens": 16384, "temperature": 0.0}',
                "toolCalls": '[{"id": "call_123", "name": "test_tool"}]',
                "regularString": "not json",
                "emptyString": "",
            },
            "Status": 1,
        }

        self.exporter._process_span_attributes(span_data)

        attributes = span_data["Attributes"]
        assert isinstance(attributes, dict)

        # JSON strings should be parsed to objects
        input_schema = attributes["inputSchema"]
        assert isinstance(input_schema, dict)
        self.assertEqual(input_schema["type"], "object")

        output_schema = attributes["outputSchema"]
        assert isinstance(output_schema, dict)
        self.assertIn("content", output_schema["properties"])

        settings = attributes["settings"]
        assert isinstance(settings, dict)
        self.assertEqual(settings["maxTokens"], 16384)

        tool_calls = attributes["toolCalls"]
        assert isinstance(tool_calls, list)
        self.assertEqual(tool_calls[0]["name"], "test_tool")

        # Non-JSON strings should remain as strings
        self.assertIsInstance(attributes["regularString"], str)
        self.assertEqual(attributes["regularString"], "not json")

        self.assertIsInstance(attributes["emptyString"], str)
        self.assertEqual(attributes["emptyString"], "")


class TestUpsertSpan:
    """Tests for upsert_span method."""

    @pytest.fixture
    def exporter_with_mocks(self, mock_env_vars):
        """Create exporter with mocked HTTP client."""
        with patch("uipath.tracing._otel_exporters.httpx.Client"):
            exporter = LlmOpsHttpExporter()
            exporter._build_url = MagicMock(  # type: ignore
                return_value="https://test.uipath.com/org/tenant/llmopstenant_/api/Traces/v3/spans?traceId=test-trace-id&source=CodedAgents"
            )
            yield exporter

    def test_upsert_span_success(self, exporter_with_mocks, mock_span):
        """Test successful upsert of a span."""
        mock_uipath_span = MagicMock()
        mock_uipath_span.to_dict.return_value = {
            "TraceId": "test-trace-id",
            "Id": "span-id",
            "Attributes": {},
        }

        with patch(
            "uipath.tracing._otel_exporters._SpanUtils.otel_span_to_uipath_span",
            return_value=mock_uipath_span,
        ):
            mock_response = MagicMock()
            mock_response.status_code = 200
            exporter_with_mocks.http_client.post.return_value = mock_response

            result = exporter_with_mocks.upsert_span(mock_span)

            assert result == SpanExportResult.SUCCESS
            exporter_with_mocks.http_client.post.assert_called_once()

    def test_upsert_span_with_status_override(self, exporter_with_mocks, mock_span):
        """Test upsert_span applies status_override correctly."""
        mock_uipath_span = MagicMock()
        mock_uipath_span.to_dict.return_value = {
            "TraceId": "test-trace-id",
            "Id": "span-id",
            "Status": SpanStatus.OK,
            "Attributes": {},
        }

        with patch(
            "uipath.tracing._otel_exporters._SpanUtils.otel_span_to_uipath_span",
            return_value=mock_uipath_span,
        ):
            mock_response = MagicMock()
            mock_response.status_code = 200
            exporter_with_mocks.http_client.post.return_value = mock_response

            result = exporter_with_mocks.upsert_span(
                mock_span, status_override=SpanStatus.RUNNING
            )

            assert result == SpanExportResult.SUCCESS
            # Verify payload has overridden status
            call_args = exporter_with_mocks.http_client.post.call_args
            payload = call_args.kwargs["json"]
            assert payload[0]["Status"] == SpanStatus.RUNNING

    def test_upsert_span_failure_retries(self, exporter_with_mocks, mock_span):
        """Test upsert_span retries on failure."""
        mock_uipath_span = MagicMock()
        mock_uipath_span.to_dict.return_value = {
            "TraceId": "test-trace-id",
            "Id": "span-id",
            "Attributes": {},
        }

        with patch(
            "uipath.tracing._otel_exporters._SpanUtils.otel_span_to_uipath_span",
            return_value=mock_uipath_span,
        ):
            mock_response = MagicMock()
            mock_response.status_code = 500
            mock_response.text = "Internal Server Error"
            exporter_with_mocks.http_client.post.return_value = mock_response

            with patch("uipath.tracing._otel_exporters.time.sleep"):
                result = exporter_with_mocks.upsert_span(mock_span)

            assert result == SpanExportResult.FAILURE
            assert exporter_with_mocks.http_client.post.call_count == 4  # max_retries=4


class TestNilUuidProcessKey:
    """ProcessKey nil UUID normalization during export."""

    def _export_with_process_key(self, mock_env_vars, mock_span, process_key):
        """Export a span with the given ProcessKey and return the exported payload."""
        mock_uipath_span = MagicMock()
        mock_uipath_span.to_dict.return_value = {
            "TraceId": "test-trace-id",
            "Id": "span-id",
            "ProcessKey": process_key,
            "Attributes": {},
        }

        with (
            patch("uipath.tracing._otel_exporters.httpx.Client"),
            patch(
                "uipath.tracing._otel_exporters._SpanUtils.otel_span_to_uipath_span",
                return_value=mock_uipath_span,
            ),
        ):
            exporter = LlmOpsHttpExporter()
            mock_response = MagicMock()
            mock_response.status_code = 200
            exporter.http_client.post.return_value = mock_response  # type: ignore
            exporter._build_url = MagicMock(return_value="http://test/api")  # type: ignore

            exporter.export([mock_span])

            return exporter.http_client.post.call_args.kwargs["json"][0]  # type: ignore

    def test_nil_uuid_normalized_to_none(self, mock_env_vars, mock_span):
        payload = self._export_with_process_key(
            mock_env_vars, mock_span, "00000000-0000-0000-0000-000000000000"
        )
        assert payload["ProcessKey"] is None

    def test_valid_uuid_preserved(self, mock_env_vars, mock_span):
        real_key = "65965c09-87e3-4fa3-a7be-3fdb3955bd47"
        payload = self._export_with_process_key(mock_env_vars, mock_span, real_key)
        assert payload["ProcessKey"] == real_key

    def test_none_stays_none(self, mock_env_vars, mock_span):
        payload = self._export_with_process_key(mock_env_vars, mock_span, None)
        assert payload["ProcessKey"] is None


class TestVerbosityLevelReexport:
    """VerbosityLevel from uipath-platform is re-exported via uipath.tracing."""

    def test_uipath_tracing_reexports_verbosity_level(self) -> None:
        from uipath.platform.common._span_utils import (
            VerbosityLevel as _CommonVerbosity,
        )
        from uipath.tracing import VerbosityLevel as _TracingVerbosity

        assert _TracingVerbosity is _CommonVerbosity
        assert _TracingVerbosity.OFF == "Off"


class TestV3EndToEnd:
    """Integration-style tests verifying string enum values reach the v3 URL end-to-end."""

    def _make_real_otel_span(self, status_code=None):
        """Build a minimal mock OTel ReadableSpan with a real SpanContext."""
        from datetime import datetime
        from unittest.mock import Mock

        from opentelemetry.trace import SpanContext, StatusCode

        if status_code is None:
            status_code = StatusCode.OK

        mock_span = Mock(spec=ReadableSpan)
        mock_context = SpanContext(
            trace_id=0xABCDEF1234567890ABCDEF1234567890,
            span_id=0x1234567890ABCDEF,
            is_remote=False,
        )
        mock_span.get_span_context.return_value = mock_context
        mock_span.name = "test-v3-span"
        mock_span.parent = None
        mock_span.status.status_code = status_code
        mock_span.status.description = None
        mock_span.attributes = {"uipath.custom_instrumentation": True}
        mock_span.events = []
        mock_span.links = []
        now_ns = int(datetime.now().timestamp() * 1e9)
        mock_span.start_time = now_ns
        mock_span.end_time = now_ns + 1_000_000
        return mock_span

    def test_export_posts_to_v3_url_with_string_enums(self, mock_env_vars):
        """Exporting a span must POST to /api/Traces/v3/spans with string Status and Source."""
        from opentelemetry.trace import StatusCode

        otel_span = self._make_real_otel_span(status_code=StatusCode.OK)

        with patch("uipath.tracing._otel_exporters.httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_client.post.return_value = mock_response

            exporter = LlmOpsHttpExporter()
            result = exporter.export([otel_span])

        assert result == SpanExportResult.SUCCESS

        # Verify the POST was made
        mock_client.post.assert_called_once()
        call_args = mock_client.post.call_args

        # URL must contain v3/spans
        posted_url = (
            call_args.args[0] if call_args.args else call_args.kwargs.get("url", "")
        )
        assert "v3/spans" in posted_url, f"Expected v3/spans in URL, got: {posted_url}"

        # Body must contain string enum values, not integers
        payload: list[dict[str, object]] = (
            call_args.kwargs.get("json") or call_args.args[1]
        )
        assert len(payload) == 1
        span_payload = payload[0]

        # Status should be the string "Ok", not integer 1
        assert span_payload["Status"] == "Ok", (
            f"Expected Status='Ok' (string), got {span_payload['Status']!r}"
        )
        assert span_payload["Status"] != 1, "Status must not be integer 1 (v2 format)"

        # Source should be the string "CodedAgents", not integer 10
        assert span_payload["Source"] == "CodedAgents", (
            f"Expected Source='CodedAgents' (string), got {span_payload['Source']!r}"
        )
        assert span_payload["Source"] != 10, "Source must not be integer 10 (v2 format)"


if __name__ == "__main__":
    unittest.main()
