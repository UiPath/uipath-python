"""A trace as text, for a judge to read."""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from .execution import Span
from .renamed_keyword import accepts_old_keyword
from .tool_calls import TOOL_NAME_ATTR, pair_with_framework_spans


def _format_workload_output(workload_output: dict[str, Any] | str) -> str:
    """Render a workload's own output for the run-history string."""
    if isinstance(workload_output, str):
        return workload_output
    try:
        return json.dumps(workload_output, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(workload_output)


@accepts_old_keyword
def trace_to_str(
    workload_trace: Sequence[Span],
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
        workload_trace: The spans from the workload execution
        workload_output: The workload's own output. Omit it to render the tool
            calls alone.

    Returns:
        String representation of the workload run history in platform format
    """
    platform_history = []
    seen_tool_calls = set()

    pairs = pair_with_framework_spans(workload_trace)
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
