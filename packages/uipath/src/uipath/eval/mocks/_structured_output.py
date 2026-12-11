"""Provider-aware structured output for the eval mockers.

The normalized LLM Gateway handles OpenAI-style ``response_format``
(json_schema) differently per provider — live-verified against the gateway:

- **OpenAI**: honors ``response_format`` and returns valid JSON content,
  including native ``$defs`` support.
- **Anthropic (Claude)**: ignores it and answers with plain prose content.
- **Gemini**: returns empty content.

Forced function calling works across all three providers, so each provider
gets a small strategy class: OpenAI prefers ``response_format`` (more reliable
for it on some schemas) with a tool-call fallback; Claude and Gemini go
straight to the forced tool call; unknown providers try ``response_format``
first and fall back.

Some models reject a forced tool call (Claude Opus/Sonnet 5.5 answer
``tool_choice`` ``any``/``tool`` with HTTP 400). LLM Gateway discovery marks
them ``shouldSkipForcedToolChoice``; for those the tool is offered with
``tool_choice`` ``auto`` instead, and the model is asked once more if it
answers in text.
"""

import json
import logging
from typing import Any

from uipath.platform.chat._model_capabilities import _details_for
from uipath.platform.chat.llm_gateway import AutoToolChoice, RequiredToolChoice
from uipath.platform.errors import EnrichedException

RESPONSE_TOOL_NAME = "submit_tool_response"
RESPONSE_KEY = "response"
CALL_RESPONSE_TOOL = (
    f"Call the {RESPONSE_TOOL_NAME} tool with the response. Do not answer in text."
)
_DEFS_PREFIX = "#/$defs/"
# Keys whose value maps names to schemas, and keys whose value is data.
_SCHEMA_MAP_KEYS = frozenset(
    {"properties", "patternProperties", "$defs", "definitions"}
)
_DATA_KEYS = frozenset({"default", "examples", "const", "enum", "required"})

logger = logging.getLogger(__name__)


