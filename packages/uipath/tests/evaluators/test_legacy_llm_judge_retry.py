"""Legacy LLM judges retry a malformed submit_evaluation tool call.

Production (SRE-696579): anthropic.claude-sonnet-5 intermittently answered the
forced submit_evaluation call without the required ``score`` argument. The
legacy evaluators made a single attempt, so one malformed response became an
``error`` result scored 0.0 and dragged the run-level aggregate down.
"""

import logging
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
from uipath.platform.chat.llm_gateway import ChatCompletion

MODEL = "anthropic.claude-sonnet-5"
MISSING_SCORE = {"justification": "Both outputs convey the same core message."}
WELL_FORMED = {"justification": "Semantically equivalent.", "score": 78}


def _response(arguments: Any, finish_reason: str | None = "tool_calls") -> Any:
    tool_call = SimpleNamespace(
        id="call_1", name="submit_evaluation", arguments=arguments
    )
    message = SimpleNamespace(content=None, tool_calls=[tool_call])
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)]
    )


class _ScriptedLlm:
    """Stands in for UiPathLlmChatService, replaying one response per call."""

    def __init__(self, *arguments: Any) -> None:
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


@pytest.fixture(autouse=True)
def _capture_helper_logs(caplog: pytest.LogCaptureFixture):
    # setup_logging() in other tests stops uipath propagation, so capture directly.
    log = logging.getLogger("uipath.eval.evaluators.legacy_llm_helpers")
    level, propagate = log.level, log.propagate
    log.setLevel(logging.DEBUG)
    log.propagate = False
    log.addHandler(caplog.handler)
    yield
    log.removeHandler(caplog.handler)
    log.setLevel(level)
    log.propagate = propagate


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
    assert "Missing 'score' in tool call arguments after 3 attempt(s)" in str(
        result.details
    )
    assert llm.calls == 3


@pytest.mark.parametrize("make", EVALUATORS)
async def test_well_formed_first_response_makes_one_call(make: Any) -> None:
    llm = _ScriptedLlm(WELL_FORMED)

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, NumericEvaluationResult)
    assert llm.calls == 1


_PAYLOAD = "DONOTLOG_fake_synthetic_payload"
_ZERO = {"score": 0, "justification": "Valid zero"}
_INVALID = [
    pytest.param({"justification": _PAYLOAD}, id="missing-score"),
    pytest.param({"score": 10}, id="missing-justification"),
    pytest.param({"score": True, "justification": _PAYLOAD}, id="boolean"),
    pytest.param({"score": float("nan"), "justification": _PAYLOAD}, id="nan"),
    pytest.param({"score": float("inf"), "justification": _PAYLOAD}, id="positive-inf"),
    pytest.param(
        {"score": float("-inf"), "justification": _PAYLOAD}, id="negative-inf"
    ),
    pytest.param({"score": 101, "justification": _PAYLOAD}, id="above-range"),
    pytest.param({"score": -1, "justification": _PAYLOAD}, id="below-range"),
    pytest.param({"score": _PAYLOAD, "justification": _PAYLOAD}, id="nonnumeric"),
    pytest.param(
        {"score": 10, "justification": {"field": _PAYLOAD}}, id="invalid-justification"
    ),
    pytest.param([_PAYLOAD], id="non-object"),
]


@pytest.mark.parametrize("make", EVALUATORS)
@pytest.mark.parametrize("invalid", _INVALID)
async def test_invalid_is_retried_and_preserves_a_valid_zero(
    make: Any, invalid: Any
) -> None:
    llm = _ScriptedLlm(invalid, _ZERO)

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, NumericEvaluationResult)
    assert result.score == 0.0
    assert llm.calls == 2


