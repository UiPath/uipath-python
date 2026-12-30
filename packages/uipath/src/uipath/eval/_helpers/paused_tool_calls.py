"""Tool calls that paused the run and finished after it was resumed."""

import json
from collections.abc import Hashable, Sequence

from opentelemetry.sdk.trace import ReadableSpan


def _paused(span: ReadableSpan) -> bool:
    """Whether the call stopped to wait, which LangGraph reports as an exception."""
    if "output.value" in (span.attributes or {}):
        return False
    return any(
        str((event.attributes or {}).get("exception.type", "")).endswith(
            "GraphInterrupt"
        )
        for event in span.events
    )


def _call_key(span: ReadableSpan) -> Hashable | None:
    """What a call keeps when the run is resumed, or None if the trace lacks it."""
    attrs = span.attributes or {}
    if attrs.get("openinference.span.kind") != "TOOL":
        return None
    try:
        metadata = json.loads(str(attrs.get("metadata")))
    except ValueError:
        return None
    step = metadata.get("langgraph_checkpoint_ns") if isinstance(metadata, dict) else ""
    if not step:
        return None
    # Two calls of one step share the namespace, newer versions add the call's id.
    call_id = str(metadata.get("lc_tool_call_id"))
    return step, call_id, attrs.get("tool.name"), str(attrs.get("input.value"))


def _same_attempt(span: ReadableSpan, other: ReadableSpan) -> bool:
    """Whether both ran before the same pause: each attempt has its own parent."""
    parents = [s.parent.span_id if s.parent else None for s in (span, other)]
    return parents[0] == parents[1]


def _joined(paused: ReadableSpan, resumed: ReadableSpan) -> ReadableSpan:
    """The resumed span, starting when the call was first made."""
    return ReadableSpan(
        name=resumed.name,
        context=resumed.context,
        parent=resumed.parent,
        resource=resumed.resource,
        attributes=resumed.attributes,
        events=resumed.events,
        links=resumed.links,
        kind=resumed.kind,
        status=resumed.status,
        start_time=paused.start_time,
        end_time=resumed.end_time,
        instrumentation_scope=resumed.instrumentation_scope,
    )


def join_paused_calls(spans: Sequence[ReadableSpan]) -> list[ReadableSpan]:
    """Turn the spans of a call that paused and resumed into one.

    LangGraph runs the tool again on resume, so such a call has a span without
    a result and a later one with it. A pause that never resumed stays as it is.
    """
    joined: list[ReadableSpan] = []
    waiting: dict[Hashable, list[int]] = {}
    for span in spans:
        key = _call_key(span)
        paused_at = waiting.setdefault(key, []) if key is not None else []
        position = next(
            (i for i in paused_at if not _same_attempt(joined[i], span)), None
        )
        if position is not None:
            paused_at.remove(position)
            joined[position] = _joined(joined[position], span)
        else:
            position = len(joined)
            joined.append(span)
        if _paused(span):
            paused_at.append(position)
    return joined
