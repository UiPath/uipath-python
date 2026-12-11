"""Unit tests for the provider-agnostic structured-output helpers."""

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from uipath.eval.mocks._structured_output import (
    CALL_RESPONSE_TOOL,
    RESPONSE_KEY,
    RESPONSE_TOOL_NAME,
    build_response_tool,
    coerce_to_schema,
    extract_response,
    generate_structured_output,
    skips_forced_tool_choice,
)
from uipath.platform.chat._model_capabilities import _reset_cache
from uipath.platform.chat.llm_gateway import AutoToolChoice, RequiredToolChoice
from uipath.platform.errors import EnrichedException


def _response(message: SimpleNamespace | None) -> SimpleNamespace:
    choices = [] if message is None else [SimpleNamespace(message=message)]
    return SimpleNamespace(choices=choices)


class _FakeLLM:
    """Records chat_completions calls and replays queued responses in order."""

    def __init__(self, responses: list[Any]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def chat_completions(self, messages: Any, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def test_build_response_tool_wraps_schema_under_response():
    tool = build_response_tool({"type": "string"}, description="desc")
    assert tool["name"] == RESPONSE_TOOL_NAME
    assert tool["description"] == "desc"
    assert tool["parameters"]["properties"][RESPONSE_KEY] == {"type": "string"}
    assert tool["parameters"]["required"] == [RESPONSE_KEY]


def test_build_response_tool_inlines_refs_into_self_contained_schema():
    # Nested Pydantic models / enums emit $defs + $ref. The normalized gateway
    # accepts $ref/$defs in response_format but NOT in a tool's parameters, so the
    # schema must be inlined into a self-contained form (no $ref/$defs anywhere).
    operator_def = {"enum": ["+", "-", "*", "/"], "type": "string"}
    item_def = {"type": "object", "properties": {"sku": {"type": "string"}}}
    schema = {
        "type": "object",
        "properties": {
            "operator": {"$ref": "#/$defs/Operator"},
            "items": {"type": "array", "items": {"$ref": "#/$defs/Item"}},
        },
        "required": ["operator"],
        "$defs": {"Operator": operator_def, "Item": item_def},
    }

    tool = build_response_tool(schema, description="d")
    params = tool["parameters"]

    blob = json.dumps(params)
    assert "$ref" not in blob
    assert "$defs" not in blob

    response = params["properties"][RESPONSE_KEY]
    assert response["properties"]["operator"] == operator_def
    assert response["properties"]["items"]["items"] == item_def
    # caller's schema is not mutated
    assert "$defs" in schema


def test_build_response_tool_keeps_defs_for_cyclic_refs():
    # Self-referential schemas can't be fully inlined; keep $defs hoisted so the
    # remaining $ref still resolves rather than infinite-looping.
    node_def = {
        "type": "object",
        "properties": {"child": {"$ref": "#/$defs/Node"}},
    }
    schema = {
        "type": "object",
        "properties": {"root": {"$ref": "#/$defs/Node"}},
        "$defs": {"Node": node_def},
    }

    tool = build_response_tool(schema, description="d")
    params = tool["parameters"]

    assert "$defs" in params
    assert "$ref" in json.dumps(params)
    # the caller's schema dict is not mutated
    assert "$defs" in schema


def test_extract_response_returns_wrapped_value():
    message = SimpleNamespace(
        content=None,
        tool_calls=[SimpleNamespace(arguments={RESPONSE_KEY: {"a": 1}})],
    )
    assert extract_response(_response(message)) == {"a": 1}


def test_extract_response_raises_when_no_choices():
    with pytest.raises(ValueError, match="no choices"):
        extract_response(_response(None))


def test_extract_response_raises_when_no_tool_calls():
    # Non-OpenAI text response without a tool call: surface a clear error.
    message = SimpleNamespace(content="not a tool call", tool_calls=None)
    with pytest.raises(ValueError, match="no tool calls"):
        extract_response(_response(message))


def test_extract_response_raises_when_response_key_missing():
    message = SimpleNamespace(
        content=None, tool_calls=[SimpleNamespace(arguments={"other": 1})]
    )
    with pytest.raises(ValueError, match=RESPONSE_KEY):
        extract_response(_response(message))


@pytest.mark.asyncio
async def test_generate_structured_output_prefers_response_format_content():
    # OpenAI returns content via response_format; no fallback call is made.
    llm = _FakeLLM([_response(SimpleNamespace(content='{"a": 1}', tool_calls=None))])
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "object"},
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs={},
    )
    assert result == {"a": 1}
    assert len(llm.calls) == 1
    assert "response_format" in llm.calls[0]
    assert "tools" not in llm.calls[0]


