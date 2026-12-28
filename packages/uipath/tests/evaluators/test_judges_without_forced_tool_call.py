"""Every judge and the tool simulation score with a model that rejects a forced tool call."""

import json
from typing import Any

import httpx
import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval.evaluators import (
    LegacyContextPrecisionEvaluator,
    LegacyFaithfulnessEvaluator,
)
from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.mocks._structured_output import generate_structured_output
from uipath.eval.models.models import (
    ErrorEvaluationResult,
    LegacyEvaluatorCategory,
    LegacyEvaluatorType,
    NumericEvaluationResult,
    WorkloadExecution,
)
from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.chat import UiPathLlmChatService
from uipath.platform.chat._model_capabilities import _reset_cache
from uipath.platform.errors import EnrichedException

MODEL = "claude-sonnet-5-5"
ANSWERS: dict[str, dict[str, Any]] = {
    "submit_evaluation": {"score": 80, "justification": "Close enough."},
    "submit_context_precision_evaluation": {"relevancies": [{"relevancy_score": 80}]},
    "claim_selection": {"sentences": ["Paris is the capital."]},
    "claim_disambiguation": {
        "disambiguated": [{"original": "Paris", "disambiguated": "Paris"}]
    },
    "claim_decomposition": {"claims": [{"claim": "Paris", "original_sentence": "1"}]},
    "claim_stance_evaluation": {"stance": "SUPPORTS"},
    "submit_tool_response": {"response": {"city": "Paris"}},
}


async def _gateway(_method: str, endpoint: Any, *, answer: bool = True, **kwargs: Any):
    if "discovery" in str(endpoint):
        return httpx.Response(200, json=[])
    body = kwargs["json"]
    if body["tool_choice"]["type"] != "auto":
        request = httpx.Request("POST", "https://example.com")
        text = 'tool_choice: type "tool" and "any" are not supported for this model.'
        response = httpx.Response(400, text=text, request=request)
        raise EnrichedException(
            httpx.HTTPStatusError("400", request=request, response=response)
        )
    name = body["tools"][0]["name"]
    call = {"id": "1", "name": name, "arguments": ANSWERS[name]}
    message = {"content": "Fine.", "tool_calls": [call] if answer else None}
    return httpx.Response(
        200,
        json={
            "id": "1",
            "object": "chat.completion",
            "created": 1,
            "model": MODEL,
            "choices": [{"index": 0, "message": message}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
    )


async def _silent_gateway(*args: Any, **kwargs: Any):
    return await _gateway(*args, answer=False, **kwargs)


@pytest.fixture(autouse=True)
def clear_cache():
    _reset_cache()
    yield
    _reset_cache()


def _service(gateway: Any) -> UiPathLlmChatService:
    service = UiPathLlmChatService(
        config=UiPathApiConfig(base_url="https://example.com", secret="s"),
        execution_context=UiPathExecutionContext(),
    )
    service.request_async = gateway  # type: ignore
    return service


def _legacy(kind: LegacyEvaluatorType, **extra: Any) -> dict[str, Any]:
    return {
        "id": "judge",
        "name": "Judge",
        "description": "",
        "category": LegacyEvaluatorCategory.LlmAsAJudge,
        "type": kind,
        "model": MODEL,
        "targetOutputKey": "*",
        "createdAt": "",
        "updatedAt": "",
        **extra,
    }


def _coded(type_id: str, prompt: str) -> dict[str, Any]:
    config = {"name": "Judge", "model": MODEL, "prompt": prompt}
    return {
        "version": "1.0",
        "id": "judge",
        "evaluatorTypeId": type_id,
        "evaluatorConfig": config,
    }


OUTPUT_PROMPT = "Compare {{ActualOutput}} with {{ExpectedOutput}}"
RUN_PROMPT = "Compare {{AgentRunHistory}} with {{ExpectedAgentBehavior}}"
JUDGES: dict[str, dict[str, Any]] = {
    "output": _coded("uipath-llm-judge-output-semantic-similarity", OUTPUT_PROMPT),
    "trajectory": _coded("uipath-llm-judge-trajectory-similarity", RUN_PROMPT),
    "legacy output": _legacy(LegacyEvaluatorType.Custom, prompt=OUTPUT_PROMPT),
    "legacy trajectory": {
        **_legacy(LegacyEvaluatorType.Trajectory, prompt=RUN_PROMPT),
        "category": LegacyEvaluatorCategory.Trajectory,
    },
    "faithfulness": _legacy(LegacyEvaluatorType.Faithfulness),
    "context precision": _legacy(LegacyEvaluatorType.ContextPrecision),
}


GROUNDING: dict[str, Any] = {
    "faithfulness": LegacyFaithfulnessEvaluator,
    "context precision": LegacyContextPrecisionEvaluator,
}


async def _evaluate(name: str, gateway: Any) -> Any:
    evaluator: Any = (
        GROUNDING[name](**JUDGES[name])
        if name in GROUNDING
        else EvaluatorFactory.create_evaluator(JUDGES[name])
    )
    service = _service(gateway)
    if hasattr(evaluator, "llm_service"):
        evaluator.llm_service = service.chat_completions
    else:
        evaluator.llm = service
    output = {"answer": "Paris is the capital."}
    documents = {"documents": [{"id": "1", "text": "Paris is the capital of France."}]}
    span = ReadableSpan(
        name="search",
        attributes={
            "openinference.span.kind": "RETRIEVER",
            "input.value": "capital of France",
            "output.value": json.dumps(documents),
        },
    )
    behavior = "Answers with the capital"
    run = WorkloadExecution(
        agent_input={"question": "What is the capital of France?"},
        workload_output=output,
        workload_trace=[span],
        expected_agent_behavior=behavior,
    )
    criteria: Any = {"expectedAgentBehavior": behavior}
    if name == "output":
        criteria = {"expectedOutput": output}
    if name not in ("output", "trajectory"):
        criteria = LegacyEvaluationCriteria(
            expected_output=output, expected_agent_behavior=behavior
        )
        return await evaluator.evaluate(run, criteria)
    return await evaluator.validate_and_evaluate_criteria(run, criteria)


@pytest.mark.parametrize("name", JUDGES)
async def test_judge_scores(name: str) -> None:
    result = await _evaluate(name, _gateway)

    assert isinstance(result, NumericEvaluationResult), result
    expected = {"output": 0.8, "trajectory": 0.8, "faithfulness": 100}
    assert result.score == expected.get(name, 80)


@pytest.mark.parametrize("name", JUDGES)
async def test_judge_that_never_calls_the_tool_is_an_error(name: str) -> None:
    result = await _evaluate(name, _silent_gateway)

    assert isinstance(result, ErrorEvaluationResult), result
    assert "answered without a tool call" in str(result.details)


@pytest.mark.parametrize("name", ["output", "legacy output"])
async def test_a_score_inside_the_justification_is_still_read(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = 'Close enough.</justification>\n<parameter name="score">80'
    monkeypatch.setitem(ANSWERS, "submit_evaluation", {"justification": text})

    result = await _evaluate(name, _gateway)

    assert isinstance(result, NumericEvaluationResult), result
    assert result.score == (0.8 if name == "output" else 80)


async def test_tool_simulation_answers() -> None:
    schema = {"type": "object", "properties": {"city": {"type": "string"}}}
    result = await generate_structured_output(
        _service(_gateway),
        [{"role": "user", "content": "Simulate"}],
        schema=schema,
        response_format_name="OutputSchema",
        description="Return the response",
        completion_kwargs={"model": MODEL},
    )
    assert result == {"city": "Paris"}
