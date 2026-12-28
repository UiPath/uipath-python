import ast
import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan
from uipath_evals.scoring.tool_match import calls_match as _calls_match
from uipath_evals.scoring.tool_match import count_tool_calls_by_name_and_id
from uipath_evals.scoring.tool_match import match_key as _match_key
from uipath_evals.scoring.tool_match import sanitize_tool_name as _sanitize_tool_name
from uipath_evals.scoring.tool_order import tool_calls_order_score_with_ids
from uipath_evals.scoring.tool_scores import (
    tool_calls_args_score,
    tool_calls_count_score,
    tool_calls_output_score,
)

from ..models import (
    ToolCall,
    ToolOutput,
)
from .renamed_keyword import accepts_old_keyword

__all__ = [
    "_calls_match",
    "_match_key",
    "_sanitize_tool_name",
    "count_tool_calls_by_name_and_id",
    "extract_tool_calls",
    "extract_tool_calls_names",
    "extract_tool_calls_outputs",
    "tool_calls_args_score",
    "tool_calls_count_score",
    "tool_calls_order_score",
    "tool_calls_order_score_with_ids",
    "tool_calls_output_score",
    "trace_to_str",
]

TOOL_NAME_ATTR = "tool.name"
# Set on the attributes of a call that a UiPath span reports with an id, never on a span.
_NAMED_BY_ID_OR_NAME = "uipath.eval.named_by_id_or_name"


def _unsynthesized_tool_attrs(span: ReadableSpan) -> Mapping[str, Any] | None:
    """Return span.attributes if this is a real tool invocation, else None."""
    attrs = span.attributes
    if (
        not attrs
        or attrs.get("tool.synthesized", False)
        or not attrs.get(TOOL_NAME_ATTR)
    ):
        return None
    return attrs


def _same_arguments(uipath_span: ReadableSpan, framework_span: ReadableSpan) -> bool:
    """Whether both spans of a pair hold the same tool arguments."""
    args = _parse_tool_args((uipath_span.attributes or {}).get("input"))
    raw = (framework_span.attributes or {}).get("input.value")
    # The framework reports a single text argument as the bare text.
    return args == _parse_tool_args(raw) or list(args.values()) == [raw]


def _pair_with_framework_spans(
    spans: Sequence[ReadableSpan],
) -> list[tuple[ReadableSpan, ReadableSpan]]:
    """Pair each UiPath tool span with the framework span of the same call.

    Low-code agents trace each tool call twice: in a UiPath span, and in the
    span of the framework (OpenInference), which holds `input.value`. A span is
    in at most one pair, so a call that has only one span is in none.
    """
    candidates = []
    for span in spans:
        attrs = span.attributes or {}
        if not attrs.get("uipath.custom_instrumentation") or "input.value" in attrs:
            continue
        for other in spans:
            other_attrs = other.attributes or {}
            if (
                other_attrs.get("openinference.span.kind") == "TOOL"
                and other_attrs.get(TOOL_NAME_ATTR) == attrs.get(TOOL_NAME_ATTR)
                and (other.start_time or 0) <= (span.end_time or 0)
                and (span.start_time or 0) <= (other.end_time or 0)
            ):
                distance = abs((other.start_time or 0) - (span.start_time or 0))
                rank = (not _same_arguments(span, other), distance)
                candidates.append((rank, span, other))

    pairs = []
    paired: set[int] = set()
    for _, span, other in sorted(candidates, key=lambda candidate: candidate[0]):
        if id(span) not in paired and id(other) not in paired:
            paired.update((id(span), id(other)))
            pairs.append((span, other))
    return pairs


def _tool_call_attributes(
    spans: Sequence[ReadableSpan],
) -> list[Mapping[str, Any]]:
    """Return the attributes of each tool call, one entry per call.

    The two spans of a low-code agent's call become one entry, with the id and
    the named arguments of the UiPath span and the output of the framework span.
    A call that UiPath answers without the framework has only the UiPath span.
    Criteria can name either call by id or by name, so both are marked for that.
    """
    tool_spans = [s for s in spans if _unsynthesized_tool_attrs(s) is not None]
    pairs = _pair_with_framework_spans(tool_spans)
    reported_by_framework = {id(span) for span, _ in pairs}
    uipath_span_of = {id(other): span for span, other in pairs}

    calls: list[Mapping[str, Any]] = []
    for span in tool_spans:
        if id(span) in reported_by_framework:
            continue
        attrs = dict(span.attributes or {})
        if (uipath_span := uipath_span_of.get(id(span))) is not None:
            uipath_attrs = uipath_span.attributes or {}
            if uipath_attrs.get("input"):
                attrs["input.value"] = uipath_attrs["input"]
            tool_id = _tool_id_from(uipath_attrs)
            if tool_id is not None:
                attrs["tool.id"] = tool_id
                attrs[_NAMED_BY_ID_OR_NAME] = True
        elif attrs.get("uipath.custom_instrumentation") and _tool_id_from(attrs):
            attrs[_NAMED_BY_ID_OR_NAME] = True
        calls.append(attrs)
    return calls


