import asyncio
from typing import Any

import pytest

from uipath_evals.evaluators.tracking import track_evaluation_metrics
from uipath_evals.renamed_keyword import (
    accepts_old_keyword,
    execution_keyword,
)
from uipath_evals.results import NumericEvaluationResult


@accepts_old_keyword
def _new(workload_trace: Any) -> Any:
    return workload_trace


@accepts_old_keyword
async def _new_async(workload_execution: Any) -> Any:
    return workload_execution


def _old(agent_execution: Any) -> Any:
    return agent_execution


def test_the_old_keywords_reach_a_function_with_the_new_name() -> None:
    old: dict[str, Any] = {"agent_trace": 1}
    with pytest.warns(FutureWarning, match="agent_trace= is deprecated"):
        assert _new(**old) == 1
    old = {"agent_execution": 2}
    with pytest.warns(FutureWarning):
        assert asyncio.run(_new_async(**old)) == 2


def test_an_evaluator_with_the_old_name_keeps_it() -> None:
    assert execution_keyword(_old) == "agent_execution"
    assert execution_keyword(_new_async) == "workload_execution"
    assert accepts_old_keyword(_old)(agent_execution=3) == 3


def test_evaluate_takes_the_old_keyword() -> None:
    @track_evaluation_metrics
    async def evaluate(workload_execution: Any) -> NumericEvaluationResult:
        return NumericEvaluationResult(score=workload_execution)

    old: dict[str, Any] = {"agent_execution": 0.5}
    with pytest.warns(FutureWarning):
        assert asyncio.run(evaluate(**old)).score == 0.5
