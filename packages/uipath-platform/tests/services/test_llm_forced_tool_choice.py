"""A required tool call on models that reject a forced `tool_choice`."""

import json
from typing import Any

import httpx
import pytest

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.chat import (
    AutoToolChoice,
    RequiredToolChoice,
    SpecificToolChoice,
    ToolCallMissingError,
    UiPathLlmChatService,
)
from uipath.platform.chat._model_capabilities import _reset_cache
from uipath.platform.errors import EnrichedException

FLAGGED = "claude-sonnet-5-5"
UNLISTED = "claude-sonnet-5-6"
ACCEPTS = "claude-sonnet-4-6"
DISCOVERY = [
    {"modelName": FLAGGED, "modelDetails": {"shouldSkipForcedToolChoice": True}},
    {"modelName": ACCEPTS, "modelDetails": {"shouldSkipForcedToolChoice": False}},
]
REFUSAL = {
    "error": {
        "message": 'tool_choice: type "tool" and "any" are not supported for this model.',
        "type": "invalid_request_error",
    }
}
TOOL: dict[str, Any] = {
    "name": "submit_evaluation",
    "description": "Submit the score",
    "parameters": {
        "type": "object",
        "properties": {"score": {"type": "number"}, "why": {"type": "string"}},
        "required": ["score", "why"],
    },
}
OTHER_TOOL = {**TOOL, "name": "other"}
MESSAGES = [{"role": "user", "content": "Rate it"}]
GOOD = {"name": "submit_evaluation", "arguments": {"score": 90, "why": "close"}}
PARTIAL = {"name": "submit_evaluation", "arguments": {"score": 90}}
EMPTY = {"name": "submit_evaluation", "arguments": {}}


class Gateway:
    """Answers like alpha: `refuses` lists the models that reject a forced call."""

    def __init__(self, *answers: Any, refuses=(FLAGGED, UNLISTED)):
        self.answers = list(answers)
        self.refuses = refuses
        self.bodies: list[dict[str, Any]] = []

    async def __call__(self, _method, endpoint, **kwargs):
        if "discovery" in str(endpoint):
            return httpx.Response(200, json=DISCOVERY)
        body = json.loads(json.dumps(kwargs["json"]))
        self.bodies.append(body)
        model = kwargs["headers"]["X-UiPath-LlmGateway-NormalizedApi-ModelName"]
        if model in self.refuses and body["tool_choice"]["type"] != "auto":
            return self.fail(400, REFUSAL)
        call = self.answers.pop(0)
        calls = call if isinstance(call, list) else [call]
        message = (
            {"role": "assistant", "tool_calls": [{"id": "1", **c} for c in calls]}
            if call
            else {"role": "assistant", "content": "I would say 90."}
        )
        return httpx.Response(
            200,
            json={
                "id": "1",
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            },
        )

    @staticmethod
    def fail(status: int, body: dict[str, Any]):
        request = httpx.Request("POST", "https://example.com/llm")
        response = httpx.Response(status, json=body, request=request)
        raise EnrichedException(
            httpx.HTTPStatusError("failed", request=request, response=response)
        )

    @property
    def choices(self) -> list[str]:
        return [body["tool_choice"]["type"] for body in self.bodies]


@pytest.fixture(autouse=True)
def clear_cache():
    _reset_cache()
    yield
    _reset_cache()


async def ask(
    gateway: Any, model: str, agenthub_config: str | None = None, **kwargs: Any
):
    service = UiPathLlmChatService(
        config=UiPathApiConfig(base_url="https://example.com", secret="s"),
        execution_context=UiPathExecutionContext(),
        agenthub_config=agenthub_config,
    )
    service.request_async = gateway  # type: ignore
    request = {"tools": [TOOL], "tool_choice": RequiredToolChoice(), **kwargs}
    return await service.chat_completions(MESSAGES, model=model, **request)


async def test_a_model_that_accepts_a_forced_call_gets_the_same_request():
    gateway = Gateway(GOOD)
    await ask(gateway, ACCEPTS)
    assert gateway.choices == ["required"]
    assert gateway.bodies[0]["messages"] == MESSAGES


async def test_a_missing_tool_call_of_such_a_model_is_left_to_the_caller():
    gateway = Gateway(None)
    response = await ask(gateway, ACCEPTS)
    assert response.choices[0].message.tool_calls is None
    assert len(gateway.bodies) == 1


@pytest.mark.parametrize(
    "tool_choice", [RequiredToolChoice(), SpecificToolChoice(name=TOOL["name"])]
)
async def test_a_flagged_model_is_told_to_call_the_tool(tool_choice):
    gateway = Gateway(GOOD)
    response = await ask(gateway, FLAGGED, tool_choice=tool_choice)
    assert response.choices[0].message.tool_calls[0].arguments == GOOD["arguments"]
    assert gateway.choices == ["auto"]
    assert gateway.bodies[0]["messages"][:-1] == MESSAGES
    assert TOOL["name"] in gateway.bodies[0]["messages"][-1]["content"]


async def test_a_refusal_discovery_does_not_know_is_learned_once():
    gateway = Gateway(GOOD, GOOD)
    await ask(gateway, UNLISTED)
    await ask(gateway, UNLISTED)
    assert gateway.choices == ["required", "auto", "auto"]