@pytest.mark.parametrize("make", EVALUATORS)
async def test_malformed_response_does_not_log_or_return_payload(
    make: Any, caplog: pytest.LogCaptureFixture
) -> None:
    llm = _ScriptedLlm(
        {"score": _PAYLOAD, "justification": _PAYLOAD, _PAYLOAD: _PAYLOAD}
    )
    llm._responses[0].choices[0].finish_reason = _PAYLOAD
    with caplog.at_level("DEBUG"):
        result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, ErrorEvaluationResult)
    assert "Non-numeric score" in str(result.details)
    assert _PAYLOAD not in str(result.details)
    assert _PAYLOAD not in caplog.text
    records = [r for r in caplog.records if hasattr(r, "judge_attempt")]
    assert [vars(r)["judge_attempt"] for r in records] == [1, 2, 3]
    assert all(vars(r)["judge_max_attempts"] == 3 for r in records)
    assert all(vars(r)["judge_finish_reason"] == "unknown" for r in records)
    assert all(vars(r)["judge_response_shape"] == "object" for r in records)


@pytest.mark.parametrize("make", EVALUATORS)
async def test_transport_failure_is_not_retried_or_exposed(
    make: Any, caplog: pytest.LogCaptureFixture
) -> None:
    llm = _ScriptedLlm()
    with patch.object(llm, "chat_completions", side_effect=OSError(_PAYLOAD)) as call:
        result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, ErrorEvaluationResult)
    assert "Legacy judge request failed" in str(result.details)
    assert _PAYLOAD not in str(result.details)
    assert _PAYLOAD not in caplog.text
    assert call.await_count == 1


@pytest.mark.parametrize("make", EVALUATORS)
async def test_transport_failure_keeps_type_and_status(make: Any) -> None:
    error = RuntimeError(_PAYLOAD)
    error.status_code = 429  # type: ignore[attr-defined]
    llm = _ScriptedLlm()
    with patch.object(llm, "chat_completions", side_effect=error):
        result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, ErrorEvaluationResult)
    assert "(RuntimeError, status=429)" in str(result.details)
    assert _PAYLOAD not in str(result.details)


@pytest.mark.parametrize("make", EVALUATORS)
async def test_gateway_schema_rejects_non_object_before_helper_and_retries(
    make: Any, caplog: pytest.LogCaptureFixture
) -> None:
    llm = _ScriptedLlm()

    # Use the actual normalized gateway response model: a non-object
    # arguments field does not survive validation as a Python response.
    def parse_gateway_response(*args: Any, **kwargs: Any) -> Any:
        if call.await_count > 1:
            return _response(_ZERO)
        return ChatCompletion.model_validate(
            {
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": MODEL,
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "t1",
                                    "name": "submit_evaluation",
                                    "arguments": [_PAYLOAD],
                                }
                            ]
                        },
                    }
                ],
            }
        )

    with patch.object(
        llm, "chat_completions", side_effect=parse_gateway_response
    ) as call:
        result = await make(llm).evaluate(_EXECUTION, _CRITERIA)
    assert isinstance(result, NumericEvaluationResult), result.details
    assert result.score == 0.0
    assert call.await_count == 2
    assert _PAYLOAD not in caplog.text
    assert any(
        getattr(r, "judge_response_shape", None) == "rejected_by_gateway"
        for r in caplog.records
    )


async def test_finish_reason_does_not_conflate_truncation_with_normal_stop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = _ScriptedLlm(MISSING_SCORE, MISSING_SCORE, WELL_FORMED)
    llm._responses[0].choices[0].finish_reason = "length"
    llm._responses[1].choices[0].finish_reason = "stop"
    result = await _judge(llm).evaluate(_EXECUTION, _CRITERIA)
    assert isinstance(result, NumericEvaluationResult)
    assert [
        vars(r)["judge_finish_reason"]
        for r in caplog.records
        if hasattr(r, "judge_finish_reason")
    ] == ["length", "stop"]


@pytest.mark.parametrize("make", EVALUATORS)
async def test_unrelated_gateway_schema_error_is_not_retried(make: Any) -> None:
    llm = _ScriptedLlm()

    def parse_gateway_response(*args: Any, **kwargs: Any) -> Any:
        return ChatCompletion.model_validate({"id": [_PAYLOAD]})

    with patch.object(
        llm, "chat_completions", side_effect=parse_gateway_response
    ) as call:
        result = await make(llm).evaluate(_EXECUTION, _CRITERIA)
    assert isinstance(result, ErrorEvaluationResult)
    assert "Legacy judge response validation failed" in str(result.details)
    assert _PAYLOAD not in str(result.details)
    assert call.await_count == 1