def _inline_defs(
    schema: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Inline ``$defs``/``$ref`` into a self-contained schema.

    Nested Pydantic models and enums emit root ``$defs`` referenced by ``$ref``.
    The normalized gateway accepts those in ``response_format`` but not inside a
    tool's ``parameters``, so they are inlined here. Sibling keys on a ``$ref``
    node (e.g. a field ``description``) are merged over the inlined definition.
    Self-referential definitions cannot be inlined without looping; any ``$ref``
    reached while its target is already on the current resolution path is left
    untouched and its definitions are returned so the caller can keep them
    reachable.

    Returns:
        A tuple of (inlined schema, leftover ``$defs`` needed for cyclic refs).
    """
    defs = schema.get("$defs", {})
    leftover: dict[str, Any] = {}

    def resolve(node: Any, active: frozenset[str]) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith(_DEFS_PREFIX):
                name = ref[len(_DEFS_PREFIX) :]
                if name in defs and name not in active:
                    resolved = resolve(defs[name], active | {name})
                    siblings = {
                        key: resolve(value, active)
                        for key, value in node.items()
                        if key not in ("$ref", "$defs")
                    }
                    if isinstance(resolved, dict):
                        return {**resolved, **siblings}
                    return resolved
                # Cyclic or unknown ref: keep it and preserve its definition.
                if name in defs:
                    leftover[name] = defs[name]
                return dict(node)
            return {
                key: resolve(value, active)
                for key, value in node.items()
                if key != "$defs"
            }
        if isinstance(node, list):
            return [resolve(item, active) for item in node]
        return node

    root = {key: value for key, value in schema.items() if key != "$defs"}
    inlined = resolve(root, frozenset())
    return inlined, leftover


def _narrowed_type(branch_type: Any, types: list[str]) -> Any:
    """Return the part of ``branch_type`` that ``types`` allows, or None."""
    if branch_type in types or (branch_type == "integer" and "number" in types):
        return branch_type
    if branch_type == "number" and "integer" in types:
        return "integer"
    return None


def _restrict_to_types(branches: list[Any], types: list[str]) -> list[Any]:
    """Narrow ``anyOf`` branches to ``types``, for a node that has both.

    A branch with its own type is kept, narrowed, only when ``types`` allows
    it; a branch without one is copied once per type in ``types``.
    """
    restricted: list[Any] = []
    for branch in branches:
        if not isinstance(branch, dict):
            restricted.append(branch)
        elif "type" not in branch:
            restricted.extend({**branch, "type": t} for t in types)
        elif (narrowed := _narrowed_type(branch["type"], types)) is not None:
            restricted.append({**branch, "type": narrowed})
    # No branch fits the types: keep the branches rather than send an empty anyOf.
    return restricted or branches


def _to_gemini_schema(schema: Any) -> Any:
    """Rewrite JSON-schema type lists into the form Gemini accepts.

    Gemini's function declarations take a single ``type`` and mark nullable
    fields with ``nullable: true``; a type list such as ``["string", "null"]``
    (common in MCP tool schemas) fails the request with a 400. So
    ``{"type": ["string", "null"]}`` becomes
    ``{"type": "string", "nullable": true}``, and a list with several non-null
    types becomes an ``anyOf`` of single types. When the node already has an
    ``anyOf``, the types are applied to its branches instead, so both
    constraints still hold. Values that are data rather than schemas
    (``default``, ``enum``, ...) are left untouched.
    """
    if isinstance(schema, list):
        return [_to_gemini_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    converted: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _SCHEMA_MAP_KEYS and isinstance(value, dict):
            converted[key] = {
                name: _to_gemini_schema(sub) for name, sub in value.items()
            }
        elif key in _DATA_KEYS:
            converted[key] = value
        else:
            converted[key] = _to_gemini_schema(value)

    types = converted.get("type")
    if isinstance(types, list):
        non_null = [t for t in types if t != "null"]
        if len(non_null) == 1:
            converted["type"] = non_null[0]
        else:
            del converted["type"]
        if len(non_null) > 1:
            branches = converted.get("anyOf")
            converted["anyOf"] = (
                _restrict_to_types(branches, non_null)
                if isinstance(branches, list)
                else [{"type": t} for t in non_null]
            )
        if "null" in types:
            converted["nullable"] = True
    return converted


def build_response_tool(schema: dict[str, Any], description: str) -> dict[str, Any]:
    """Build a normalized-API function tool that wraps ``schema`` under ``response``.

    Tool-call arguments are always a JSON object, so an arbitrary output schema
    (which may be a scalar, array, or object) is nested under a single
    ``response`` property and unwrapped after the call. ``$defs``/``$ref`` are
    inlined so the tool parameters are self-contained, which the gateway requires
    for tool schemas (unlike ``response_format``).
    """
    response_schema, leftover_defs = _inline_defs(schema)
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {RESPONSE_KEY: response_schema},
        "required": [RESPONSE_KEY],
    }
    if leftover_defs:
        parameters["$defs"] = leftover_defs

    return {
        "name": RESPONSE_TOOL_NAME,
        "description": description,
        "parameters": parameters,
    }


def extract_response(response: Any) -> Any:
    """Extract the wrapped value from the forced tool call.

    Raises:
        ValueError: if the response carries no usable tool call or is missing the
            wrapped ``response`` key.
    """
    choices = getattr(response, "choices", None)
    if not choices:
        raise ValueError("LLM response contained no choices")

    message = choices[0].message
    tool_calls = getattr(message, "tool_calls", None)
    if not tool_calls:
        raise ValueError(
            f"LLM response contained no tool calls (content={message.content!r})"
        )

    arguments = tool_calls[0].arguments
    if RESPONSE_KEY not in arguments:
        raise ValueError(
            f"Tool call arguments missing '{RESPONSE_KEY}' key: {arguments}"
        )

    return arguments[RESPONSE_KEY]


async def skips_forced_tool_choice(llm: Any, model: str | None) -> bool:
    """Whether LLM Gateway discovery says ``model`` rejects a forced tool call.

    Reads ``shouldSkipForcedToolChoice`` from the model's discovery details, the
    same flag the agent graph honours. The discovery response is cached and
    shared with the temperature check ``chat_completions`` already makes, so
    this adds no request. Returns False when discovery can't tell.
    """
    if not model:
        return False
    try:
        details = await _details_for(llm, model, getattr(llm, "_agenthub_config", None))
    except Exception as e:
        logger.debug("Could not read tool_choice support for %s: %s", model, e)
        return False
    return bool(details.get("shouldSkipForcedToolChoice", False))


def _rejects_forced_tool_choice(error: Exception) -> bool:
    """Whether ``error`` is the gateway's 400 for an unsupported forced tool_choice."""
    return (
        isinstance(error, EnrichedException)
        and error.status_code == 400
        and "tool_choice" in str(error)
    )


def _has_tool_calls(response: Any) -> bool:
    choices = getattr(response, "choices", None)
    if not choices:
        return False
    return bool(getattr(choices[0].message, "tool_calls", None))


class ToolCallStructuredOutput:
    """Structured output via a tool call — works on every provider.

    The tool call is forced, except for models that reject a forced
    ``tool_choice``: those get ``auto`` (see ``_generate_unforced``).
    """

    async def generate(
        self,
        llm: Any,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any],
        response_format_name: str,
        description: str,
        completion_kwargs: dict[str, Any],
    ) -> Any:
        """Call a tool wrapping ``schema`` and unwrap its arguments."""
        tool = build_response_tool(schema, description)
        if await skips_forced_tool_choice(llm, completion_kwargs.get("model")):
            return await self._generate_unforced(llm, messages, tool, completion_kwargs)

        try:
            response = await llm.chat_completions(
                messages,
                tools=[tool],
                tool_choice=RequiredToolChoice(),
                **completion_kwargs,
            )
        except Exception as e:
            # Discovery missed the model (unreachable, or a BYO alias), but the
            # provider says it rejects a forced tool_choice: retry unforced.
            if not _rejects_forced_tool_choice(e):
                raise
            logger.info("Forced tool_choice rejected, retrying with auto: %s", e)
            return await self._generate_unforced(llm, messages, tool, completion_kwargs)
        return extract_response(response)

    async def _generate_unforced(
        self,
        llm: Any,
        messages: list[dict[str, str]],
        tool: dict[str, Any],
        completion_kwargs: dict[str, Any],
    ) -> Any:
        """Offer the tool with ``tool_choice`` auto; ask again if the model answers in text."""
        response = await llm.chat_completions(
            messages,
            tools=[tool],
            tool_choice=AutoToolChoice(),
            **completion_kwargs,
        )
        if _has_tool_calls(response):
            return extract_response(response)

        choices = getattr(response, "choices", None)
        content = choices[0].message.content if choices else None
        logger.info("Model answered without calling %s, asking again", tool["name"])
        follow_up = list(messages)
        if content:
            follow_up.append({"role": "assistant", "content": content})
        follow_up.append({"role": "user", "content": CALL_RESPONSE_TOOL})
        response = await llm.chat_completions(
            follow_up,
            tools=[tool],
            tool_choice=AutoToolChoice(),
            **completion_kwargs,
        )
        return extract_response(response)


