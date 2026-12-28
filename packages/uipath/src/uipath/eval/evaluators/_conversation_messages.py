"""Reads the messages a conversational agent replies with."""

from typing import Any

AGENT_RESPONSE_MESSAGES_KEY = "uipath__agent_response_messages"


def without_citations(output: Any) -> Any:
    """Return the output with the citations of its agent reply left out."""
    if not isinstance(output, dict):
        return output
    messages = output.get(AGENT_RESPONSE_MESSAGES_KEY)
    if not isinstance(messages, (list, tuple)):
        return output
    return {
        **output,
        AGENT_RESPONSE_MESSAGES_KEY: [_message_without_citations(m) for m in messages],
    }


def _message_without_citations(message: Any) -> Any:
    if not isinstance(message, dict):
        return message
    parts = message.get("contentParts")
    if not isinstance(parts, (list, tuple)):
        return message
    return {
        **message,
        "contentParts": [
            {k: v for k, v in part.items() if k != "citations"}
            if isinstance(part, dict)
            else part
            for part in parts
        ],
    }
