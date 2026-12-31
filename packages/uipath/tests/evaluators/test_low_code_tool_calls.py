"""Tool call evaluators on low-code agent traces, where one call has two spans."""

import json
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval._helpers.evaluators_helpers import (
    extract_tool_calls,
    extract_tool_calls_names,
)
from uipath.eval.evaluators.base_evaluator import BaseEvaluator
from uipath.eval.evaluators.tool_call_args_evaluator import ToolCallArgsEvaluator
from uipath.eval.evaluators.tool_call_count_evaluator import ToolCallCountEvaluator
from uipath.eval.evaluators.tool_call_order_evaluator import ToolCallOrderEvaluator
from uipath.eval.evaluators.tool_call_output_evaluator import ToolCallOutputEvaluator
from uipath.eval.models import WorkloadExecution


def _call(
    name: str,
    start: int,
    tool_id: str | None = None,
    framework_input: str = '{"item": "apple"}',
    result: str = '{"price": 3}',
) -> list[ReadableSpan]:
    """The UiPath span and the framework span of one tool call."""
    uipath: dict[str, Any] = {
        "uipath.custom_instrumentation": True,
        "tool.name": name,
        "input": '{"item": "apple"}',
        "output": result,
    }
    if tool_id:
        uipath["tool.id"] = tool_id
    framework = {
        "openinference.span.kind": "TOOL",
        "tool.name": name,
        "input.value": framework_input,
        # A LangChain tool message, as openinference writes it since 0.1.62.
        "output.value": json.dumps(
            {
                "type": "tool",
                "data": {"content": result, "type": "tool", "status": "success"},
            }
        ),
    }
    return [
        ReadableSpan(
            name=name, start_time=start + 1, end_time=start + 8, attributes=framework
        ),
        ReadableSpan(
            name=f"Tool call - {name}",
            start_time=start,
            end_time=start + 9,
            attributes=uipath,
        ),
    ]


async def _score(
    evaluator: type[BaseEvaluator[Any, Any, Any]],
    criteria: dict[str, Any],
    spans: list[ReadableSpan],
) -> float:
    instance = evaluator.model_validate(
        {"id": "e", "evaluatorConfig": {"name": "e", "strict": True}}
    )
    result = await instance.validate_and_evaluate_criteria(
        WorkloadExecution(agent_input={}, workload_output={}, workload_trace=spans),
        criteria,
    )
    assert isinstance(result.score, float)
    return result.score


@pytest.mark.parametrize(
    ("tool_id", "key"),
    [(None, "GetPrice"), ("id1", "id1"), ("id1", "GetPrice")],
    ids=["no id", "by id", "by name"],
)
class TestOneCallWithTwoSpans:
    async def test_count(self, tool_id: str | None, key: str) -> None:
        spans = _call("GetPrice", 0, tool_id)
        for expected, score in ((1, 1.0), (2, 0.0)):
            criteria = {"toolCallsCount": {key: ("==", expected)}}
            assert await _score(ToolCallCountEvaluator, criteria, spans) == score

    async def test_order(self, tool_id: str | None, key: str) -> None:
        spans = [*_call("GetPrice", 0, tool_id), *_call("GetStock", 20)]
        for order, score in (([key, "GetStock"], 1.0), (["GetStock", key], 0.0)):
            criteria = {"toolCallsOrder": order}
            assert await _score(ToolCallOrderEvaluator, criteria, spans) == score

    @pytest.mark.parametrize("framework_input", ['{"item": "apple"}', "apple"])
    async def test_args(
        self, tool_id: str | None, key: str, framework_input: str
    ) -> None:
        spans = _call("GetPrice", 0, tool_id, framework_input)
        for calls, score in ((1, 1.0), (2, 0.0)):
            criteria = {"toolCalls": [{"name": key, "args": {"item": "apple"}}] * calls}
            assert await _score(ToolCallArgsEvaluator, criteria, spans) == score

    async def test_output(self, tool_id: str | None, key: str) -> None:
        spans = _call("GetPrice", 0, tool_id)
        for calls, score in ((1, 1.0), (2, 0.0)):
            criteria = {
                "toolOutputs": [{"name": key, "output": '{"price": 3}'}] * calls
            }
            assert await _score(ToolCallOutputEvaluator, criteria, spans) == score