class ResponseFormatStructuredOutput(ToolCallStructuredOutput):
    """Prefer ``response_format`` (json_schema); fall back to a forced tool call.

    The fallback fires when the provider rejects the request, returns empty
    content, or returns content that is not valid JSON (Claude's behavior on
    the normalized gateway is to answer with plain prose).
    """

    async def generate(
        self,
        llm: Any,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any],
        response_format_name: str,
        description: str,
        completion_kwargs: dict[str, Any],
    ) -> Any:
        """Try ``response_format`` first, falling back to a forced tool call."""
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": response_format_name,
                "strict": False,
                "schema": schema,
            },
        }

        content: str | None = None
        try:
            response = await llm.chat_completions(
                messages, response_format=response_format, **completion_kwargs
            )
            choices = getattr(response, "choices", None)
            if choices:
                content = choices[0].message.content
        except Exception as e:
            logger.info("response_format path failed, falling back to tools: %s", e)

        if content:
            try:
                return json.loads(content)
            except json.JSONDecodeError:
                logger.info(
                    "response_format content was not JSON, falling back to tools"
                )

        return await super().generate(
            llm,
            messages,
            schema=schema,
            response_format_name=response_format_name,
            description=description,
            completion_kwargs=completion_kwargs,
        )


class OpenAIStructuredOutput(ResponseFormatStructuredOutput):
    """OpenAI honors ``response_format`` natively (including ``$defs``)."""