@pytest.mark.asyncio
async def test_generate_structured_output_falls_back_on_prose_content():
    # Claude on the normalized gateway answers response_format requests with
    # plain prose (e.g. "Tokyo") — truthy but not JSON. Must fall back to tools
    # instead of raising JSONDecodeError (AE-1646).
    llm = _FakeLLM(
        [
            _response(SimpleNamespace(content="Tokyo", tool_calls=None)),
            _response(
                SimpleNamespace(
                    content=None,
                    tool_calls=[SimpleNamespace(arguments={RESPONSE_KEY: {"a": 1}})],
                )
            ),
        ]
    )
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "object"},
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs={},
    )
    assert result == {"a": 1}
    assert len(llm.calls) == 2
    assert "tools" in llm.calls[1]


@pytest.mark.asyncio
async def test_generate_structured_output_falls_back_on_empty_content():
    # Non-OpenAI: response_format yields empty content -> fall back to tool call.
    llm = _FakeLLM(
        [
            _response(SimpleNamespace(content=None, tool_calls=None)),
            _response(
                SimpleNamespace(
                    content=None,
                    tool_calls=[SimpleNamespace(arguments={RESPONSE_KEY: {"a": 1}})],
                )
            ),
        ]
    )
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "object"},
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs={},
    )
    assert result == {"a": 1}
    assert len(llm.calls) == 2
    assert "response_format" in llm.calls[0]
    assert "tools" in llm.calls[1] and "tool_choice" in llm.calls[1]


@pytest.mark.asyncio
async def test_generate_structured_output_falls_back_when_response_format_raises():
    # A provider that rejects response_format outright still gets a tool fallback.
    llm = _FakeLLM(
        [
            RuntimeError("response_format unsupported"),
            _response(
                SimpleNamespace(
                    content=None,
                    tool_calls=[SimpleNamespace(arguments={RESPONSE_KEY: "ok"})],
                )
            ),
        ]
    )
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "string"},
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs={},
    )
    assert result == "ok"
    assert len(llm.calls) == 2


def test_build_response_tool_merges_ref_sibling_keys():
    # Pydantic can emit sibling keys (e.g. description) next to $ref; they
    # must survive inlining since they guide the LLM.
    schema = {
        "type": "object",
        "properties": {
            "op": {"$ref": "#/$defs/Op", "description": "the operator to use"}
        },
        "$defs": {"Op": {"type": "string", "enum": ["+", "-"]}},
    }
    tool = build_response_tool(schema, description="d")
    op = tool["parameters"]["properties"][RESPONSE_KEY]["properties"]["op"]
    assert op == {
        "type": "string",
        "enum": ["+", "-"],
        "description": "the operator to use",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        "anthropic.claude-sonnet-4-5-20250929-v1:0",
        "claude-haiku-4-5",
        "gemini-2.5-pro",
    ],
)
async def test_non_openai_models_use_tool_call_directly(model: str):
    # Claude/Gemini don't honor response_format on the normalized gateway, so
    # their strategies skip it entirely: a single forced tool call.
    llm = _FakeLLM(
        [
            _response(
                SimpleNamespace(
                    content=None,
                    tool_calls=[SimpleNamespace(arguments={RESPONSE_KEY: "ok"})],
                )
            )
        ]
    )
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "string"},
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs={"model": model},
    )
    assert result == "ok"
    assert len(llm.calls) == 1
    assert "tools" in llm.calls[0] and "tool_choice" in llm.calls[0]
    assert "response_format" not in llm.calls[0]


@pytest.mark.asyncio
async def test_openai_models_prefer_response_format():
    llm = _FakeLLM([_response(SimpleNamespace(content='{"a": 1}', tool_calls=None))])
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "object"},
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs={"model": "gpt-4.1-mini-2025-04-14"},
    )
    assert result == {"a": 1}
    assert len(llm.calls) == 1
    assert "response_format" in llm.calls[0]


# --- Gemini: type lists ------------------------------------------------------

# Shaped like an MCP tool's output schema, which writes nullable fields as type lists.
_TYPE_LIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "case": {
            "type": ["object", "null"],
            "properties": {
                "name": {"type": ["string", "null"]},
                "tags": {"type": ["array", "null"], "items": {"type": "string"}},
                "value": {"type": ["string", "number"]},
                "status": {"type": "string", "enum": ["open", "closed"]},
                # A property named like a data keyword is still a schema.
                "default": {"type": ["boolean", "null"], "default": None},
            },
            "required": ["name"],
        },
        "nothing": {"type": ["null"]},
    },
}

