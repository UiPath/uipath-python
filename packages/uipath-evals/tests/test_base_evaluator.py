"""An evaluator that is built on this package only."""

import asyncio
from typing import Any

import pytest

from uipath_evals.errors import UiPathEvaluationError
from uipath_evals.evaluators.base import BaseEvaluator
from uipath_evals.evaluators.models import (
    BaseEvaluationCriteria,
    BaseEvaluatorConfig,
    BaseEvaluatorJustification,
)
from uipath_evals.execution import WorkloadExecution
from uipath_evals.results import (
    BooleanEvaluationResult,
    ErrorEvaluationResult,
    EvaluationResult,
    EvaluationResultDto,
)


class LengthCriteria(BaseEvaluationCriteria):
    longest: int


class LengthConfig(BaseEvaluatorConfig[LengthCriteria]):
    name: str = "Length"


class LengthEvaluator(BaseEvaluator[LengthCriteria, LengthConfig, str]):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "length"

    async def evaluate(
        self, workload_execution: WorkloadExecution, evaluation_criteria: LengthCriteria
    ) -> EvaluationResult:
        if not workload_execution.workload_output:
            raise ValueError("no output")
        length = len(str(workload_execution.workload_output))
        return BooleanEvaluationResult(score=length <= evaluation_criteria.longest)


def evaluator(**config: Any) -> LengthEvaluator:
    return LengthEvaluator.model_validate({"id": "1", "evaluatorConfig": config})


def score(output: str, criteria: Any, **config: Any) -> EvaluationResult:
    execution = WorkloadExecution(
        agent_input={}, workload_output=output, workload_trace=[]
    )
    return asyncio.run(
        evaluator(**config).validate_and_evaluate_criteria(execution, criteria)
    )


@pytest.mark.parametrize(("output", "expected"), [("abc", True), ("abcd", False)])
def test_it_scores_the_row(output: str, expected: bool) -> None:
    result = score(output, {"longest": 3})
    assert result.score is expected
    assert result.evaluation_time is not None


def test_a_row_without_criteria_uses_the_default() -> None:
    result = score("abcd", None, defaultEvaluationCriteria={"longest": 9})
    assert result.score is True


def test_an_error_becomes_a_result() -> None:
    result = score("", {"longest": 3})
    assert isinstance(result, ErrorEvaluationResult)
    assert "no output" in str(result.details)


def test_wrong_criteria_are_refused() -> None:
    with pytest.raises(UiPathEvaluationError, match="valid integer"):
        score("abc", {"longest": "many"})


def test_the_types_give_the_schemas() -> None:
    schema = LengthEvaluator.generate_json_type()
    assert schema["evaluatorTypeId"] == "length"
    assert "longest" in schema["evaluationCriteriaSchema"]["properties"]


def test_the_score_of_a_run_is_the_mean() -> None:
    results = [EvaluationResultDto(score=s) for s in (1.0, 0.0)]
    assert evaluator().reduce_scores(results) == 0.5


class ComparingEvaluator(
    BaseEvaluator[LengthCriteria, LengthConfig, BaseEvaluatorJustification]
):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "comparing"

    async def evaluate(
        self, workload_execution: WorkloadExecution, evaluation_criteria: LengthCriteria
    ) -> EvaluationResult:
        return BooleanEvaluationResult(score=True)


VALUES = {"expected": 1, "actual": 2}


@pytest.mark.parametrize("value", [VALUES, BaseEvaluatorJustification(**VALUES)])
def test_a_justification_can_be_values(value: Any) -> None:
    comparing = ComparingEvaluator.model_validate({"id": "1", "evaluatorConfig": {}})
    assert comparing.validate_justification(value).actual == 2
    assert "actual" in comparing.get_justification_schema()["properties"]


def test_values_are_required_when_the_justification_has_them() -> None:
    comparing = ComparingEvaluator.model_validate({"id": "1", "evaluatorConfig": {}})
    with pytest.raises(UiPathEvaluationError, match="None is not allowed"):
        comparing.validate_justification(None)


@pytest.mark.parametrize(("value", "text"), [(None, ""), (3, "3")])
def test_a_justification_can_be_text(value: Any, text: str) -> None:
    assert evaluator().validate_justification(value) == text


def test_details_that_are_not_a_justification_are_none() -> None:
    justification = BaseEvaluatorJustification(**VALUES)
    assert BaseEvaluatorJustification.try_from(justification) is justification
    assert BaseEvaluatorJustification.try_from(VALUES) == justification
    assert BaseEvaluatorJustification.try_from({"score": 1}) is None
    assert BaseEvaluatorJustification.try_from("text") is None


def test_a_config_for_other_criteria_is_refused() -> None:
    class OtherCriteria(BaseEvaluationCriteria):
        words: int

    class MixedEvaluator(BaseEvaluator[OtherCriteria, LengthConfig, str]):
        @classmethod
        def get_evaluator_id(cls) -> str:
            return "mixed"

        async def evaluate(
            self,
            workload_execution: WorkloadExecution,
            evaluation_criteria: OtherCriteria,
        ) -> EvaluationResult:
            return BooleanEvaluationResult(score=True)

    with pytest.raises(UiPathEvaluationError, match="matching T and C"):
        MixedEvaluator.model_validate({"id": "1", "evaluatorConfig": {}})


@pytest.mark.parametrize("no_type", [None, type(None)])
def test_an_evaluator_can_have_no_justification(no_type: Any) -> None:
    class SilentEvaluator(BaseEvaluator[LengthCriteria, LengthConfig, no_type]):
        @classmethod
        def get_evaluator_id(cls) -> str:
            return "silent"

        async def evaluate(
            self,
            workload_execution: WorkloadExecution,
            evaluation_criteria: LengthCriteria,
        ) -> EvaluationResult:
            return BooleanEvaluationResult(score=True)

    silent = SilentEvaluator.model_validate({"id": "1", "evaluatorConfig": {}})
    assert silent.validate_justification("too long") is None
    assert silent.get_justification_schema() == {"type": "null"}
