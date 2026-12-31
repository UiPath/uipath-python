"""What legacy faithfulness reads: the agent's input as evidence, and a file output once."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from uipath.eval.evaluators import LegacyFaithfulnessEvaluator
from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.models.models import (
    EvaluationResult,
    LegacyEvaluatorCategory,
    LegacyEvaluatorType,
    WorkloadExecution,
)

CRITERIA = LegacyEvaluationCriteria(expected_output="", expected_agent_behavior="")
CLAIM = {"text": "The invoice is due on 3 May.", "original_sentence": "1"}


@pytest.fixture
def evaluator() -> LegacyFaithfulnessEvaluator:
    params: dict[str, Any] = {
        "id": "faithfulness",
        "category": LegacyEvaluatorCategory.LlmAsAJudge,
        "type": LegacyEvaluatorType.Faithfulness,
        "name": "Faithfulness",
        "description": "",
        "createdAt": "2025-01-01T00:00:00Z",
        "updatedAt": "2025-01-01T00:00:00Z",
        "model": "gpt-4.1-2025-04-14",
    }
    evaluator = LegacyFaithfulnessEvaluator(**params)
    evaluator.llm = AsyncMock()
    return evaluator


async def _evaluate(
    evaluator: LegacyFaithfulnessEvaluator, agent_input: dict[str, Any] | None
) -> tuple[EvaluationResult, list[str]]:
    seen: list[str] = []

    async def stance(claim: str, context: str) -> str:
        seen.append(context)
        return "SUPPORTS" if "3 May" in context else "IRRELEVANT"

    with (
        patch.object(evaluator, "_extract_claims", AsyncMock(return_value=[CLAIM])),
        patch.object(evaluator, "_evaluate_claim_stance", stance),
    ):
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input=agent_input,
                workload_trace=[],
                workload_output="The invoice is due on 3 May.",
            ),
            CRITERIA,
        )
    return result, seen


async def test_a_fact_from_the_agents_input_is_grounded(
    evaluator: LegacyFaithfulnessEvaluator,
) -> None:
    result, seen = await _evaluate(evaluator, {"email": "Please pay by 3 May."})

    assert result.score == 100.0
    assert "Supporting Sources: Agent Input" in str(result.details)
    assert len(seen) == 1


@pytest.mark.parametrize("agent_input", [None, {}, {"email": ""}])
async def test_an_empty_input_is_not_a_source(
    evaluator: LegacyFaithfulnessEvaluator, agent_input: dict[str, Any] | None
) -> None:
    result, seen = await _evaluate(evaluator, agent_input)

    assert result.score == 0.0
    assert "No context sources" in str(result.details)
    assert seen == []


async def test_an_answer_without_claims_needs_no_source(
    evaluator: LegacyFaithfulnessEvaluator,
) -> None:
    with patch.object(evaluator, "_extract_claims", AsyncMock(return_value=[])):
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output="Hello!"
            ),
            CRITERIA,
        )

    assert result.score == 100.0


@pytest.mark.parametrize("key", ["*", "report.file"])
async def test_line_by_line_downloads_a_file_output_once(
    evaluator: LegacyFaithfulnessEvaluator, key: str
) -> None:
    uri = "urn:uipath:cas:file:orchestrator:11111111-2222-3333-4444-555555555555"
    evaluator.line_by_line_evaluation = True
    evaluator.target_output_key = key
    with (
        patch(
            "uipath.eval.evaluators.legacy_faithfulness_evaluator.download_attachment_as_string",
            return_value="first\nsecond",
        ) as download,
        patch.object(
            evaluator, "_extract_claims", AsyncMock(return_value=[])
        ) as claims,
    ):
        await evaluator.validate_and_evaluate_criteria(
            WorkloadExecution(
                agent_input={"email": "text"},
                workload_trace=[],
                workload_output=uri if key == "*" else {"report": {"file": uri}},
            ),
            CRITERIA,
        )

    assert [call.args[0] for call in claims.await_args_list] == ["first", "second"]
    download.assert_called_once()