_GEMINI_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "case": {
            "type": "object",
            "nullable": True,
            "properties": {
                "name": {"type": "string", "nullable": True},
                "tags": {
                    "type": "array",
                    "nullable": True,
                    "items": {"type": "string"},
                },
                "value": {"anyOf": [{"type": "string"}, {"type": "number"}]},
                "status": {"type": "string", "enum": ["open", "closed"]},
                "default": {"type": "boolean", "nullable": True, "default": None},
            },
            "required": ["name"],
        },
        "nothing": {"nullable": True},
    },
}


def _tool_call_llm() -> _FakeLLM:
    return _FakeLLM(
        [
            _response(
                SimpleNamespace(
                    content=None,
                    tool_calls=[SimpleNamespace(arguments={RESPONSE_KEY: {}})],
                )
            )
        ]
    )


async def _generate(
    llm: _FakeLLM, schema: dict[str, Any], completion_kwargs: dict[str, Any]
) -> Any:
    return await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema=schema,
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs=completion_kwargs,
    )


def _response_schema(call: dict[str, Any]) -> Any:
    return call["tools"][0]["parameters"]["properties"][RESPONSE_KEY]


async def test_gemini_rewrites_type_lists_in_the_tool_schema():
    llm = _tool_call_llm()
    await _generate(llm, _TYPE_LIST_SCHEMA, {"model": "gemini-3.7-flash"})
    assert _response_schema(llm.calls[0]) == _GEMINI_SCHEMA


# A type list with several types next to an existing anyOf.
_ANY_OF_CASES: list[tuple[dict[str, Any], dict[str, Any]]] = [
    # A branch without a type is copied once per type.
    (
        {"type": ["string", "number", "null"], "anyOf": [{"minLength": 1}]},
        {
            "anyOf": [
                {"minLength": 1, "type": "string"},
                {"minLength": 1, "type": "number"},
            ],
            "nullable": True,
        },
    ),
    # A typed branch is kept only when the list allows its type.
    (
        {
            "type": ["string", "number"],
            "anyOf": [
                {"type": "string", "format": "date"},
                {"type": "integer"},
                {"type": "boolean"},
            ],
        },
        {"anyOf": [{"type": "string", "format": "date"}, {"type": "integer"}]},
    ),
    # A number branch under an integer type becomes an integer branch.
    (
        {"type": ["integer", "string"], "anyOf": [{"type": "number", "minimum": 0}]},
        {"anyOf": [{"type": "integer", "minimum": 0}]},
    ),
    # A branch with its own type list is rewritten before the types apply.
    (
        {"type": ["string", "number"], "anyOf": [{"type": ["string", "null"]}]},
        {"anyOf": [{"type": "string", "nullable": True}]},
    ),
    # No branch fits the types: the branches are kept, not an empty anyOf.
    (
        {"type": ["string", "number"], "anyOf": [{"type": "boolean"}]},
        {"anyOf": [{"type": "boolean"}]},
    ),
]


@pytest.mark.parametrize(("schema", "expected"), _ANY_OF_CASES)
async def test_gemini_applies_a_type_list_to_an_existing_any_of(
    schema: dict[str, Any], expected: dict[str, Any]
):
    llm = _tool_call_llm()
    await _generate(llm, schema, {"model": "gemini-3.7-flash"})
    assert _response_schema(llm.calls[0]) == expected


@pytest.mark.parametrize(
    "schema", [_TYPE_LIST_SCHEMA, *(schema for schema, _ in _ANY_OF_CASES)]
)
async def test_gemini_tool_schema_has_no_type_lists(schema: dict[str, Any]):
    llm = _tool_call_llm()
    await _generate(llm, schema, {"model": "gemini-3.7-flash"})
    assert '"type": [' not in json.dumps(llm.calls[0]["tools"])


async def test_gemini_does_not_change_the_callers_schema():
    schema = json.loads(json.dumps(_TYPE_LIST_SCHEMA))
    await _generate(_tool_call_llm(), schema, {"model": "gemini-3.7-flash"})
    assert schema == _TYPE_LIST_SCHEMA


async def test_claude_keeps_type_lists():
    llm = _tool_call_llm()
    await _generate(llm, _TYPE_LIST_SCHEMA, {"model": "anthropic.claude-sonnet-4-6"})
    assert _response_schema(llm.calls[0]) == _TYPE_LIST_SCHEMA


