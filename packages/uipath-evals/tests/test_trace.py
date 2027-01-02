"""Reading a trace, and the evaluators that score its tool calls."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from uipath_evals.evaluators.base import BaseEvaluator
from uipath_evals.evaluators.tool_call_args import ToolCallArgsEvaluator
from uipath_evals.evaluators.tool_call_count import ToolCallCountEvaluator
from uipath_evals.evaluators.tool_call_order import ToolCallOrderEvaluator
from uipath_evals.evaluators.tool_call_output import ToolCallOutputEvaluator
from uipath_evals.execution import WorkloadExecution
from uipath_evals.tool_calls import (
    extract_tool_calls,
    extract_tool_calls_names,
    extract_tool_calls_outputs,
)
from uipath_evals.trace_text import trace_to_str


def span(start: int, **attributes: Any) -> SimpleNamespace:
    return SimpleNamespace(
        name="span",
        attributes={k.replace("__", "."): v for k, v in attributes.items()},
        context=SimpleNamespace(span_id=start, trace_id=1),
        kind=None,
        start_time=start * 1_000_000_000,
        end_time=(start + 1) * 1_000_000_000,
    )


TRACE = [
    span(1, tool__name="search", input__value='{"q": "a"}', output__value="found"),
    span(3, tool__name="save", input__value="{'id': 2}", output__value="ok"),
    span(5, other="not a tool"),
]


def test_the_calls_of_a_trace() -> None:
    assert extract_tool_calls_names(TRACE) == ["search", "save"]
    assert [c.args for c in extract_tool_calls(TRACE)] == [{"q": "a"}, {"id": 2}]
    assert [o.output for o in extract_tool_calls_outputs(TRACE)] == ["found", "ok"]


def test_a_low_code_call_with_two_spans_is_one_call() -> None:
    trace = [
        span(
            1,
            tool__name="search",
            tool__id="t1",
            input='{"q": "a"}',
            uipath__custom_instrumentation=True,
        ),
        span(
            1,
            tool__name="search",
            input__value="a",
            output__value='{"content": "found"}',
            openinference__span__kind="TOOL",
        ),
    ]
    (call,) = extract_tool_calls(trace)
    assert (call.id, call.args, call.id_or_name) == ("t1", {"q": "a"}, True)
    assert extract_tool_calls_outputs(trace)[0].output == "found"


@pytest.mark.parametrize("value", ["not a dict", "[1]", 3, None])
def test_arguments_that_are_not_an_object_are_empty(value: Any) -> None:
    (call,) = extract_tool_calls([span(1, tool__name="a", input__value=value)])
    assert call.args == {}


def test_a_trace_as_text_has_the_calls_in_order() -> None:
    text = trace_to_str(TRACE)
    assert text.index("search") < text.index("save")


SEARCH = {"name": "search", "args": {"q": "a"}}


@pytest.mark.parametrize(
    ("evaluator", "right", "wrong"),
    [
        (
            ToolCallOrderEvaluator,
            {"toolCallsOrder": ["search", "save"]},
            {"toolCallsOrder": ["other"]},
        ),
        (
            ToolCallCountEvaluator,
            {"toolCallsCount": {"search": ["==", 1]}},
            {"toolCallsCount": {"search": [">", 1]}},
        ),
        (
            ToolCallArgsEvaluator,
            {"toolCalls": [SEARCH]},
            {"toolCalls": [SEARCH | {"args": {"q": "b"}}]},
        ),
        (
            ToolCallOutputEvaluator,
            {"toolOutputs": [{"name": "search", "output": "found"}]},
            {"toolOutputs": [{"name": "search", "output": "lost"}]},
        ),
    ],
)
def test_a_tool_call_evaluator_tells_right_from_wrong(
    evaluator: type[BaseEvaluator[Any, Any, Any]], right: Any, wrong: Any
) -> None:
    scorer = evaluator.model_validate({"id": "1", "evaluatorConfig": {}})
    execution = WorkloadExecution(
        agent_input={}, workload_output="", workload_trace=TRACE
    )

    def score(criteria: Any) -> Any:
        return asyncio.run(
            scorer.validate_and_evaluate_criteria(execution, criteria)
        ).score

    assert score(right) == 1
    assert score(wrong) == 0
