"""Source attribution and scoring for resolved workflow claims."""

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .precision import documents, serialize_chunk

# uipath-langchain marks A2A and conversational agent calls "toolCall".
_TOOL_KINDS = ("TOOL", "TOOL_CALL", "toolCall")


def _output(attributes: Mapping[str, Any]) -> Any:
    raw = attributes.get("output.value")
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return raw or None


def _native_content(item: Any) -> str:
    if isinstance(item, list):
        return "[" + ",".join(map(_native_content, item)) + "]"
    return serialize_chunk(item)


def sources(
    spans: Iterable[Mapping[str, Any]],
    *,
    system_prompt: str = "",
    user_prompt: str = "",
) -> list[dict[str, str]]:
    """Use only explicit evidence. Callers supply already rendered prompts."""
    evidence = []
    for label, prompt in (
        ("Agent System Prompt", system_prompt),
        ("Agent User Prompt", user_prompt),
    ):
        if prompt.strip():
            evidence.append({"source": label, "content": prompt})
    counts: Counter[str] = Counter()
    for attrs in spans:
        kind = attrs.get("openinference.span.kind")
        name = attrs.get("toolName")
        if attrs.get("type") == "toolCall" and isinstance(name, str) and name:
            counts[name] += 1
            label = f"{name} [{counts[name]}]"
            tool_type = str(attrs.get("toolType")).lower()
            value = attrs.get("result")
            if tool_type in ("unknown", "none", "0", "") or value is None:
                continue
            items = (
                value
                if tool_type in ("context", "3") and isinstance(value, list)
                else [value]
            )
            evidence.extend(
                {"source": label, "content": _native_content(item)} for item in items
            )
            continue
        if kind != "RETRIEVER" and kind not in _TOOL_KINDS:
            continue
        value = _output(attrs)
        if value is None:
            continue
        if kind == "RETRIEVER":
            items = documents(attrs) if isinstance(value, dict) else [value]
            label = "Context Grounding"
        else:
            items = [value]
            label = str(attrs.get("tool.name") or kind)
        for item in items:
            evidence.append(
                {
                    "source": label,
                    "content": item
                    if isinstance(item, str)
                    else json.dumps(item, ensure_ascii=False),
                }
            )
    return evidence


def grounded(supporting: Sequence[str], contradicting: Sequence[str]) -> bool:
    """A contradiction vetoes support from any other source."""
    return bool(supporting) and not contradicting


def faithfulness(verdicts: Sequence[bool]) -> float:
    """Percentage of evaluated claims grounded, including the no-claims case."""
    return 100.0 * sum(verdicts) / len(verdicts) if verdicts else 100.0
