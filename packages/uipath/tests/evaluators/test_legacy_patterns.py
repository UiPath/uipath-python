"""Exercise persisted numeric Agent Builder assertions via the SDK factory."""

from typing import Any

import pytest

from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.models.models import ErrorEvaluationResult, WorkloadExecution


async def evaluate(
    kind: int, actual: Any, expected: Any, **config: Any
) -> bool | ErrorEvaluationResult:
    judge = EvaluatorFactory.create_evaluator(
        {
            "id": "match",
            "name": "Match",
            "description": "",
            "category": 0,
            "type": kind,
            "targetOutputKey": "result",
            "createdAt": "2026-01-01",
            "updatedAt": "2026-01-01",
            **config,
        }
    )
    result = await judge.evaluate(
        WorkloadExecution(
            agent_input={}, workload_trace=[], workload_output={"result": actual}
        ),
        LegacyEvaluationCriteria(
            expected_output={"result": expected} if expected is not None else None,
            expected_agent_behavior="",
        ),
    )
    if isinstance(result, ErrorEvaluationResult):
        return result
    assert isinstance(result.score, bool)
    return result.score


@pytest.mark.asyncio
async def test_contains() -> None:
    assert await evaluate(2, "Invoice", "voice") is True
    assert await evaluate(2, "Invoice", "invoice") is False
    assert await evaluate(2, [1, 2], 2) is True
    assert await evaluate(2, [1], True) is False
    assert await evaluate(2, "Invoice", None, value="absent", isNegated=True) is True
    assert isinstance(await evaluate(2, 42, "42"), ErrorEvaluationResult)


@pytest.mark.asyncio
async def test_regex() -> None:
    assert await evaluate(3, "Invoice 42", r"\d+$") is True
    assert await evaluate(3, "Invoice 42", "^Invoice", isNegated=True) is False
    assert await evaluate(3, "Invoice", None, value="^Inv") is True
    assert isinstance(await evaluate(3, "Invoice", "["), ErrorEvaluationResult)
    assert isinstance(await evaluate(3, "Invoice", None), ErrorEvaluationResult)
