"""Reading the grounding judges' replies: an unusable one is asked again, never scored."""

import json
import re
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


def by_number(items: Any, count: int) -> list[Any] | None:
    """The items in the order of their "number", or None unless 1 to count all have one."""
    try:
        numbered = sorted((int(item["number"]), i) for i, item in enumerate(items))
    except (KeyError, TypeError, ValueError):
        return None
    if {number for number, _ in numbered} != set(range(1, count + 1)):
        return None
    return [items[i] for _, i in numbered]


def inside_tags(text: str, *tags: str) -> str:
    """Keep text from closing or faking the prompt tags it is placed between."""
    names = "|".join(tags)
    return re.sub(rf"<(?=\s*(?:/\s*)?(?:{names})\b)", "&lt;", text, flags=re.IGNORECASE)


def _with_plain_lists(reply: Reply, properties: dict[str, Any]) -> Reply:
    """Read lists sent as JSON text; Claude Sonnet 5 writes {"items": '{"items": [...]}'}."""
    plain = dict(reply)
    for key, value in reply.items():
        if properties.get(key, {}).get("type") == "array" and isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                continue
            plain[key] = parsed.get(key) if isinstance(parsed, dict) else parsed
    return plain


async def ask_for_reply(
    llm: Any, request_data: dict[str, Any], valid: Callable[[Reply], bool]
) -> Reply:
    """Return the judge's tool arguments, or raise when no attempt gave a complete reply."""
    tool = request_data["tools"][0]
    required = tool["parameters"].get("required", [])
    properties = tool["parameters"].get("properties", {})

    def read(response: Any, model: str) -> Reply:
        calls = response.choices[0].message.tool_calls if response.choices else None
        reply = _with_plain_lists(calls[0].arguments, properties) if calls else {}
        if any(key not in reply for key in required) or not valid(reply):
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
