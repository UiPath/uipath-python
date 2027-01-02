import pickle
from collections.abc import Callable
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from uipath_evals.aggregators import AggregatorSpec, FScoreAggregatorSpec
from uipath_evals.errors import UiPathEvaluationError, UiPathEvaluationErrorCategory
from uipath_evals.execution import ToolCall, ToolOutput, WorkloadExecution
from uipath_evals.results import (
    BooleanEvaluationResult,
    ErrorEvaluationResult,
    EvaluationResult,
    EvaluationResultDto,
    NumericEvaluationResult,
)


def span() -> SimpleNamespace:
    return SimpleNamespace(
        name="tool", attributes={}, context=None, kind=None, start_time=1, end_time=2
    )


def test_an_execution_takes_any_object_with_the_shape_of_a_span() -> None:
    trace = [span()]
    execution = WorkloadExecution(
        agent_input={}, workload_output="done", workload_trace=trace
    )
    assert execution.workload_trace[0] is trace[0]


@pytest.mark.parametrize("wrap", [tuple, iter])
def test_a_trace_is_always_a_list(wrap: Callable[[list[Any]], Any]) -> None:
    execution = WorkloadExecution(
        agent_input={}, workload_output="done", workload_trace=wrap([span()])
    )
    assert isinstance(execution.workload_trace, list)


@pytest.mark.parametrize("field", list(vars(span())))
def test_an_object_that_misses_a_field_is_not_a_span(field: str) -> None:
    incomplete = span()
    delattr(incomplete, field)
    with pytest.raises(ValidationError, match="Span"):
        WorkloadExecution(
            agent_input={}, workload_output="done", workload_trace=[incomplete]
        )


@pytest.mark.parametrize("trace", ["spans", {"a": 1}, None])
def test_a_trace_that_is_not_a_list_is_refused(trace: Any) -> None:
    with pytest.raises(ValidationError):
        WorkloadExecution(agent_input={}, workload_output="", workload_trace=trace)


@pytest.mark.parametrize("copy", [deepcopy, lambda c: pickle.loads(pickle.dumps(c))])
def test_a_copied_tool_call_can_still_be_named_the_same_way(
    copy: Callable[[ToolCall], ToolCall],
) -> None:
    call = ToolCall(name="search", args={})
    call._id_or_name = True
    assert copy(call).id_or_name


def test_a_tool_call_does_not_save_how_it_can_be_named() -> None:
    call = ToolCall(name="search", args={}, id="1")
    output = ToolOutput(name="search", output="", id="1")
    call._id_or_name = output._id_or_name = True
    assert call.id_or_name and output.id_or_name
    assert call.model_dump() == {"name": "search", "args": {}, "id": "1"}


def test_an_error_result_keeps_the_code_of_the_error() -> None:
    error = UiPathEvaluationError(
        "BAD_INPUT", "Bad input", "No such field", UiPathEvaluationErrorCategory.USER
    )
    info = ErrorEvaluationResult.from_exception(error).error_info
    assert info and info.model_dump() == error.as_dict
    assert info.code == "Python.BAD_INPUT"
    other = ErrorEvaluationResult.from_exception(ValueError("x")).error_info
    assert other and other.code == "Python.EVALUATOR_FAILED"


@pytest.mark.parametrize(
    ("result", "score"),
    [
        (BooleanEvaluationResult(score=True), 100),
        (BooleanEvaluationResult(score=False), 0),
        (NumericEvaluationResult(score=0.5), 0.5),
        (ErrorEvaluationResult(), 0),
    ],
)
def test_a_result_as_a_dto(result: EvaluationResult, score: float) -> None:
    dto = EvaluationResultDto.from_evaluation_result(result)
    assert dto.model_dump(by_alias=True) == {"score": score, "evaluationTime": None}


def test_a_dto_keeps_the_fields_of_typed_details() -> None:
    result = NumericEvaluationResult(score=1.0, details=ToolCall(name="a", args={}))
    details = EvaluationResultDto.from_evaluation_result(result).details
    assert details == {"name": "a", "args": {}, "id": None}


def test_the_type_of_an_aggregator_picks_its_model() -> None:
    spec = TypeAdapter(AggregatorSpec).validate_python(
        {"type": "fscore", "averaging": "macro", "fValue": 2}
    )
    assert spec == FScoreAggregatorSpec(averaging="macro", f_value=2)
