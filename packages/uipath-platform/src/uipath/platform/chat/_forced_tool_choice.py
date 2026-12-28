"""Forced tool calls on models that reject a forced `tool_choice`."""

import logging
import re
from functools import wraps
from inspect import signature
from typing import Any, Awaitable, Callable, TypeVar

from ..errors import EnrichedException
from ._model_capabilities import (
    remember_forced_tool_choice_refusal,
    should_skip_forced_tool_choice,
)
from .llm_gateway import (
    AutoToolChoice,
    ChatCompletion,
    RequiredToolChoice,
    SpecificToolChoice,
    ToolDefinition,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2

# Narrow, so that a 400 about something else that lists the request fields still raises.
_REFUSAL = re.compile(r"tool_choice\W.{0,100}?not supported")

ChatMethod = TypeVar("ChatMethod", bound=Callable[..., Awaitable[ChatCompletion]])


class ToolCallMissingError(Exception):
    """The model did not make the tool call that the request requires."""


def with_tool_choice_fallback(chat: ChatMethod) -> ChatMethod:
    """Keep a forced `tool_choice` working on models that reject one.

    Other models get the request unchanged. These get `auto` and an instruction to
    call the tool, one more try, and then a `ToolCallMissingError`.
    """
    chat_signature = signature(chat)

    @wraps(chat)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> ChatCompletion:
        call = chat_signature.bind(self, *args, **kwargs)
        call.apply_defaults()
        request = call.arguments
        tool_choice, model = request["tool_choice"], request["model"]

        if not request["tools"] or not isinstance(
            tool_choice, (RequiredToolChoice, SpecificToolChoice)
        ):
            return await chat(self, *args, **kwargs)

        refused = False
        if not await should_skip_forced_tool_choice(self, model, self._agenthub_config):
            try:
                return await chat(self, *args, **kwargs)
            except EnrichedException as e:
                if not _rejects_forced_tool_choice(e):
                    raise
                refused = True

        required = _required_arguments(request["tools"], tool_choice)
        request["tool_choice"] = AutoToolChoice()
        request["messages"] = [*request["messages"], _instruction(list(required))]

        problem: str | None = None
        for _ in range(MAX_ATTEMPTS):
            response = await chat(*call.args, **call.kwargs)
            if refused:
                # Only now is it sure that the 400 was about the forced call.
                remember_forced_tool_choice_refusal(self, model, self._agenthub_config)
            _move_to_front(response, required)
            problem = _find_problem(response, required)
            if problem is None:
                return response
            logger.warning("Model %s %s", model, problem)
        raise ToolCallMissingError(
            f"Model {model} {problem}, {MAX_ATTEMPTS} times in a row"
        )

    return wrapper  # type: ignore[return-value]


def _rejects_forced_tool_choice(error: EnrichedException) -> bool:
    return error.status_code == 400 and bool(
        _REFUSAL.search(error._response_body or "")
    )


def _required_arguments(
    tools: list[ToolDefinition | dict[str, Any]],
    tool_choice: RequiredToolChoice | SpecificToolChoice,
) -> dict[str, list[str]]:
    """The required arguments of each tool that satisfies `tool_choice`."""
    required: dict[str, list[str]] = {}
    for tool in tools:
        if isinstance(tool, dict):
            required[tool["name"]] = tool.get("parameters", {}).get("required") or []
        else:
            required[tool.function.name] = tool.function.parameters.required or []
    if isinstance(tool_choice, SpecificToolChoice):
        return {tool_choice.name: required.get(tool_choice.name, [])}
    return required


def _instruction(tool_names: list[str]) -> dict[str, str]:
    tools = (
        f"the {tool_names[0]} tool"
        if len(tool_names) == 1
        else f"one of these tools: {', '.join(tool_names)}"
    )
    return {
        "role": "user",
        "content": f"Answer by calling {tools}, with every required argument. "
        "Do not answer in plain text.",
    }


def _move_to_front(response: ChatCompletion, required: dict[str, list[str]]) -> None:
    """Put the required call first, where callers read it: `auto` allows other calls."""
    calls = response.choices[0].message.tool_calls if response.choices else None
    if calls:
        calls.sort(key=lambda call: call.name not in required)


def _find_problem(
    response: ChatCompletion, required: dict[str, list[str]]
) -> str | None:
    choice = response.choices[0] if response.choices else None
    if choice is None or not choice.message.tool_calls:
        reason = choice.finish_reason if choice else None
        return f"answered without a tool call (finish reason: {reason})"
    tool_call = choice.message.tool_calls[0]
    if tool_call.name not in required:
        return f"called {tool_call.name} instead of {', '.join(required)}"
    expected = required[tool_call.name]
    # A partial answer goes to the caller, which may know how to repair it.
    if expected and not any(name in tool_call.arguments for name in expected):
        return f"called {tool_call.name} without {', '.join(expected)}"
    return None
