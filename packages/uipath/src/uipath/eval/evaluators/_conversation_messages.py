"""Reads the messages a conversational agent replies with."""

import json
from collections.abc import Iterator
from copy import deepcopy
from typing import Any

AGENT_RESPONSE_MESSAGES_KEY = "uipath__agent_response_messages"


def drop_unexpected_citations(
    actual: Any, expected: Any, target_output_key: str | list[str]
) -> tuple[Any, Any]:
    """Leave the reply's citations out of both outputs, unless the test asks for them.

    It asks for them when its expected reply lists some, or its target key names them.
    """
    # Two texts are compared as they are.
    expected_reply = expected if isinstance(actual, str) else _reply_from_json(expected)
    if _names_citations(target_output_key) or any(
        part.get("citations") for part in _content_parts(expected_reply)
    ):
        return actual, expected_reply
    return _without_citations(actual), _without_citations(expected_reply)


def _names_citations(target_output_key: str | list[str]) -> bool:
    keys = (
        [target_output_key] if isinstance(target_output_key, str) else target_output_key
    )
    return any(
        key.startswith(AGENT_RESPONSE_MESSAGES_KEY) and "citations" in key
        for key in keys
    )


def _reply_from_json(output: Any) -> Any:
    if not isinstance(output, str) or AGENT_RESPONSE_MESSAGES_KEY not in output:
        return output
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError:
        return output
    return parsed if isinstance(parsed, dict) else output


def _content_parts(output: Any) -> Iterator[dict[str, Any]]:
    messages = (
        output.get(AGENT_RESPONSE_MESSAGES_KEY) if isinstance(output, dict) else None
    )
    for message in messages if isinstance(messages, (list, tuple)) else ():
        parts = message.get("contentParts") if isinstance(message, dict) else None
        for part in parts if isinstance(parts, (list, tuple)) else ():
            if isinstance(part, dict):
                yield part


def _without_citations(output: Any) -> Any:
    copied = deepcopy(output)
    for part in _content_parts(copied):
        part.pop("citations", None)
    return copied
