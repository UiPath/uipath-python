import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Sequence

import httpx
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import (
    SpanExporter,
    SpanExportResult,
)

from uipath._utils._ssl_context import get_httpx_client_kwargs
from uipath.platform.common import _SpanUtils
from uipath.platform.common._job_access_token import follow_job_access_token
from uipath.platform.common._span_utils import SpanSource, SpanStatus
from uipath.platform.common.retry import NON_RETRYABLE_STATUS_CODES
from uipath.platform.constants import (
    ENV_BASE_URL,
    ENV_JOB_KEY,
    ENV_ORGANIZATION_ID,
    ENV_TENANT_ID,
    ENV_UIPATH_ACCESS_TOKEN,
    ENV_UIPATH_TRACE_ID,
    HEADER_INTERNAL_ACCOUNT_ID,
    HEADER_INTERNAL_TENANT_ID,
)
from uipath.tracing._span_counter import SPAN_COUNT_ATTRIBUTE, span_counter

logger = logging.getLogger(__name__)

_NIL_UUID = "00000000-0000-0000-0000-000000000000"


def _normalize_process_key(value: Optional[str]) -> Optional[str]:
    return None if not value or value == _NIL_UUID else value


def _safe_parse_json(s: Any) -> Any:
    """Safely parse a JSON string, returning the original if not a string or on error."""
    if not isinstance(s, str):
        return s
    try:
        return json.loads(s)
    except (json.JSONDecodeError, TypeError):
        return s


def _get_llm_messages(attributes: Dict[str, Any], prefix: str) -> List[Dict[str, Any]]:
    """Extracts and reconstructs LLM messages from flattened attributes."""
    messages: dict[int, dict[str, Any]] = {}
    message_prefix = f"{prefix}."
    prefix_len = len(message_prefix)

    for key, value in attributes.items():
        if key.startswith(message_prefix):
            # Avoid repeated string slicing and splits
            parts = key[prefix_len:].split(".")
            if len(parts) >= 2 and parts[0].isdigit():
                index = int(parts[0])
                if index not in messages:
                    messages[index] = {}
                current: Any = messages[index]

                # Traverse parts except the last one
                parts_len = len(parts)
                for i in range(1, parts_len - 1):
                    part = parts[i]
                    key_part: str | int = part
                    if part.isdigit() and (
                        i + 2 < parts_len and parts[i + 2].isdigit()
                    ):
                        key_part = int(part)

                    if isinstance(current, dict):
                        if key_part not in current:
                            current[key_part] = {}
                        current = current[key_part]
                    elif isinstance(current, list) and isinstance(key_part, int):
                        if key_part >= len(current):
                            current.append({})
                        current = current[key_part]

                current[parts[-1]] = value

    # Convert dict to list, ordered by index, avoid sorted() if we can use range
    if not messages:
        return []

    # Convert dict to list, ordered by index
    return [messages[i] for i in sorted(messages.keys())]