@pytest.mark.parametrize(
    "bad", [None, EMPTY, {**GOOD, "name": "other"}], ids=["text", "argument", "tool"]
)
async def test_a_wrong_answer_is_asked_again_once(bad):
    gateway = Gateway(bad, GOOD)
    response = await ask(gateway, FLAGGED)
    assert response.choices[0].message.tool_calls[0].arguments == GOOD["arguments"]
    assert gateway.choices == ["auto", "auto"]


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (None, r"answered without a tool call \(finish reason: stop\)"),
        (EMPTY, "called submit_evaluation without score, why"),
    ],
)
async def test_two_wrong_answers_are_an_error(bad, reason):
    gateway = Gateway(bad, bad, GOOD)
    with pytest.raises(ToolCallMissingError, match=f"{FLAGGED} {reason}"):
        await ask(gateway, FLAGGED)
    assert len(gateway.bodies) == 2


async def test_a_partial_answer_is_left_to_the_caller():
    gateway = Gateway(PARTIAL)
    response = await ask(gateway, FLAGGED)
    assert response.choices[0].message.tool_calls[0].arguments == {"score": 90}


async def test_a_refusal_after_a_long_text_is_recognized(monkeypatch):
    refusal = {"detail": "x" * 300, **REFUSAL}
    monkeypatch.setitem(globals(), "REFUSAL", refusal)
    gateway = Gateway(GOOD)
    await ask(gateway, UNLISTED)
    assert gateway.choices == ["required", "auto"]


async def test_a_specific_tool_is_not_replaced_by_another_one():
    gateway = Gateway({**GOOD, "name": "other"}, GOOD)
    choice = SpecificToolChoice(name=TOOL["name"])
    response = await ask(gateway, FLAGGED, tools=[TOOL, OTHER_TOOL], tool_choice=choice)
    assert response.choices[0].message.tool_calls[0].name == TOOL["name"]


async def test_the_required_call_is_found_behind_another_one():
    gateway = Gateway([{**GOOD, "name": "other"}, GOOD])
    choice = SpecificToolChoice(name=TOOL["name"])
    response = await ask(gateway, FLAGGED, tools=[TOOL, OTHER_TOOL], tool_choice=choice)
    names = [call.name for call in response.choices[0].message.tool_calls]
    assert names == [TOOL["name"], "other"]
    assert len(gateway.bodies) == 1


async def test_a_refusal_is_not_remembered_when_the_automatic_request_fails():
    gateway = Gateway(GOOD)

    async def always_refuses(_method, endpoint, **_kwargs):
        if "discovery" in str(endpoint):
            return httpx.Response(200, json=DISCOVERY)
        return Gateway.fail(400, REFUSAL)

    with pytest.raises(EnrichedException):
        await ask(always_refuses, ACCEPTS)
    await ask(gateway, ACCEPTS)
    assert gateway.choices == ["required"]


async def test_a_refusal_is_remembered_for_its_agenthub_config_only():
    gateway = Gateway(GOOD, GOOD, GOOD)
    await ask(gateway, UNLISTED, agenthub_config="one")
    await ask(gateway, UNLISTED, agenthub_config="two")
    await ask(gateway, UNLISTED, agenthub_config="one")
    assert gateway.choices == ["required", "auto", "required", "auto", "auto"]


async def test_a_400_that_only_lists_tool_choice_is_not_a_refusal():
    text = "max_tokens 9000 is not supported. Request fields: tools, tool_choice"
    sent = []

    async def bad_request(_method, endpoint, **kwargs):
        if "discovery" in str(endpoint):
            return httpx.Response(200, json=DISCOVERY)
        sent.append(kwargs["json"]["tool_choice"]["type"])
        return Gateway.fail(400, {"error": {"message": text}})

    with pytest.raises(EnrichedException, match="max_tokens"):
        await ask(bad_request, ACCEPTS)
    assert sent == ["required"]


async def test_other_errors_are_raised_as_they_are():
    gateway = Gateway()
    gateway.answers = [GOOD]

    async def bad_request(_method, endpoint, **_kwargs):
        if "discovery" in str(endpoint):
            return httpx.Response(200, json=DISCOVERY)
        gateway.bodies.append({})
        return Gateway.fail(400, {"error": {"message": "max_tokens is too large"}})

    with pytest.raises(EnrichedException, match="max_tokens"):
        await ask(bad_request, ACCEPTS)
    assert len(gateway.bodies) == 1


async def test_an_automatic_choice_is_left_alone():
    gateway = Gateway(None)
    await ask(gateway, FLAGGED, tool_choice=AutoToolChoice())
    assert gateway.bodies[0]["messages"] == MESSAGES
    assert len(gateway.bodies) == 1


async def test_a_model_that_also_rejects_temperature_still_answers():
    gateway = Gateway(GOOD, GOOD)

    async def without_temperature(method, endpoint, **kwargs):
        if "temperature" in kwargs.get("json", {}):
            request = httpx.Request("POST", "https://example.com")
            text = "`temperature` is deprecated for this model."
            response = httpx.Response(400, text=text, request=request)
            raise EnrichedException(
                httpx.HTTPStatusError("400", request=request, response=response)
            )
        return await gateway(method, endpoint, **kwargs)

    for _ in range(2):
        response = await ask(without_temperature, UNLISTED)
        assert response.choices[0].message.tool_calls
    assert gateway.choices == ["required", "auto", "auto"]
