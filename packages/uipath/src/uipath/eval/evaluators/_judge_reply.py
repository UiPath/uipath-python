"""Reading the grounding judges' replies: an unusable one is asked again, never scored."""

from collections.abc import Callable
from typing import Any

from ..models.models import ErrorEvaluationResult, EvaluationResult
from .legacy_llm_helpers import ask_until_usable

Reply = dict[str, Any]


def is_text(value: Any) -> bool:
    """Whether the value is text that says something."""
    return isinstance(value, str) and bool(value.strip())


def is_list_of(value: Any, valid: Callable[[Any], bool]) -> bool:
    """Whether the value is a list whose items are all valid. An empty list is."""
    return isinstance(value, list) and all(map(valid, value))


async def ask_for_reply(
    llm: Any, request_data: dict[str, Any], valid: Callable[[Reply], bool]
) -> Reply:
    """Return the judge's tool arguments, or raise when no attempt gave a complete reply."""
    tool = request_data["tools"][0]
    required = tool["parameters"].get("required", [])

    def read(response: Any, model: str) -> Reply:
        calls = response.choices[0].message.tool_calls if response.choices else None
        reply = calls[0].arguments if calls else None
        if (
            not isinstance(reply, dict)
            or any(key not in reply for key in required)
            or not valid(reply)
        ):
            # Logged, so it must not quote the reply.
            raise ValueError(f"Incomplete {tool['name']} reply from model {model}")
        return reply

    return await ask_until_usable(
        llm,
        request_data,
        read,
        f"Call {tool['name']} and fill in every required field, "
        "with one entry for each item you were given.",
    )


def line_error_or(result: EvaluationResult) -> EvaluationResult:
    """The first line's error if there is one, because the average counts it as 0."""
    lines = getattr(result, "_line_by_line_results", None)
    for _, line in lines.line_results if lines else []:
        if isinstance(line, ErrorEvaluationResult):
            return line
    return result
