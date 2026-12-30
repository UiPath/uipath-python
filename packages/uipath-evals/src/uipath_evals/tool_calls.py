"""Reading the tool calls from a trace."""

import ast
import json
from collections.abc import Mapping, Sequence
from typing import Any

from .execution import Span, ToolCall, ToolOutput

TOOL_NAME_ATTR = "tool.name"
# Set on the attributes of a call that a UiPath span reports with an id, never on a span.
_NAMED_BY_ID_OR_NAME = "uipath.eval.named_by_id_or_name"


def _unsynthesized_tool_attrs(span: Span) -> Mapping[str, Any] | None:
    """Return span.attributes if this is a real tool invocation, else None."""
    attrs = span.attributes
    if (
        not attrs
        or attrs.get("tool.synthesized", False)
        or not attrs.get(TOOL_NAME_ATTR)
    ):
        return None
    return attrs


def _same_arguments(uipath_span: Span, framework_span: Span) -> bool:
    """Whether both spans of a pair hold the same tool arguments."""
    args = _parse_tool_args((uipath_span.attributes or {}).get("input"))
    raw = (framework_span.attributes or {}).get("input.value")
    # The framework reports a single text argument as the bare text.
    return args == _parse_tool_args(raw) or list(args.values()) == [raw]


def pair_with_framework_spans(
    spans: Sequence[Span],
) -> list[tuple[Span, Span]]:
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
    spans: Sequence[Span],
) -> list[Mapping[str, Any]]:
    """Return the attributes of each tool call, one entry per call.

    The two spans of a low-code agent's call become one entry, with the id and
    the named arguments of the UiPath span and the output of the framework span.
    A call that UiPath answers without the framework has only the UiPath span.
    Criteria can name either call by id or by name, so both are marked for that.
    """
    tool_spans = [s for s in spans if _unsynthesized_tool_attrs(s) is not None]
    pairs = pair_with_framework_spans(tool_spans)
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
    except (SyntaxError, ValueError, RecursionError, MemoryError):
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


def extract_tool_calls_names(spans: Sequence[Span]) -> list[str]:
    """Extract the tool call names from execution spans IN ORDER.

    Args:
        spans: The spans from workload execution.

    Returns:
        List of tool names in the order they were called.
    """
    return [str(attrs[TOOL_NAME_ATTR]) for attrs in _tool_call_attributes(spans)]


def extract_tool_calls(
    spans: Sequence[Span],
    include_args: bool = True,
) -> list[ToolCall]:
    """Extract the tool calls from execution spans.

    Args:
        spans: The spans from workload execution.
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
    # An empty object is a result too, a message always has fields.
    if not isinstance(parsed, dict) or not parsed:
        return str(output)
    if "content" in parsed:
        return parsed["content"]
    message = parsed.get("data")
    return message.get("content", "") if isinstance(message, dict) else ""


def extract_tool_calls_outputs(spans: Sequence[Span]) -> list[ToolOutput]:
    """Extract the outputs of the tool calls from execution spans.

    Args:
        spans: The spans from workload execution.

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
            output="" if final_output is None else str(final_output),
            id=tool_id,
        )
        tool_output._id_or_name = _NAMED_BY_ID_OR_NAME in attrs
        tool_calls_outputs.append(tool_output)
    return tool_calls_outputs
