"""Legacy LLM judges retry a malformed submit_evaluation tool call.

Production (SRE-696579): anthropic.claude-sonnet-5 intermittently answered the
forced submit_evaluation call without the required ``score`` argument. The
legacy evaluators made a single attempt, so one malformed response became an
``error`` result scored 0.0 and dragged the run-level aggregate down.
"""

import logging
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from uipath.eval.evaluators import legacy_llm_helpers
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
from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.chat import UiPathLlmChatService
from uipath.platform.chat.llm_gateway import ChatCompletion
from uipath.platform.errors import EnrichedException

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
        self.requests: list[dict[str, Any]] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    async def chat_completions(self, **request: Any) -> Any:
        response = self._responses[min(self.calls, len(self._responses) - 1)]
        self.requests.append(request)
        return response


@pytest.fixture(autouse=True)
def _capture_judge_logs(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    # CLI setup can leave the parent uipath logger set not to propagate.
    # Capture this logger directly, with propagation off to avoid duplicates.
    logger = legacy_llm_helpers.logger
    level, propagate = logger.level, logger.propagate
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        logger.removeHandler(caplog.handler)
        logger.setLevel(level)
        logger.propagate = propagate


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
    initial, retry = llm.requests
    assert len(initial["messages"]) == 1
    assert retry["messages"][:-1] == initial["messages"]
    assert retry["messages"][-1]["role"] == "user"
    assert "submit_evaluation" in retry["messages"][-1]["content"]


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
    pytest.param({"score": True, "justification": _PAYLOAD}, id="boolean"),
    pytest.param({"score": float("nan"), "justification": _PAYLOAD}, id="nan"),
    pytest.param({"score": float("inf"), "justification": _PAYLOAD}, id="positive-inf"),
    pytest.param(
        {"score": float("-inf"), "justification": _PAYLOAD}, id="negative-inf"
    ),
    pytest.param({"score": 101, "justification": _PAYLOAD}, id="above-range"),
    pytest.param({"score": -1, "justification": _PAYLOAD}, id="below-range"),
    pytest.param({"score": _PAYLOAD, "justification": _PAYLOAD}, id="nonnumeric"),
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
@pytest.mark.parametrize(
    ("arguments", "justification"),
    [
        ({"score": 78}, ""),
        ({"score": 78, "justification": None}, "None"),
        ({"score": "78", "justification": ["part"]}, "['part']"),
        ({"score": 78, "justification": {"part": "a"}}, "{'part': 'a'}"),
    ],
)
async def test_numeric_score_survives_an_absent_or_nonstring_explanation(
    make: Any, arguments: dict[str, Any], justification: str
) -> None:
    llm = _ScriptedLlm(arguments)

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, NumericEvaluationResult)
    assert result.score == 78.0
    assert result.details == justification
    assert llm.calls == 1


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
@pytest.mark.parametrize("status", [401, 403, 404, 429])
async def test_gateway_http_failure_exposes_only_the_numeric_status(
    make: Any, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    llm = _ScriptedLlm()
    request = httpx.Request("POST", f"https://example.invalid/{_PAYLOAD}")
    response = httpx.Response(status, request=request, text=_PAYLOAD)
    error = EnrichedException(
        httpx.HTTPStatusError(_PAYLOAD, request=request, response=response)
    )
    with patch.object(llm, "chat_completions", side_effect=error) as call:
        result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, ErrorEvaluationResult)
    assert f"Legacy judge request failed (HTTP {status})" in str(result.details)
    assert _PAYLOAD not in str(result.details)
    assert _PAYLOAD not in caplog.text
    assert call.await_count == 1


@pytest.mark.parametrize("make", EVALUATORS)
async def test_gateway_schema_rejects_non_object_without_retry(
    make: Any, caplog: pytest.LogCaptureFixture
) -> None:
    llm = _ScriptedLlm()

    # Use the actual normalized gateway response model: a non-object
    # arguments field does not survive validation as a Python response.
    def parse_gateway_response(*args: Any, **kwargs: Any) -> Any:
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
    assert isinstance(result, ErrorEvaluationResult)
    assert "finish_reason=unavailable" in str(result.details)
    assert call.await_count == 1
    assert _PAYLOAD not in caplog.text
    assert any(
        getattr(r, "judge_response_shape", None) == "rejected_by_gateway"
        for r in caplog.records
    )


