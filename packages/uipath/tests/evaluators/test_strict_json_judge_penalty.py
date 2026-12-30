"""The strict JSON judge records its final score, not the penalty it sent."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from uipath.eval.evaluators.llm_judge_output_evaluator import (
    LLMJudgeOutputEvaluator,
    LLMJudgeStrictJSONSimilarityOutputEvaluator,
)
from uipath.eval.models import WorkloadExecution

# The end of the two answers in AE-3856.
FIRST = "Total penalty=66.67. Final score=100-66.67=33.33."
SECOND = "Total penalty = 66.67. Final score = 100 - 66.67 = 33.33."


async def _score(
    justification: str,
    sent: float,
    judge: type[Any] = LLMJudgeStrictJSONSimilarityOutputEvaluator,
    **config: Any,
) -> float:
    evaluator = judge.model_validate(
        {"id": "judge", "evaluatorConfig": {"name": "j", "model": "m", **config}}
    )
    call = SimpleNamespace(arguments={"score": sent, "justification": justification})
    message = SimpleNamespace(content=None, tool_calls=[call])
    evaluator.llm_service = AsyncMock(
        return_value=SimpleNamespace(choices=[SimpleNamespace(message=message)])
    )
    result = await evaluator.evaluate(
        WorkloadExecution(
            agent_input={},
            workload_trace=[],
            workload_output={"price": 4, "stock": 10, "warehouse": {"city": "Lima"}},
        ),
        evaluator.validate_evaluation_criteria(
            {
                "expectedOutput": {
                    "price": 3,
                    "stock": 10,
                    "warehouse": {"city": "Oslo"},
                }
            }
        ),
    )
    assert evaluator.llm_service.await_count == 1
    return result.score


@pytest.mark.parametrize("sent", [66.67, 67])
@pytest.mark.parametrize(
    "justification",
    [
        FIRST,
        SECOND,
        "**Final score:** 100 \u2212 66.67 = **33.33** (minimum 0)",
        "Final score: 100 - 50 = 50. I missed a key. Final score: 100 - 66.67 = 33.33",
    ],
)
async def test_a_penalty_sent_as_the_score_is_replaced(
    justification: str, sent: float
) -> None:
    assert await _score(justification, sent) == 0.33


@pytest.mark.parametrize(
    ("justification", "sent", "recorded"),
    [
        (FIRST, 33.33, 0.33),
        (FIRST, 33, 0.33),
        # Not the penalty, so nothing says which number is right.
        (FIRST, 80, 0.8),
        ("Total penalty = 66.67.", 66.67, 0.67),
        ("Final score: 100 - 50 = 50", 50, 0.5),
        ("Final score: 100 - 66.67 = 40", 66.67, 0.67),
        ("Final score: 100 - 66.67 = 33.33. Final score: 66.67", 66.67, 0.67),
        ("Two of three fields differ, so 67.", 67, 0.67),
    ],
)
async def test_any_other_answer_keeps_its_score(
    justification: str, sent: float, recorded: float
) -> None:
    assert await _score(justification, sent) == recorded


async def test_a_custom_prompt_keeps_its_scores() -> None:
    prompt = "Give 100 when nothing matches. {{ActualOutput}} {{ExpectedOutput}}"
    answer = "Two of three keys differ, a penalty of 66.67."
    assert await _score(answer, 66.67, prompt=prompt) == 0.67


async def test_other_judges_keep_their_scores() -> None:
    assert await _score(FIRST, 66.67, LLMJudgeOutputEvaluator) == 0.67
