"""A tool call that paused the run has one span per attempt, and is still one call.

The attributes are those openinference records for a LangGraph tool node.
"""

import json
from collections.abc import Sequence
from itertools import count
from typing import Any

import pytest
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.trace import SpanContext, Status, StatusCode

from uipath.eval._helpers.evaluators_helpers import (
    extract_tool_calls,
    extract_tool_calls_names,
    extract_tool_calls_outputs,
    trace_to_str,
)
from uipath.eval.runtime._spans import deserialize_span, serialize_span

PRICE = '{"price": 3}'
_span_ids = count(1000)


def _span(
    start: int,
    output: str | None = None,
    error: str | None = None,
    step: str | None = "GetPrice:1",
    call_id: str | None = None,
    item: str = "apple",
    name: str = "GetPrice",
    attempt: int | None = None,
) -> ReadableSpan:
    attributes: dict[str, Any] = {
        "openinference.span.kind": "TOOL",
        "tool.name": name,
        "input.value": item,
    }
    if step:
        metadata = {"langgraph_checkpoint_ns": step}
        if call_id:
            metadata["lc_tool_call_id"] = call_id
        attributes["metadata"] = json.dumps(metadata)
    if output is not None:
        message = {"content": output, "type": "tool", "status": "success"}
        attributes["output.value"] = json.dumps({"type": "tool", "data": message})
    paused = error is not None and error.endswith("GraphInterrupt")
    return ReadableSpan(
        name=name,
        context=SpanContext(1, next(_span_ids), False),
        # Each attempt of a step has its own parent, shared by the calls it makes.
        parent=SpanContext(1, start + 1 if attempt is None else attempt, False),
        start_time=start * 10**9,
        end_time=(start + 1) * 10**9,
        attributes=attributes,
        events=[Event("exception", {"exception.type": error})] if error else [],
        status=Status(
            StatusCode.ERROR if error and not paused else StatusCode.OK,
        ),
    )


def _paused(start: int, **kwargs: Any) -> ReadableSpan:
    return _span(start, error="langgraph.errors.GraphInterrupt", **kwargs)


def _outputs(spans: Sequence[ReadableSpan]) -> list[str]:
    """The result of each call, read by the tool call evaluators."""
    outputs = [output.output for output in extract_tool_calls_outputs(spans)]
    history = trace_to_str(spans)
    assert len(extract_tool_calls_names(spans)) == len(outputs)
    assert len(extract_tool_calls(spans)) == len(outputs)
    assert history.count("Agent Selected 1 Tool(s)") == len(outputs)
    assert history.count("Tool Call Response") == len(outputs)
    return outputs


def test_a_paused_call_that_resumed_is_one_call() -> None:
    spans = [_paused(0), _span(60, PRICE)]
    assert _outputs(spans) == [PRICE]
    assert "GetPrice:\n{}" not in trace_to_str(spans)


def test_spans_saved_while_the_run_was_paused_are_joined() -> None:
    saved = deserialize_span(json.loads(json.dumps(serialize_span(_paused(0)))))
    assert _outputs([saved, _span(60, PRICE)]) == [PRICE]


def test_a_call_that_paused_twice_is_one_call() -> None:
    assert _outputs([_paused(0), _paused(60), _span(90, PRICE)]) == [PRICE]


def test_two_real_calls_with_the_same_arguments_stay_two() -> None:
    first = [_paused(0), _span(10, PRICE)]
    second = [_paused(20, step="GetPrice:2"), _span(30, "4", step="GetPrice:2")]
    assert _outputs([*first, *second]) == [PRICE, "4"]
    assert _outputs([_span(0, PRICE), _span(10, PRICE)]) == [PRICE, PRICE]


@pytest.mark.parametrize("ids", [("c0", "c1"), (None, None)], ids=["ids", "no ids"])
class TestTwoCallsOfOneStepWithTheSameArguments:
    def _paused_pair(self, ids: tuple[Any, Any], attempt: int) -> list[ReadableSpan]:
        return [_paused(attempt, call_id=i, attempt=attempt) for i in ids]

    def test_both_resumed(self, ids: tuple[Any, Any]) -> None:
        resumed = [
            _span(60, output, call_id=call_id, attempt=60)
            for call_id, output in zip(ids, (PRICE, "4"), strict=True)
        ]
        assert _outputs([*self._paused_pair(ids, 1), *resumed]) == [PRICE, "4"]

    def test_only_one_resumed(self, ids: tuple[Any, Any]) -> None:
        paused = self._paused_pair(ids, 1)
        resumed = _span(60, PRICE, call_id=ids[0], attempt=60)
        assert _outputs([*paused, resumed]) == [PRICE, ""]
        paused_again = _paused(60, call_id=ids[1], attempt=60)
        assert _outputs([*paused, resumed, paused_again]) == [PRICE, ""]

    def test_none_resumed(self, ids: tuple[Any, Any]) -> None:
        assert _outputs(self._paused_pair(ids, 1)) == ["", ""]


def test_a_call_that_never_came_back_stays_visible() -> None:
    assert _outputs([_paused(0)]) == [""]
    assert "GetPrice:\n{}" in trace_to_str([_paused(0)])
    later = _span(60, PRICE, step="GetPrice:2")
    assert _outputs([_paused(0), later]) == ["", PRICE]


@pytest.mark.parametrize("empty", ["", "{}"])
def test_a_real_empty_answer_stays(empty: str) -> None:
    spans = [_span(0, empty), _span(60, PRICE)]
    assert _outputs(spans) == [empty, PRICE]
    assert _outputs([_paused(0), _span(60, empty)]) == [empty]


def test_a_failed_call_and_its_retry_stay_two() -> None:
    assert _outputs([_span(0, error="ValueError"), _span(60, PRICE)]) == ["", PRICE]


def test_a_call_that_failed_after_the_pause_is_one_failed_call() -> None:
    assert _outputs([_paused(0), _span(60, error="ValueError")]) == [""]


@pytest.mark.parametrize("step", [None, ""])
def test_a_trace_that_does_not_name_the_step_is_not_changed(step: str | None) -> None:
    spans = [_paused(0, step=step), _span(60, PRICE, step=step)]
    assert _outputs(spans) == ["", PRICE]


def test_a_paused_call_keeps_its_place_and_the_time_it_was_made() -> None:
    spans = [
        _paused(0),
        _span(10, "7", step="GetStock:1", name="GetStock"),
        _span(60, PRICE),
    ]
    assert extract_tool_calls_names(spans) == ["GetPrice", "GetStock"]
    first, last = trace_to_str([spans[0]]), trace_to_str(spans)
    assert last.splitlines()[0] == first.splitlines()[0]


def test_the_uipath_span_of_a_paused_call_names_its_arguments() -> None:
    uipath = ReadableSpan(
        name="Tool call - GetPrice",
        start_time=0,
        end_time=61 * 10**9,
        attributes={
            "uipath.custom_instrumentation": True,
            "tool.name": "GetPrice",
            "input": '{"item": "apple"}',
            "output": PRICE,
        },
    )
    spans = [_paused(0), _span(60, PRICE), uipath]
    assert _outputs(spans) == [PRICE]
    assert [call.args for call in extract_tool_calls(spans)] == [{"item": "apple"}]
    assert 'Arguments: {"item": "apple"}' in trace_to_str(spans)