def _parse_tool_args(input_value: Any) -> dict[str, Any]:
    """Coerce a span's `input.value` into a dict of tool args.

    Tries JSON first (handles `true`/`false`/`null` and double-quoted keys),
    falls back to `ast.literal_eval` for Python literal syntax (single-quoted
    dict repr). Returns `{}` for non-dict parsed values or any parse failure.
    """
    if isinstance(input_value, dict):
        return input_value
    if not isinstance(input_value, str):
        return {}
    try:
        try:
            parsed = json.loads(input_value)
        except ValueError:  # JSONDecodeError is a ValueError
            parsed = ast.literal_eval(input_value)
    except (SyntaxError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _tool_id_from(attrs: Mapping[str, Any]) -> str | None:
    """Return the span's `tool.id` as a string when present, else None.

    Uses `is not None` (not truthiness) so an id of 0 or '' isn't dropped.
    """
    tool_id = attrs.get("tool.id")
    return str(tool_id) if tool_id is not None else None


def _build_tool_call(attrs: Mapping[str, Any], include_args: bool) -> ToolCall:
    """Build a ToolCall from the attributes of a tool call."""
    # UiPath's own spans name the arguments without ".value".
    raw_args = attrs.get("input.value", attrs.get("input", {}))
    call = ToolCall(
        name=str(attrs[TOOL_NAME_ATTR]),
        args=_parse_tool_args(raw_args) if include_args else {},
        id=_tool_id_from(attrs),
    )
    call._id_or_name = _NAMED_BY_ID_OR_NAME in attrs
    return call


def extract_tool_calls_names(spans: Sequence[ReadableSpan]) -> list[str]:
    """Extract the tool call names from execution spans IN ORDER.

    Args:
        spans: List of ReadableSpan objects from workload execution.

    Returns:
        List of tool names in the order they were called.
    """
    return [str(attrs[TOOL_NAME_ATTR]) for attrs in _tool_call_attributes(spans)]


def extract_tool_calls(
    spans: Sequence[ReadableSpan],
    include_args: bool = True,
) -> list[ToolCall]:
    """Extract the tool calls from execution spans.

    Args:
        spans: List of ReadableSpan objects from workload execution.
        include_args: When False, skip parsing `input.value` and return
            ToolCall objects with `args={}`. Use for evaluators that only
            need name/id (count, order) — avoids a parse per span on large
            traces.

    Returns:
        List of tool calls with their arguments.
    """
    return [
        _build_tool_call(attrs, include_args) for attrs in _tool_call_attributes(spans)
    ]


def _framework_tool_output(output: Any) -> Any:
    """Return the result of a tool from the `output.value` of a framework span.

    An object holds the result in `content`, at the top level or, in a serialized
    LangChain message, under `data`. Any other value is the result itself.
    """
    parsed = output
    if isinstance(output, str):
        try:
            parsed = json.loads(output)
        except ValueError:  # JSONDecodeError is a ValueError
            return output
    if not isinstance(parsed, dict):
        return output
    if "content" in parsed:
        return parsed["content"]
    message = parsed.get("data")
    return message.get("content", "") if isinstance(message, dict) else ""


def extract_tool_calls_outputs(spans: Sequence[ReadableSpan]) -> list[ToolOutput]:
    """Extract the outputs of the tool calls from execution spans.

    Args:
        spans: List of ReadableSpan objects from workload execution.

    Returns:
        List of tool calls outputs.
    """
    tool_calls_outputs = []
    for attrs in _tool_call_attributes(spans):
        tool_name = str(attrs[TOOL_NAME_ATTR])
        tool_id = _tool_id_from(attrs)
        if "output.value" in attrs:
            final_output = _framework_tool_output(attrs["output.value"])
        else:
            # UiPath's own spans hold the plain result, without ".value".
            final_output = attrs.get("output", "")

        tool_output = ToolOutput(
            name=tool_name,
            output=str(final_output) if final_output else "",
            id=tool_id,
        )
        tool_output._id_or_name = _NAMED_BY_ID_OR_NAME in attrs
        tool_calls_outputs.append(tool_output)
    return tool_calls_outputs


def _format_workload_output(workload_output: dict[str, Any] | str) -> str:
    """Render a workload's own output for the run-history string."""
    if isinstance(workload_output, str):
        return workload_output
    try:
        return json.dumps(workload_output, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(workload_output)


def tool_calls_order_score(
    actual_tool_calls_names: Sequence[str],
    expected_tool_calls_names: Sequence[str],
    strict: bool = False,
) -> tuple[float, dict[str, Any]]:
    """The function calculates a score based on LCS applied to the order of the tool calls.

    It calculates the longest common subsequence between the actual tool calls
    and the expected tool calls and returns the ratio of the LCS length to the number of
    expected calls.

    Args:
        actual_tool_calls_names: List of tool names in the actual order
        expected_tool_calls_names: List of tool names in the expected order
        strict: If True, the function will return 0 if the actual calls do not match the expected calls exactly

    Returns:
        tuple[float, dict]: Ratio of the LCS length to the number of expected, and the justification dict
    """
    justification = {
        "actual": str(list(actual_tool_calls_names)),
        "expected": str(list(expected_tool_calls_names)),
        "lcs": [],
    }

    # Handle empty cases
    if not expected_tool_calls_names and not actual_tool_calls_names:
        return 1.0, justification
    elif not expected_tool_calls_names or not actual_tool_calls_names:
        return 0.0, justification

    # Handle exact match
    if expected_tool_calls_names == actual_tool_calls_names:
        justification["lcs"] = list(actual_tool_calls_names)
        return 1.0, justification

    # Handle strict mode - only perfect matches allowed
    if strict:
        return 0.0, justification

    # Calculate LCS with full DP table for efficient reconstruction
    m, n = len(actual_tool_calls_names), len(expected_tool_calls_names)
    dp = [[0] * (n + 1) for _ in range(m + 1)]

    # Build DP table - O(m*n)
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if actual_tool_calls_names[i - 1] == expected_tool_calls_names[j - 1]:
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])

    # Reconstruct LCS - O(m+n)
    lcs = []
    i, j = m, n
    while i > 0 and j > 0:
        if actual_tool_calls_names[i - 1] == expected_tool_calls_names[j - 1]:
            lcs.append(actual_tool_calls_names[i - 1])
            i -= 1
            j -= 1
        elif dp[i - 1][j] > dp[i][j - 1]:
            i -= 1
        else:
            j -= 1

    lcs.reverse()  # Reverse to get correct order
    lcs_length = len(lcs)
    justification["lcs"] = lcs
    return lcs_length / n, justification


