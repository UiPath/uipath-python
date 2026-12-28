"""A tool that returned 0, False, [] or {} did return something."""

import uuid
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval._helpers.evaluators_helpers import (
    extract_tool_calls_outputs,
    trace_to_str,
)
from uipath.eval.evaluators.tool_call_output_evaluator import ToolCallOutputEvaluator
from uipath.eval.mocks._llm_mocker import LLMMocker
from uipath.eval.models.models import WorkloadExecution

EMPTY_LOOKING = [(0, "0"), (0.0, "0.0"), (False, "False"), ([], "[]"), ({}, "{}")]


def _tool_span(**attributes: Any) -> ReadableSpan:
    span = ReadableSpan(name="lookup", start_time=0, end_time=1)
    # A trace read back from the platform holds JSON values, which OTel would drop.
    span._attributes = {"tool.name": "lookup", "input.value": "{}", **attributes}
    return span


def _output(**attributes: Any) -> str:
    return extract_tool_calls_outputs([_tool_span(**attributes)])[0].output


@pytest.mark.parametrize(("value", "text"), EMPTY_LOOKING)
def test_result_keeps_its_text(value: Any, text: str) -> None:
    assert _output(**{"output.value": value}) == text
    assert _output(**{"output.value": {"content": value}}) == text
    assert _output(**{"output.value": {"data": {"content": value}}}) == text
    assert _output(output=value) == text


def test_empty_object_as_json_text_keeps_its_text() -> None:
    assert _output(**{"output.value": "{}"}) == "{}"


def test_stored_null_reads_as_none() -> None:
    assert _output(**{"output.value": None}) == "None"


@pytest.mark.parametrize(
    "attributes",
    [
        {},
        {"output.value": ""},
        {"output.value": {"content": None}},
        {"output.value": {"content": ""}},
        {"output": None},
    ],
)
def test_missing_result_is_empty(attributes: dict[str, Any]) -> None:
    assert _output(**attributes) == ""


@pytest.mark.parametrize(("value", "text"), EMPTY_LOOKING)
@pytest.mark.parametrize("expects_empty", [False, True])
async def test_tool_call_output_score(
    value: Any, text: str, expects_empty: bool
) -> None:
    evaluator = ToolCallOutputEvaluator.model_validate(
        {"id": str(uuid.uuid4()), "evaluatorConfig": {"name": "Tool output"}}
    )
    result = await evaluator.validate_and_evaluate_criteria(
        WorkloadExecution(
            agent_input={},
            workload_output={},
            workload_trace=[_tool_span(**{"output.value": value})],
        ),
        {"tool_outputs": [{"name": "lookup", "output": "" if expects_empty else text}]},
    )
    assert result.score == (0.0 if expects_empty else 1.0)


@pytest.mark.parametrize(("value", "text"), EMPTY_LOOKING)
def test_histories_show_the_result(value: Any, text: str) -> None:
    span = _tool_span(**{"output.value": value})
    assert f"Tool Call Response - lookup:\n{text}\n" in trace_to_str([span])
    assert f"Output: {text}\n" in LLMMocker.spans_to_llm_context([span])