async def test_a_criterion_with_another_id_does_not_match_by_name() -> None:
    spans = _call("GetPrice", 0, "id1")
    call = {"name": "GetPrice", "args": {"item": "apple"}}
    for tool_id, score in (("id1", 1.0), ("id2", 0.0)):
        criteria = {"toolCalls": [{**call, "id": tool_id}]}
        assert await _score(ToolCallArgsEvaluator, criteria, spans) == score


@pytest.mark.parametrize(
    "spans",
    [
        _call("GetPrice", 0, result="3"),
        _call("GetPrice", 0, result="3")[:1],
        _call("GetPrice", 0, result="3")[1:],
    ],
    ids=["two spans", "framework span", "uipath span"],
)
@pytest.mark.parametrize(("value", "score"), [("apple", 1.0), ("pear", 0.0)])
async def test_a_criterion_with_an_id_scores_a_trace_without_ids(
    spans: list[ReadableSpan], value: str, score: float
) -> None:
    tool = {"name": "GetPrice", "id": "id1"}
    args = {"toolCalls": [{**tool, "args": {"item": value}}]}
    assert await _score(ToolCallArgsEvaluator, args, spans) == score
    output = {"toolOutputs": [{**tool, "output": "3" if score else "4"}]}
    assert await _score(ToolCallOutputEvaluator, output, spans) == score


async def test_ids_of_two_tools_score_a_trace_without_ids() -> None:
    spans = [
        *_call("GetPrice", 0, result="3")[:1],
        *_call("GetStock", 20, framework_input='{"item": "pear"}', result="7")[:1],
    ]
    tools = [{"name": "GetPrice", "id": "id1"}, {"name": "GetStock", "id": "id2"}]
    for items, outputs, score in (
        (("apple", "pear"), ("3", "7"), 1.0),
        (("pear", "apple"), ("7", "3"), 0.0),
    ):
        args = [{**t, "args": {"item": i}} for t, i in zip(tools, items, strict=True)]
        assert await _score(ToolCallArgsEvaluator, {"toolCalls": args}, spans) == score
        output = [{**t, "output": o} for t, o in zip(tools, outputs, strict=True)]
        criteria = {"toolOutputs": output}
        assert await _score(ToolCallOutputEvaluator, criteria, spans) == score


class TestCriteriaThatUseBothTheNameAndTheId:
    """An older eval set can hold names, and an entry added later the id."""

    spans = [*_call("GetPrice", 0, "id1"), *_call("GetPrice", 20, "id1")]

    @pytest.mark.parametrize("order", [["GetPrice", "id1"], ["id1", "GetPrice"]])
    async def test_order(self, order: list[str]) -> None:
        criteria = {"toolCallsOrder": order}
        assert await _score(ToolCallOrderEvaluator, criteria, self.spans) == 1.0

    async def test_count(self) -> None:
        for expected, score in ((2, 1.0), (4, 0.0)):
            count = ("==", expected)
            criteria = {"toolCallsCount": {"GetPrice": count, "id1": count}}
            assert await _score(ToolCallCountEvaluator, criteria, self.spans) == score

    @pytest.mark.parametrize("by_id", [{"name": "id1"}, {"name": "Old", "id": "id1"}])
    async def test_args_and_output(self, by_id: dict[str, str]) -> None:
        keys = [{"name": "GetPrice"}, by_id]
        criteria: dict[str, Any] = {
            "toolCalls": [{**key, "args": {"item": "apple"}} for key in keys]
        }
        assert await _score(ToolCallArgsEvaluator, criteria, self.spans) == 1.0
        criteria = {"toolOutputs": [{**key, "output": '{"price": 3}'} for key in keys]}
        assert await _score(ToolCallOutputEvaluator, criteria, self.spans) == 1.0


