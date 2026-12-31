"""Matching a tool call with the call that is expected."""

import re
from collections import Counter
from collections.abc import Sequence
from typing import Any, Protocol

# Mirrors uipath_langchain.agent.tools.utils.sanitize_tool_name; pinned by a test in the SDK.
_TOOL_NAME_DISALLOWED = re.compile(r"[^a-zA-Z0-9_-]")


class ExpectedCall(Protocol):
    """A tool call in the criteria, named by its tool or by the stable id of it."""

    @property
    def name(self) -> str:
        """The name of the tool."""

    @property
    def id(self) -> str | None:
        """The id of the tool's resource."""


class ExpectedCallWithArgs(ExpectedCall, Protocol):
    """A tool call in the criteria, with its arguments."""

    @property
    def args(self) -> dict[str, Any]:
        """The arguments of the call."""


class ExpectedCallWithOutput(ExpectedCall, Protocol):
    """A tool call in the criteria, with its output."""

    @property
    def output(self) -> str:
        """The output of the call."""


class Call(ExpectedCall, Protocol):
    """A tool call that ran."""

    @property
    def id_or_name(self) -> bool:
        """Whether criteria can name this call by its id or by its name."""


class CallWithArgs(Call, ExpectedCallWithArgs, Protocol):
    """A tool call that ran, with its arguments."""


class CallWithOutput(Call, ExpectedCallWithOutput, Protocol):
    """A tool call that ran, with its output."""


def sanitize_tool_name(name: str | None) -> str:
    """Sanitise a tool name the same way the LangChain runtime does."""
    if not name:
        return ""
    return _TOOL_NAME_DISALLOWED.sub("", "_".join(name.split()))[:64]


def match_key(
    actual_name: str,
    actual_id: str | None,
    expected_key: str,
    id_or_name: bool = False,
) -> bool:
    """Id-only when actual has one, sanitised-name otherwise. With `id_or_name`, either one."""
    if actual_id is not None and (expected_key == actual_id or not id_or_name):
        return expected_key == actual_id
    return sanitize_tool_name(expected_key) == sanitize_tool_name(actual_name)


def call_matches_key(call: Call, expected_key: str) -> bool:
    """`match_key` for a tool call."""
    return match_key(call.name, call.id, expected_key, call.id_or_name)


def calls_match(actual: Call, expected: ExpectedCall) -> bool:
    """By id when both have one. By name when the trace has no id for the call."""
    if expected.id is not None and actual.id is not None:
        return actual.id == expected.id
    # Picker stores the id under `expected.name` when an id was chosen.
    return match_key(actual.name, actual.id, expected.name, actual.id_or_name)


def count_tool_calls_by_name_and_id(tool_calls: Sequence[Call]) -> dict[str, int]:
    """Bucket each call under its id when present, else its name. A call that criteria can name by either is under both."""
    counts: dict[str, int] = {}
    for c in tool_calls:
        keys = {c.id if c.id is not None else c.name}
        if c.id_or_name:
            keys.add(c.name)
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
    return counts


def count_tool_calls_by_name(tool_calls: Sequence[Call]) -> dict[str, int]:
    """Count the calls that criteria can name by their tool name, by that name."""
    return dict(Counter(c.name for c in tool_calls if c.id is None or c.id_or_name))