class LlmOpsHttpExporter(SpanExporter):
    """An OpenTelemetry span exporter that sends spans to UiPath LLM Ops."""

    ATTRIBUTE_MAPPING: dict[str, str | tuple[str, Any]] = {
        "input.value": ("input", _safe_parse_json),
        "output.value": ("output", _safe_parse_json),
        "llm.model_name": "model",
    }

    # Mapping of span types
    SPAN_TYPE_MAPPING: dict[str, str] = {
        "LLM": "completion",
        "TOOL": "toolCall",
        # Add more mappings as needed
    }

    def __init__(
        self,
        trace_id: Optional[str] = None,
    ):
        """Initialize the exporter with the base URL and authentication token.

        Args:
            trace_id: Optional trace ID to use for all spans
        """
        super().__init__()
        self.base_url = self._get_base_url()
        self.auth_token = os.environ.get(ENV_UIPATH_ACCESS_TOKEN)
        self._start_token = self.auth_token
        self.headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.auth_token}",
        }

        if os.environ.get("UIPATH_TRACE_BASE_URL"):
            self.headers[HEADER_INTERNAL_TENANT_ID] = os.environ.get(ENV_TENANT_ID, "")
            self.headers[HEADER_INTERNAL_ACCOUNT_ID] = os.environ.get(
                ENV_ORGANIZATION_ID, ""
            )

        client_kwargs = get_httpx_client_kwargs(headers=self.headers)

        self.http_client = httpx.Client(**client_kwargs)
        self.trace_id = trace_id

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export spans to UiPath LLM Ops."""
        if len(spans) == 0:
            logger.warning("No spans to export")
            return SpanExportResult.SUCCESS

        logger.debug(
            f"Exporting {len(spans)} spans to {self.base_url}/api/Traces/v3/spans"
        )

        # Use optimized path: keep attributes as dict for processing
        # Only serialize at the very end
        span_list = [
            _SpanUtils.otel_span_to_uipath_span(
                span, custom_trace_id=self.trace_id, serialize_attributes=False
            ).to_dict(serialize_attributes=False)
            for span in spans
        ]

        url = self._build_url(span_list)

        # Process spans in-place - work directly with dict
        for span_data in span_list:
            if "ProcessKey" in span_data:
                span_data["ProcessKey"] = _normalize_process_key(
                    span_data["ProcessKey"]
                )
            self._process_span_attributes(span_data)
            self._add_span_count(span_data)

        # Serialize attributes once at the very end
        for span_data in span_list:
            if isinstance(span_data.get("Attributes"), dict):
                span_data["Attributes"] = json.dumps(span_data["Attributes"])

        # Only serialize for logging if debug is enabled to avoid allocation
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("Payload: %s", json.dumps(span_list))

        return self._send_with_retries(url, span_list)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Force flush the exporter."""
        return True

    def shutdown(self) -> None:
        """Close the HTTP client."""
        self.http_client.close()

    def upsert_span(
        self,
        span: ReadableSpan,
        status_override: Optional[SpanStatus] = None,
    ) -> SpanExportResult:
        """Upsert a single span to LLMOps for real-time state updates.

        Unlike export(), can be called multiple times with the same span ID.
        Used for resumable spans that need state updates (RUNNING → OK).

        Args:
            span: OTel Span (live or ReadableSpan)
            status_override: Override status (e.g., SpanStatus.RUNNING)

        Returns:
            SpanExportResult indicating success or failure
        """
        span_data = _SpanUtils.otel_span_to_uipath_span(
            span, custom_trace_id=self.trace_id, serialize_attributes=False
        ).to_dict(serialize_attributes=False)

        url = self._build_url([span_data])

        if "ProcessKey" in span_data:
            span_data["ProcessKey"] = _normalize_process_key(span_data["ProcessKey"])
        self._process_span_attributes(span_data)
        self._add_span_count(span_data)

        # Apply status override after processing (which may set status from error)
        if status_override is not None:
            span_data["Status"] = status_override

        if isinstance(span_data.get("Attributes"), dict):
            span_data["Attributes"] = json.dumps(span_data["Attributes"])

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("Upsert payload: %s", json.dumps([span_data]))

        return self._send_with_retries(url, [span_data])

    def count_span(self, span: ReadableSpan) -> None:
        """Count a span as soon as it is queued, before any later write states the count."""
        job_key = os.environ.get(ENV_JOB_KEY)
        context = span.get_span_context()
        if not job_key or context is None:
            return
        trace_id = (
            self.trace_id
            or os.environ.get(ENV_UIPATH_TRACE_ID)
            or format(context.trace_id, "032x")
        )
        span_counter.add(
            trace_id.replace("-", "").lower(), job_key, format(context.span_id, "016x")
        )

    def _add_span_count(self, span_data: Dict[str, Any]) -> None:
        job_key, attributes = span_data.get("JobKey"), span_data.get("Attributes")
        if job_key and isinstance(attributes, dict):
            # On every write, not only the main span's, so any span that arrives shows a gap.
            attributes[SPAN_COUNT_ATTRIBUTE] = span_counter.add(
                span_data["TraceId"], job_key, span_data["Id"]
            )

    def _map_llm_call_attributes(self, attributes: Dict[str, Any]) -> Dict[str, Any]:
        """Maps attributes for LLM calls, handling flattened keys."""
        # Modify attributes in place to avoid copy
        result = attributes

        # Token Usage
        token_keys = {
            "llm.token_count.prompt": "promptTokens",
            "llm.token_count.completion": "completionTokens",
            "llm.token_count.total": "totalTokens",
        }
        usage = {
            new_key: attributes.get(old_key)
            for old_key, new_key in token_keys.items()
            if old_key in attributes
        }
        if usage:
            result["usage"] = usage

        # Input/Output Messages
        result["input"] = _get_llm_messages(attributes, "llm.input_messages")
        output_messages = _get_llm_messages(attributes, "llm.output_messages")
        result["output"] = output_messages

        # Invocation Parameters
        invocation_params = _safe_parse_json(
            attributes.get("llm.invocation_parameters", "{}")
        )
        if isinstance(invocation_params, dict):
            result["model"] = invocation_params.get("model", result.get("model"))
            settings: dict[str, Any] = {}
            if "max_tokens" in invocation_params:
                settings["maxTokens"] = invocation_params["max_tokens"]
            if "temperature" in invocation_params:
                settings["temperature"] = invocation_params["temperature"]
            if settings:
                result["settings"] = settings

        # Tool Calls
        tool_calls: list[dict[str, Any]] = []
        for msg in output_messages:
            # Ensure msg is a dictionary before proceeding
            if not isinstance(msg, dict):
                continue
            msg_tool_calls = msg.get("message", {}).get("tool_calls", [])

            # Ensure msg_tool_calls is a list
            if not isinstance(msg_tool_calls, list):
                continue

            for tc in msg_tool_calls:
                if not isinstance(tc, dict):
                    continue
                tool_call_data = tc.get("tool_call", {})
                if not isinstance(tool_call_data, dict):
                    continue
                tool_calls.append(
                    {
                        "id": tool_call_data.get("id"),
                        "name": tool_call_data.get("function", {}).get("name"),
                        "arguments": _safe_parse_json(
                            tool_call_data.get("function", {}).get("arguments", "{}")
                        ),
                    }
                )
        if tool_calls:
            result["toolCalls"] = tool_calls

        return result

    def _map_tool_call_attributes(self, attributes: Dict[str, Any]) -> Dict[str, Any]:
        """Maps attributes for tool calls."""
        # Modify attributes in place to avoid copy
        result = attributes

        result["type"] = "toolCall"
        result["callId"] = attributes.get("call_id") or attributes.get("id")
        result["toolName"] = attributes.get("tool.name")
        result["arguments"] = _safe_parse_json(
            attributes.get("input", attributes.get("input.value", "{}"))
        )
        result["toolType"] = result.get("toolType") or "Integration"
        result["result"] = _safe_parse_json(
            attributes.get("output", attributes.get("output.value"))
        )

        return result

    def _determine_status(self, error: Optional[Any]) -> SpanStatus:
        if error:
            if isinstance(error, str) and error.startswith("GraphInterrupt("):
                # GraphInterrupt = HITL pause, not a failure. Server StatusEnum has
                # no Interrupted member; preserves prior wire behavior (old int
                # 3 == Running).
                return SpanStatus.RUNNING
            return SpanStatus.ERROR
        return SpanStatus.OK

    def _process_span_attributes(self, span_data: Dict[str, Any]) -> None:
        """Extracts, transforms, and maps attributes for a span in-place.

        Args:
            span_data: Span dict with Attributes as dict or JSON string

        Note:
            Modifies span_data in-place. When optimized path is used (dict),
            modifies dict directly. When legacy path is used (str), parse → modify → serialize.
        """
        if "Attributes" not in span_data:
            return

        attributes_val = span_data["Attributes"]
        if isinstance(attributes_val, str):
            # Legacy path: parse JSON string
            try:
                attributes: Dict[str, Any] = json.loads(attributes_val)
            except json.JSONDecodeError as e:
                logger.warning(f"Failed to parse attributes JSON: {e}")
                return
        elif isinstance(attributes_val, dict):
            # Optimized path: work directly with dict
            attributes = attributes_val
        else:
            return

        # Determine SpanType
        if "openinference.span.kind" in attributes:
            span_type = attributes["openinference.span.kind"]
            span_data["SpanType"] = self.SPAN_TYPE_MAPPING.get(span_type, span_type)

        # Apply basic attribute mapping
        for old_key, mapping in self.ATTRIBUTE_MAPPING.items():
            if old_key in attributes:
                if isinstance(mapping, tuple):
                    new_key, func = mapping
                    attributes[new_key] = func(attributes[old_key])
                else:
                    new_key = mapping
                    attributes[new_key] = attributes[old_key]

        # Apply detailed mapping based on SpanType
        # Modify attributes dict in place to avoid allocations
        span_type = span_data.get("SpanType")
        if span_type == "completion":
            self._map_llm_call_attributes(attributes)
        elif span_type == "toolCall":
            self._map_tool_call_attributes(attributes)

        # Parse JSON-encoded strings that should be objects (avoids double-encoding)
        # OTEL only accepts primitives, so agents serialize dicts to JSON strings.
        # Detect and parse any string that looks like JSON object/array.
        for key, value in attributes.items():
            if isinstance(value, str) and value and value[0] in "{[":
                attributes[key] = _safe_parse_json(value)

        # If attributes were a string (legacy path), serialize back
        # If dict (optimized path), leave as dict - caller will serialize once at the end
        if isinstance(attributes_val, str):
            span_data["Attributes"] = json.dumps(attributes)

        # Determine status based on error information
        error = attributes.get("error") or attributes.get("exception.message")
        status = self._determine_status(error)
        span_data["Status"] = status

    def _build_url(self, span_list: list[Dict[str, Any]]) -> str:
        """Construct the URL for the API request.

        The `source` query param is what the server persists as Trace.Source
        (the span-body Source is ignored on ingest), so derive it from the
        span's resolved SpanSource. Falls back to CodedAgents when absent.
        """
        trace_id = str(span_list[0]["TraceId"])
        source = str(span_list[0].get("Source") or SpanSource.CODED_AGENTS)
        return f"{self.base_url}/api/Traces/v3/spans?traceId={trace_id}&source={source}"

    def _refresh_auth_token(self) -> None:
        """Follow the job's token when the exporter started with it."""
        if not self._start_token:
            return
        token = follow_job_access_token(self._start_token)
        # Without an answer, keep the last token.
        if token is None:
            return

        self.auth_token = token
        self.headers["Authorization"] = f"Bearer {token}"
        self.http_client.headers["Authorization"] = f"Bearer {token}"

    def _send_with_retries(
        self, url: str, payload: list[Dict[str, Any]], max_retries: int = 4
    ) -> SpanExportResult:
        """Send the HTTP request with retry logic."""
        for attempt in range(max_retries):
            self._refresh_auth_token()
            try:
                response = self.http_client.post(url, json=payload)
                if response.status_code == 200:
                    return SpanExportResult.SUCCESS

                logger.warning(
                    f"Attempt {attempt + 1} failed with status code {response.status_code}: {response.text}"
                )

                if response.status_code in NON_RETRYABLE_STATUS_CODES:
                    return SpanExportResult.FAILURE
            except Exception as e:
                logger.error(f"Attempt {attempt + 1} failed with exception: {e}")

            if attempt < max_retries - 1:
                time.sleep(1.5**attempt)  # Exponential backoff

        return SpanExportResult.FAILURE

    def _get_base_url(self) -> str:
        trace_base_url = os.environ.get("UIPATH_TRACE_BASE_URL")
        if trace_base_url:
            return trace_base_url.rstrip("/")

        uipath_url = (
            os.environ.get(ENV_BASE_URL)
            or "https://cloud.uipath.com/dummyOrg/dummyTennant/"
        )

        uipath_url = uipath_url.rstrip("/")

        return f"{uipath_url}/llmopstenant_"


class JsonLinesFileExporter(SpanExporter):
    def __init__(self, file_path: str):
        self.file_path = file_path
        # Ensure the directory exists
        dir_path = os.path.dirname(self.file_path)
        if dir_path:  # Only create if there's an actual directory path
            os.makedirs(dir_path, exist_ok=True)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            dict_spans = [span.to_json(indent=None) for span in spans]

            with open(self.file_path, "a") as f:
                for span in dict_spans:
                    f.write(span + "\n")
            return SpanExportResult.SUCCESS
        except Exception as e:
            logger.error(f"Failed to export spans to {self.file_path}: {e}")
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        """Shuts down the exporter."""
        pass
