"""Legacy LLM judges retry a malformed submit_evaluation tool call.

Production (SRE-696579): anthropic.claude-sonnet-5 intermittently answered the
forced submit_evaluation call without the required ``score`` argument. The
legacy evaluators made a single attempt, so one malformed response became an
``error`` result scored 0.0 and dragged the run-level aggregate down.
"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.legacy_llm_as_judge_evaluator import (
    LegacyLlmAsAJudgeEvaluator,
)
from uipath.eval.evaluators.legacy_trajectory_evaluator import (
    LegacyTrajectoryEvaluator,
)
from uipath.eval.models.models import (
    ErrorEvaluationResult,
    LegacyEvaluatorCategory,
    LegacyEvaluatorType,
    NumericEvaluationResult,
    WorkloadExecution,
)

MODEL = "anthropic.claude-sonnet-5"
MISSING_SCORE = {"justification": "Both outputs convey the same core message."}
WELL_FORMED = {"justification": "Semantically equivalent.", "score": 78}


def _response(arguments: dict[str, Any]) -> Any:
    tool_call = SimpleNamespace(
        id="call_1", name="submit_evaluation", arguments=arguments
    )
    message = SimpleNamespace(content=None, tool_calls=[tool_call])
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class _ScriptedLlm:
    """Stands in for UiPathLlmChatService, replaying one response per call."""

    def __init__(self, *arguments: dict[str, Any]) -> None:
        self._responses = [_response(a) for a in arguments]
        self.calls = 0

    async def chat_completions(self, **_: Any) -> Any:
        response = self._responses[min(self.calls, len(self._responses) - 1)]
        self.calls += 1
        return response


def _base_params(category: LegacyEvaluatorCategory) -> dict[str, Any]:
    return {
        "id": "c0eefd60",
        "category": category,
        "type": LegacyEvaluatorType.Custom,
        "name": "Semantic similarity",
        "description": "",
        "createdAt": "2026-11-03T00:00:00Z",
        "updatedAt": "2026-11-03T00:00:00Z",
        "targetOutputKey": "*",
    }


def _judge(llm: _ScriptedLlm) -> LegacyLlmAsAJudgeEvaluator:
    with patch("uipath.platform.UiPath"):
        evaluator = LegacyLlmAsAJudgeEvaluator(
            **_base_params(LegacyEvaluatorCategory.LlmAsAJudge),
            prompt="Expected: {{ExpectedOutput}}\nActual: {{ActualOutput}}",
            model=MODEL,
        )
    evaluator.llm = llm  # type: ignore[assignment]
    return evaluator


def _trajectory(llm: _ScriptedLlm) -> LegacyTrajectoryEvaluator:
    with patch("uipath.platform.UiPath"):
        evaluator = LegacyTrajectoryEvaluator(
            **_base_params(LegacyEvaluatorCategory.Trajectory),
            prompt="Behavior: {{ExpectedAgentBehavior}}\nRun: {{AgentRunHistory}}",
            model=MODEL,
        )
    evaluator.llm = llm  # type: ignore[assignment]
    return evaluator


_EXECUTION = WorkloadExecution(
    agent_input={"question": "How do I enroll in eStatements?"},
    workload_output={"answer": "Use the web browser."},
    workload_trace=[],
    expected_agent_behavior="Explains eStatements enrollment.",
)
_CRITERIA = LegacyEvaluationCriteria.model_validate(
    {
        "expectedOutput": {"answer": "Enroll via the web browser."},
        "expectedAgentBehavior": "Explains eStatements enrollment.",
    }
)

EVALUATORS = [
    pytest.param(_judge, id="llm-as-judge"),
    pytest.param(_trajectory, id="trajectory"),
]


@pytest.mark.parametrize("make", EVALUATORS)
async def test_missing_score_once_is_retried_and_scored(make: Any) -> None:
    llm = _ScriptedLlm(MISSING_SCORE, WELL_FORMED)

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, NumericEvaluationResult), result.details
    assert result.score == 78.0
    assert llm.calls == 2


@pytest.mark.parametrize("make", EVALUATORS)
async def test_persistent_missing_score_still_errors(make: Any) -> None:
    llm = _ScriptedLlm(MISSING_SCORE)

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, ErrorEvaluationResult)
    assert f"Missing 'score' in tool call arguments from model {MODEL}" in str(
        result.details
    )
    assert llm.calls == 3


@pytest.mark.parametrize("make", EVALUATORS)
async def test_well_formed_first_response_makes_one_call(make: Any) -> None:
    llm = _ScriptedLlm(WELL_FORMED)

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, NumericEvaluationResult)
    assert llm.calls == 1


async def test_malformed_arguments_are_logged_at_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = _ScriptedLlm(MISSING_SCORE, WELL_FORMED)

    with caplog.at_level("WARNING"):
        await _judge(llm).evaluate(_EXECUTION, _CRITERIA)

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("attempt 1/3" in m and "justification" in m for m in warnings), warnings