@accepts_old_keyword
def trace_to_str(
    workload_trace: Sequence[ReadableSpan],
    workload_output: dict[str, Any] | str | None = None,
) -> str:
    """Convert OTEL spans to a platform-style workload run history string.

    Creates a similar structure to LangChain message processing but using OTEL spans.
    Tool spans (spans with 'tool.name' attribute) are rendered as the trajectory;
    the workload's own output is appended as a final "Agent Output" block.

    LLM spans are deliberately not rendered — they carry the full system prompt
    and would swamp the judge's context. `workload_output` is the workload's
    answer, so it is passed in rather than recovered from the trace.

    Args:
        workload_trace: List of ReadableSpan objects from the workload execution
        workload_output: The workload's own output. Omit it to render the tool
            calls alone.

    Returns:
        String representation of the workload run history in platform format
    """
    platform_history = []
    seen_tool_calls = set()

    pairs = _pair_with_framework_spans(workload_trace)
    reported_by_framework = {id(span) for span, _ in pairs}
    # The UiPath span names every argument, the framework's may hold only a value.
    arguments_by_span = {
        id(other): span.attributes["input"]
        for span, other in pairs
        if span.attributes and span.attributes.get("input")
    }

    for span in workload_trace:
        if span.attributes and (tool_name := span.attributes.get(TOOL_NAME_ATTR)):
            if id(span) in reported_by_framework:
                continue

            # Get span timing information
            start_time = span.start_time
            end_time = span.end_time

            # Convert nanoseconds to datetime if needed
            if isinstance(start_time, int):
                start_timestamp = datetime.fromtimestamp(start_time / 1e9)
            else:
                start_timestamp = start_time  # type:ignore

            if isinstance(end_time, int):
                end_timestamp = datetime.fromtimestamp(end_time / 1e9)
            else:
                end_timestamp = end_time  # type:ignore

            timestamp_str = (
                start_timestamp.strftime("%Y-%m-%d %H:%M:%S") if start_timestamp else ""
            )

            # Get tool call information
            # UiPath's own spans name these without ".value".
            tool_args: Any = arguments_by_span.get(
                id(span),
                span.attributes.get("input.value", span.attributes.get("input", {})),
            )
            tool_result = str(
                span.attributes.get("output.value", span.attributes.get("output", {}))
            ).strip()

            span_id = (
                span.context.span_id
                if span.context
                else str(hash(f"{tool_name}_{timestamp_str}"))
            )

            # De-duplicate tool calls based on span ID
            if span_id in seen_tool_calls:
                continue
            seen_tool_calls.add(span_id)

            # Add tool selection (equivalent to AIMessage with tool_calls)
            platform_history.append(f"[{timestamp_str}] LLM Response:")
            platform_history.append("  Agent Selected 1 Tool(s):")
            platform_history.append("")
            platform_history.append(f"  Tool: {tool_name}")
            platform_history.append(f"  Arguments: {str(tool_args)}")
            platform_history.append("")

            # Add tool response (equivalent to ToolMessage)
            end_timestamp_str = (
                end_timestamp.strftime("%Y-%m-%d %H:%M:%S")
                if end_timestamp
                else timestamp_str
            )
            platform_history.append(
                f"[{end_timestamp_str}] Tool Call Response - {tool_name}:"
            )
            platform_history.append(f"{tool_result}")
            platform_history.append("")

    if workload_output is not None:
        platform_history.append("Agent Output:")
        platform_history.append(_format_workload_output(workload_output))
        platform_history.append("")

    return "\n".join(platform_history)
