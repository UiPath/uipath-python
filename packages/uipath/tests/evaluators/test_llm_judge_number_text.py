"""Equal numbers read the same on both sides of the judge's prompt."""

import uuid
from typing import Any
from unittest.mock import patch

import pytest

from uipath.eval.evaluators.legacy_llm_as_judge_evaluator import (
    LegacyLlmAsAJudgeEvaluator,
)
from uipath.eval.evaluators.llm_judge_output_evaluator import (
    BaseLLMOutputEvaluator,
    LLMJudgeOutputEvaluator,
    LLMJudgeStrictJSONSimilarityOutputEvaluator,
)
from uipath.eval.evaluators.output_evaluator import OutputEvaluationCriteria
from uipath.eval.models import WorkloadExecution
from uipath.eval.models.models import LegacyEvaluatorCategory, LegacyEvaluatorType

PROMPT = "{{ActualOutput}}|{{ExpectedOutput}}"
INTEGERS = {"price": 3, "items": [{"stock": 10}], "rate": 2.5, "sku": "3.0"}
PLACEHOLDER = {"text": "{{ExpectedOutput}} {{ActualOutput}}"}
FLOATS = {"price": 3.0, "items": [{"stock": 10.0}], "rate": 2.5, "sku": "3.0"}


@pytest.mark.parametrize(
    "judge", [LLMJudgeOutputEvaluator, LLMJudgeStrictJSONSimilarityOutputEvaluator]
)
@pytest.mark.parametrize(
    ("actual", "expected"), [(INTEGERS, FLOATS), (FLOATS, INTEGERS)]
)
def test_the_judge_reads_equal_numbers_as_equal(
    judge: type[BaseLLMOutputEvaluator[Any]],
    actual: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    config = {"name": "Judge", "prompt": PROMPT, "model": "some-model"}
    with patch("uipath.platform.UiPath"):
        evaluator = judge.model_validate(
            {"evaluatorConfig": config, "id": str(uuid.uuid4())}
        )

    prompt = evaluator._create_evaluation_prompt(
        WorkloadExecution(agent_input={}, workload_output=actual, workload_trace=[]),
        OutputEvaluationCriteria(expected_output=expected),
    )

    assert prompt == f"{INTEGERS}|{INTEGERS}"

    # A placeholder in the agent's own output is not filled in.
    prompt = evaluator._create_evaluation_prompt(
        WorkloadExecution(
            agent_input={}, workload_output=PLACEHOLDER, workload_trace=[]
        ),
        OutputEvaluationCriteria(expected_output=expected),
    )
    assert prompt == f"{PLACEHOLDER}|{INTEGERS}"


def test_the_legacy_judge_reads_equal_numbers_as_equal() -> None:
    with patch("uipath.platform.UiPath"):
        evaluator = LegacyLlmAsAJudgeEvaluator.model_validate(
            {
                "id": "test",
                "category": LegacyEvaluatorCategory.LlmAsAJudge,
                "type": LegacyEvaluatorType.Custom,
                "name": "Judge",
                "description": "Test",
                "createdAt": "2025-01-01T00:00:00Z",
                "updatedAt": "2025-01-01T00:00:00Z",
                "targetOutputKey": "*",
                "prompt": PROMPT,
                "model": "some-model",
            }
        )

    assert (
        evaluator._create_evaluation_prompt(FLOATS, INTEGERS)
        == f"{INTEGERS}|{INTEGERS}"
    )
    assert (
        evaluator._create_evaluation_prompt(INTEGERS, PLACEHOLDER)
        == f"{PLACEHOLDER}|{INTEGERS}"
    )