# --- coerce_to_schema: stringified objects (SRE-655743) ---------------------


def test_coerce_to_schema_unwraps_stringified_object():
    assert coerce_to_schema('{"a": 1}', {"type": "object"}) == {"a": 1}


def test_coerce_to_schema_unwraps_double_encoded_object():
    double_encoded = json.dumps(json.dumps({"a": 1}))
    assert coerce_to_schema(double_encoded, {"type": "object"}) == {"a": 1}


def test_coerce_to_schema_leaves_scalar_schema_untouched():
    # A string is a legitimate value for a string schema; never parse it.
    assert coerce_to_schema('{"a": 1}', {"type": "string"}) == '{"a": 1}'
    assert coerce_to_schema("ok", {"type": "string"}) == "ok"


def test_coerce_to_schema_returns_non_json_string_unchanged():
    assert coerce_to_schema("not json", {"type": "object"}) == "not json"


def test_coerce_to_schema_passes_dict_through():
    assert coerce_to_schema({"a": 1}, {"type": "object"}) == {"a": 1}


def test_coerce_to_schema_leaves_stringified_non_object_json_unchanged():
    # Valid JSON that is not an object must not be substituted for one; the
    # caller reports the original string instead.
    assert coerce_to_schema("[1, 2, 3]", {"type": "object"}) == "[1, 2, 3]"
    assert coerce_to_schema("42", {"type": "object"}) == "42"
    assert coerce_to_schema("null", {"type": "object"}) == "null"
    # Double-encoded array: the inner decode yields a list, not an object.
    double_encoded = json.dumps(json.dumps([1, 2]))
    assert coerce_to_schema(double_encoded, {"type": "object"}) == double_encoded


def test_coerce_to_schema_logs_when_it_unwraps(caplog: pytest.LogCaptureFixture):
    logger_name = "uipath.eval.mocks._structured_output"
    with caplog.at_level("INFO", logger=logger_name):
        coerce_to_schema({"a": 1}, {"type": "object"})
        assert caplog.records == []
        coerce_to_schema('{"a": 1}', {"type": "object"})
        coerce_to_schema(json.dumps(json.dumps({"a": 1})), {"type": "object"})
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert "encoded 1 time(s)" in messages[0]
    assert "encoded 2 time(s)" in messages[1]


@pytest.mark.asyncio
async def test_generate_structured_output_unwraps_stringified_tool_call_response():
    # Claude-style path: forced tool call, but the model stringified the nested object.
    llm = _FakeLLM(
        [
            _response(
                SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            arguments={RESPONSE_KEY: '{"messages": [{"role": "user"}]}'}
                        )
                    ],
                )
            )
        ]
    )
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "object"},
        response_format_name="agent_input",
        description="d",
        completion_kwargs={"model": "claude-sonnet-4-6"},
    )
    assert result == {"messages": [{"role": "user"}]}


@pytest.mark.asyncio
async def test_generate_structured_output_unwraps_double_encoded_response_format():
    # OpenAI-style path: response_format content is a JSON string of a JSON object.
    content = json.dumps(json.dumps({"messages": []}))
    llm = _FakeLLM([_response(SimpleNamespace(content=content, tool_calls=None))])
    result = await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "object"},
        response_format_name="agent_input",
        description="d",
        completion_kwargs={},
    )
    assert result == {"messages": []}
    assert len(llm.calls) == 1


# --- Models that reject a forced tool_choice (Claude Opus/Sonnet 5.5) ---------

SKIP_FORCED_MODEL = "claude-opus-5-5"


def _tool_call_response(value: Any) -> SimpleNamespace:
    return _response(
        SimpleNamespace(
            content=None,
            tool_calls=[SimpleNamespace(arguments={RESPONSE_KEY: value})],
        )
    )


def _text_response(content: str) -> SimpleNamespace:
    return _response(SimpleNamespace(content=content, tool_calls=None))


def _forced_tool_choice_rejected() -> EnrichedException:
    request = httpx.Request(
        "POST", "https://example.uipath.com/agenthub_/llm/api/chat/completions"
    )
    response = httpx.Response(
        400,
        request=request,
        content=(
            b'{"error":{"message":"tool_choice: type \\"tool\\" and \\"any\\" '
            b'are not supported for this model.","type":"invalid_request_error"}}'
        ),
    )
    return EnrichedException(
        httpx.HTTPStatusError("400", request=request, response=response)
    )