class AnthropicStructuredOutput(ToolCallStructuredOutput):
    """Claude answers ``response_format`` with prose; go straight to tools."""


class GeminiStructuredOutput(ToolCallStructuredOutput):
    """Gemini returns empty content for ``response_format``; go straight to tools.

    The tool schema is rewritten into the form Gemini accepts first.
    """

    async def generate(
        self,
        llm: Any,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any],
        response_format_name: str,
        description: str,
        completion_kwargs: dict[str, Any],
    ) -> Any:
        """Force a tool call with a Gemini-compatible schema."""
        return await super().generate(
            llm,
            messages,
            schema=_to_gemini_schema(schema),
            response_format_name=response_format_name,
            description=description,
            completion_kwargs=completion_kwargs,
        )


def _strategy_for_model(model: str | None) -> ToolCallStructuredOutput:
    name = (model or "").lower()
    if "claude" in name or name.startswith("anthropic"):
        return AnthropicStructuredOutput()
    if "gemini" in name:
        return GeminiStructuredOutput()
    if name.startswith(("gpt", "o1", "o3", "o4")):
        return OpenAIStructuredOutput()
    # Unknown providers: try response_format, fall back to tools.
    return ResponseFormatStructuredOutput()


def coerce_to_schema(result: Any, schema: dict[str, Any]) -> Any:
    """Unwrap a JSON object the model returned as a string.

    Models sometimes stringify a nested object inside tool-call arguments, or
    double-encode ``response_format`` content, so the caller receives a ``str``
    holding JSON instead of the object it asked for. Only applies when the
    schema asks for an object, which is the type affected by that
    stringification bug; other schema types are left untouched to avoid
    unintended coercion.

    Handles single and double encoding. The string is returned unchanged when
    it is not valid JSON, or when it decodes to something other than an object
    (e.g. a stringified array), so the caller can report the real value.
    """
    if schema.get("type") != "object" or not isinstance(result, str):
        return result
    parsed: Any = result
    for depth in range(1, 3):
        try:
            parsed = json.loads(parsed)
        except json.JSONDecodeError:
            return result
        if isinstance(parsed, dict):
            logger.info(
                "Structured output was returned as a JSON string (encoded %d "
                "time(s)); unwrapped it to match the object schema.",
                depth,
            )
            return parsed
        if not isinstance(parsed, str):
            # Valid JSON, but not an object (e.g. an array): leave it to the
            # caller to report rather than substituting a wrong type.
            return result
    return result


async def generate_structured_output(
    llm: Any,
    messages: list[dict[str, str]],
    *,
    schema: dict[str, Any],
    response_format_name: str,
    description: str,
    completion_kwargs: dict[str, Any],
) -> Any:
    """Generate structured output using the strategy for the requested model."""
    strategy = _strategy_for_model(completion_kwargs.get("model"))
    result = await strategy.generate(
        llm,
        messages,
        schema=schema,
        response_format_name=response_format_name,
        description=description,
        completion_kwargs=completion_kwargs,
    )
    return coerce_to_schema(result, schema)