async def test_two_real_calls_are_counted_twice() -> None:
    spans = [*_call("GetPrice", 0, "id1"), *_call("GetPrice", 2, "id1")]
    for key in ("id1", "GetPrice"):
        criteria = {"toolCallsCount": {key: ("==", 2)}}
        assert await _score(ToolCallCountEvaluator, criteria, spans) == 1.0


@pytest.mark.parametrize("key", ["id1", "GetPrice"])
async def test_call_with_only_the_uipath_span_matches_by_id_or_name(key: str) -> None:
    """An agent called over A2A runs outside the framework, which adds no span."""
    spans = _call("GetPrice", 0, "id1")[1:]
    for evaluator, criteria in (
        (ToolCallCountEvaluator, {"toolCallsCount": {key: ("==", 1)}}),
        (ToolCallOrderEvaluator, {"toolCallsOrder": [key]}),
        (
            ToolCallArgsEvaluator,
            {"toolCalls": [{"name": key, "args": {"item": "apple"}}]},
        ),
        (
            ToolCallOutputEvaluator,
            {"toolOutputs": [{"name": key, "output": '{"price": 3}'}]},
        ),
    ):
        assert await _score(evaluator, criteria, spans) == 1.0


@pytest.mark.parametrize(("key", "score"), [("id1", 1.0), ("GetPrice", 0.0)])
async def test_a_span_uipath_did_not_write_matches_by_id_only(
    key: str, score: float
) -> None:
    attributes = {"tool.name": "GetPrice", "tool.id": "id1"}
    spans = [ReadableSpan(name="GetPrice", attributes=attributes)]
    criteria = {"toolCallsCount": {key: ("==", 1)}}
    assert await _score(ToolCallCountEvaluator, criteria, spans) == score


@pytest.mark.parametrize("result", ["ok", "3", '{"content": "q"}', '{"data": {}}'])
@pytest.mark.parametrize("traced_by", ["both spans", "uipath", "framework"])
async def test_output_is_the_result_of_the_tool(result: str, traced_by: str) -> None:
    framework, uipath = _call("GetPrice", 0, result=result)
    spans = {
        "both spans": [framework, uipath],
        "uipath": [uipath],
        "framework": [framework],
    }[traced_by]
    criteria = {"toolOutputs": [{"name": "GetPrice", "output": result}]}
    assert await _score(ToolCallOutputEvaluator, criteria, spans) == 1.0


def test_extractors_return_the_call_once_with_its_id() -> None:
    spans = _call("GetPrice", 0, "id1")
    assert extract_tool_calls_names(spans) == ["GetPrice"]
    (call,) = extract_tool_calls(spans)
    assert (call.id, call.args) == ("id1", {"item": "apple"})


async def test_count_looks_up_other_spellings_only_among_names() -> None:
    # Its id and its name are the same once sanitised, and it is still one call.
    both = _call("Get_Price", 0, "Get_Price.")
    criteria = {"toolCallsCount": {"Get Price": ("==", 1)}}
    assert await _score(ToolCallCountEvaluator, criteria, both) == 1.0

    # A call that criteria can name only by id.
    by_id = ReadableSpan(
        name="Search",
        start_time=0,
        end_time=1,
        attributes={"tool.name": "Search", "tool.id": "Get_Price"},
    )
    criteria = {"toolCallsCount": {"Get Price": ("==", 0)}}
    assert await _score(ToolCallCountEvaluator, criteria, [by_id]) == 1.0
    criteria = {"toolCallsCount": {"Get_Price": ("==", 1)}}
    assert await _score(ToolCallCountEvaluator, criteria, [by_id]) == 1.0
