"""Gemini rejects an array parameter that does not say what its items are."""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from pytest_mock import MockerFixture

from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.models.models import WorkloadExecution
from uipath.platform.chat import UiPathLlmChatService

ANSWERS = {
    "claim_selection": {"sentences": ["The total is 120 USD."]},
    "claim_disambiguation": {"disambiguated": [{"number": 1, "disambiguated": "a"}]},
    "claim_decomposition": {"sentences": [{"number": 1, "claims": ["a"]}]},
    "claim_stance_evaluation": {"stance": "SUPPORTS"},
    "submit_context_precision_evaluation": {"relevancies": [{"relevancy_score": 90}]},
}


@pytest.mark.parametrize(("kind", "arrays"), [(8, 1), (9, 3)])
async def test_array_items_reach_the_gateway(
    kind: int, arrays: int, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UIPATH_URL", "https://example.com/org/tenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "test")
    # Without it, the service sends real requests to find its endpoint.
    monkeypatch.setenv("UIPATH_LLM_SERVICE", "agenthub")
    sent: list[dict[str, Any]] = []

    async def gateway(*_: Any, **request: Any) -> SimpleNamespace:
        body = request["json"] if "json" in request else json.loads(request["content"])
        tool = body["tools"][0]
        sent.append(tool)
        answer = ANSWERS.get(tool["name"], {})
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "name": tool["name"], "arguments": answer}],
        }
        payload = {
            "id": "1",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        return SimpleNamespace(status_code=200, json=lambda: payload)

    mocker.patch.object(UiPathLlmChatService, "request_async", side_effect=gateway)
    evaluator: Any = EvaluatorFactory.create_evaluator(
        {
            "id": "grounded",
            "name": "Grounded",
            "description": "",
            "category": 1,
            "type": kind,
            "model": "gemini-2.5-flash",
            "targetOutputKey": "*",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
        }
    )
    retrieval = ReadableSpan(
        name="retriever",
        attributes={
            "openinference.span.kind": "RETRIEVER",
            "input.value": "What is the total?",
            "output.value": json.dumps({"documents": [{"page_content": "120 USD"}]}),
        },
    )
    await evaluator.evaluate(
        WorkloadExecution(
            agent_input={},
            # Long enough to go through every claim stage.
            workload_output={"answer": "The total is 120 USD. " * 4},
            workload_trace=[retrieval],
            expected_agent_behavior="",
        ),
        LegacyEvaluationCriteria(expected_output={}, expected_agent_behavior=""),
    )

    found = [
        prop
        for tool in sent
        for prop in tool["parameters"]["properties"].values()
        if prop["type"] == "array"
    ]
    assert len(found) == arrays
    assert all(prop["items"]["type"] in ("string", "object") for prop in found)