class _MessageRecordingLLM(_FakeLLM):
    """A fake LLM that also records the messages of each call."""

    def __init__(self, responses: list[Any]):
        super().__init__(responses)
        self.messages: list[Any] = []

    async def chat_completions(self, messages: Any, **kwargs: Any) -> Any:
        self.messages.append(messages)
        return await super().chat_completions(messages, **kwargs)


class _DiscoveryLLM(_MessageRecordingLLM):
    """A fake UiPathLlmChatService whose discovery lists SKIP_FORCED_MODEL."""

    _agenthub_config = "agentsevals"

    def __init__(self, responses: list[Any], model_details: dict[str, Any]):
        super().__init__(responses)
        self._config = SimpleNamespace(base_url="https://discovery.test")
        self._model_details = model_details
        self.discovery_calls = 0

    async def request_async(self, method: str, endpoint: Any, **kwargs: Any) -> Any:
        self.discovery_calls += 1
        return SimpleNamespace(
            json=lambda: [
                {"modelName": SKIP_FORCED_MODEL, "modelDetails": self._model_details}
            ]
        )


@pytest.fixture(autouse=True)
def _clear_discovery_cache():
    _reset_cache()
    yield
    _reset_cache()


async def _generate_for(llm: Any, model: str = SKIP_FORCED_MODEL) -> Any:
    return await generate_structured_output(
        llm,
        [{"role": "user", "content": "x"}],
        schema={"type": "string"},
        response_format_name="OutputSchema",
        description="d",
        completion_kwargs={"model": model},
    )


async def test_skip_forced_model_offers_the_tool_with_auto_tool_choice():
    llm = _DiscoveryLLM(
        [_tool_call_response("ok")], {"shouldSkipForcedToolChoice": True}
    )

    assert await _generate_for(llm) == "ok"

    assert llm.discovery_calls == 1
    assert len(llm.calls) == 1
    assert isinstance(llm.calls[0]["tool_choice"], AutoToolChoice)
    assert llm.calls[0]["tools"][0]["name"] == RESPONSE_TOOL_NAME


async def test_other_models_still_force_the_tool_call():
    llm = _DiscoveryLLM(
        [_tool_call_response("ok")], {"shouldSkipForcedToolChoice": False}
    )

    assert await _generate_for(llm) == "ok"

    assert isinstance(llm.calls[0]["tool_choice"], RequiredToolChoice)


async def test_skip_forced_model_is_asked_again_when_it_answers_in_text():
    llm = _DiscoveryLLM(
        [_text_response("Here is the result: ok"), _tool_call_response("ok")],
        {"shouldSkipForcedToolChoice": True},
    )

    assert await _generate_for(llm) == "ok"

    assert len(llm.calls) == 2
    assert all(isinstance(c["tool_choice"], AutoToolChoice) for c in llm.calls)
    follow_up = llm.messages[1]
    assert follow_up[0] == {"role": "user", "content": "x"}
    assert follow_up[1] == {"role": "assistant", "content": "Here is the result: ok"}
    assert follow_up[2] == {"role": "user", "content": CALL_RESPONSE_TOOL}


async def test_skip_forced_model_fails_when_it_never_calls_the_tool():
    llm = _DiscoveryLLM(
        [_text_response("no"), _text_response("still no")],
        {"shouldSkipForcedToolChoice": True},
    )

    with pytest.raises(ValueError, match="no tool calls"):
        await _generate_for(llm)
    assert len(llm.calls) == 2


async def test_forced_tool_choice_rejection_retries_unforced():
    # Discovery can't tell (unreachable, or a BYO alias): the gateway's 400 for
    # a forced tool_choice triggers the unforced call instead of failing the run.
    llm = _MessageRecordingLLM(
        [_forced_tool_choice_rejected(), _tool_call_response("ok")]
    )

    assert await _generate_for(llm) == "ok"

    assert isinstance(llm.calls[0]["tool_choice"], RequiredToolChoice)
    assert isinstance(llm.calls[1]["tool_choice"], AutoToolChoice)


async def test_other_errors_of_the_forced_call_are_not_retried():
    llm = _MessageRecordingLLM([RuntimeError("boom"), _tool_call_response("ok")])

    with pytest.raises(RuntimeError, match="boom"):
        await _generate_for(llm)
    assert len(llm.calls) == 1


async def test_skips_forced_tool_choice_is_false_without_discovery():
    assert await skips_forced_tool_choice(_FakeLLM([]), SKIP_FORCED_MODEL) is False
    assert await skips_forced_tool_choice(_FakeLLM([]), None) is False