@pytest.mark.parametrize(
    "finish_reason,rejected_by_gateway,second_score,expected_caps",
    [
        ("content_filter", True, 0, [4096]),
        ("content_filter", False, 0, [4096]),
        ("stop", True, 0, [4096]),
        ("stop", False, 0, [4096, 4096]),
        ("length", True, 0, [4096]),
        ("length", False, 0, [4096, 8000]),
        ("length", False, None, [4096, 8000]),
    ],
)
async def test_normalized_gateway_retry_uses_proven_finish_reason(
    finish_reason: str,
    rejected_by_gateway: bool,
    second_score: int | None,
    expected_caps: list[int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def wire_response(finish_reason: str, arguments: Any) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "synthetic",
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
                        "finish_reason": finish_reason,
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "t1",
                                    "name": "submit_evaluation",
                                    "arguments": arguments,
                                }
                            ]
                        },
                    }
                ],
            },
        )

    malformed = (
        '{"justification":"' + _PAYLOAD
        if rejected_by_gateway
        else {"justification": _PAYLOAD}
    )
    first = wire_response(finish_reason, malformed)
    second = wire_response(
        "stop", {"score": second_score} if second_score is not None else malformed
    )
    service = UiPathLlmChatService(
        config=UiPathApiConfig(base_url="https://example.invalid", secret="synthetic"),
        execution_context=UiPathExecutionContext(),
    )
    judge = _judge(_ScriptedLlm())
    judge.llm = service

    # Exercise the actual SDK serialization and response validation, while
    # stubbing discovery and every HTTP request.
    with (
        patch(
            "uipath.platform.chat._llm_gateway_service.EndpointManager.get_normalized_endpoint",
            return_value="orchestrator_/llm/api/chat/completions",
        ),
        patch(
            "uipath.platform.chat._llm_gateway_service.should_skip_temperature",
            new_callable=AsyncMock,
            return_value=False,
        ),
        patch.object(
            service,
            "request_async",
            new_callable=AsyncMock,
            side_effect=[first, second],
        ) as transport,
    ):
        result = await judge.evaluate(_EXECUTION, _CRITERIA)

    requests = [call.kwargs["json"] for call in transport.await_args_list]
    assert [body["max_tokens"] for body in requests] == expected_caps
    assert [len(body["messages"]) for body in requests] == list(
        range(1, len(expected_caps) + 1)
    )
    if len(expected_caps) == 2 and second_score is not None:
        assert isinstance(result, NumericEvaluationResult)
        assert result.score == 0.0
    else:
        assert isinstance(result, ErrorEvaluationResult)
        expected_reason = (
            "unavailable"
            if rejected_by_gateway
            else "stop"
            if len(expected_caps) == 2
            else finish_reason
        )
        assert f"finish_reason={expected_reason}" in str(result.details)
    assert _PAYLOAD not in str(result.details)
    assert _PAYLOAD not in caplog.text


@pytest.mark.parametrize("make", EVALUATORS)
@pytest.mark.parametrize("finish_reason", ["length", "max_tokens"])
async def test_truncated_response_retries_once_with_more_tokens(
    make: Any, finish_reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    llm = _ScriptedLlm(MISSING_SCORE, WELL_FORMED)
    llm._responses[0].choices[0].finish_reason = finish_reason

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, NumericEvaluationResult)
    assert result.score == 78.0
    initial, retry = llm.requests
    assert "max_tokens" not in initial
    assert retry["max_tokens"] == 8000
    assert retry["messages"][:-1] == initial["messages"]
    assert [
        r.judge_finish_reason
        for r in caplog.records
        if hasattr(r, "judge_finish_reason")
    ] == [finish_reason]


@pytest.mark.parametrize("make", EVALUATORS)
async def test_persistent_truncation_does_not_repeat_the_same_cap(make: Any) -> None:
    llm = _ScriptedLlm(MISSING_SCORE, MISSING_SCORE, WELL_FORMED)
    llm._responses[0].choices[0].finish_reason = "length"
    llm._responses[1].choices[0].finish_reason = "max_tokens"

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, ErrorEvaluationResult)
    assert "finish_reason=max_tokens" in str(result.details)
    assert llm.calls == 2
    assert llm.requests[1]["max_tokens"] == 8000


@pytest.mark.parametrize("make", EVALUATORS)
async def test_content_filter_is_not_retried(make: Any) -> None:
    llm = _ScriptedLlm(MISSING_SCORE, WELL_FORMED)
    llm._responses[0].choices[0].finish_reason = "content_filter"

    result = await make(llm).evaluate(_EXECUTION, _CRITERIA)

    assert isinstance(result, ErrorEvaluationResult)
    assert "finish_reason=content_filter" in str(result.details)
    assert llm.calls == 1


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
