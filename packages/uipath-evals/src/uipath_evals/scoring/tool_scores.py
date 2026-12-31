"""Scoring how often tools are called, and with which arguments and outputs."""

from collections.abc import Mapping, Sequence
from typing import Any

from .call_assignment import arguments_match, assign_calls
from .tool_match import (
    CallWithArgs,
    CallWithOutput,
    ExpectedCallWithArgs,
    ExpectedCallWithOutput,
    calls_match,
    sanitize_tool_name,
)

COMPARATOR_MAPPINGS = {
    ">": "gt",
    "<": "lt",
    ">=": "ge",
    "<=": "le",
    "=": "eq",
    "==": "eq",
    "!=": "ne",
}


def tool_calls_count_score(
    actual_tool_calls_count: Mapping[str, int],
    expected_tool_calls_count: Mapping[str, tuple[str, int]],
    strict: bool = False,
    justification_key: str = "explained_tool_calls_count",
    counts_by_name: Mapping[str, int] | None = None,
) -> tuple[float, dict[str, Any]]:
    """Check if the expected tool call counts match the actual tool call counts.

    Args:
        actual_tool_calls_count: Mapping of tool names to their actual call counts.
        expected_tool_calls_count: Mapping of tool names to expected (comparator, count) tuples.
        strict: If True, the function will return 0 if not all expected tool calls are matched.
        justification_key: Key to use for the justification in the returned dict.
        counts_by_name: The counts in which another spelling of a name is looked up. Pass it when
            actual_tool_calls_count also has ids as keys, since an id has only one spelling.

    Returns:
        tuple[float, dict]: Score based on the number of matches, and the justification dict.
    """
    if not expected_tool_calls_count and not actual_tool_calls_count:
        return 1.0, {
            "expected": str(dict(expected_tool_calls_count)),
            "actual": str(dict(actual_tool_calls_count)),
            justification_key: {
                "_result": "Both expected and actual tool calls are empty"
            },
        }
    elif not expected_tool_calls_count:
        return 0.0, {
            "expected": str(dict(expected_tool_calls_count)),
            "actual": str(dict(actual_tool_calls_count)),
            justification_key: {
                "_result": "Expected tool calls are empty but actual tool calls are not"
            },
        }

    names = actual_tool_calls_count if counts_by_name is None else counts_by_name
    score = 0.0
    justifications: dict[str, Any] = {
        "expected": str(dict(expected_tool_calls_count)),
        "actual": str(dict(actual_tool_calls_count)),
        justification_key: {},
    }
    for tool_name, (
        expected_comparator,
        expected_count,
    ) in expected_tool_calls_count.items():
        # Raw key first (id-keyed / exact-match), then every name that is the same once sanitised. `is None` not `or`: count of 0 is a hit.
        actual_count = actual_tool_calls_count.get(tool_name)
        if actual_count is None:
            # A name without allowed characters is empty once sanitised, and matches nothing.
            sanitized = sanitize_tool_name(tool_name)
            actual_count = sum(
                count
                for name, count in names.items()
                if sanitized and sanitize_tool_name(name) == sanitized
            )
        comparator = f"__{COMPARATOR_MAPPINGS[expected_comparator]}__"
        to_add = float(getattr(actual_count, comparator)(expected_count))

        justifications[justification_key][tool_name] = (
            f"Actual: {actual_count}, Expected: {expected_count}, Score: {to_add}"
        )
        if strict and to_add == 0.0:
            # When strict is True, if the actual count does not match the expected count, return 0
            # The justification should only include the breaching tool name
            return 0.0, {
                "expected": str(dict(expected_tool_calls_count)),
                "actual": str(dict(actual_tool_calls_count)),
                justification_key: {
                    tool_name: justifications[justification_key][tool_name]
                },
            }
        score += to_add
    return score / len(expected_tool_calls_count), justifications


def tool_calls_args_score(
    actual_tool_calls: Sequence[CallWithArgs],
    expected_tool_calls: Sequence[ExpectedCallWithArgs],
    strict: bool = False,
    subset: bool = False,
    justification_key: str = "explained_tool_calls_args",
) -> tuple[float, dict[str, Any]]:
    """Check if the expected tool calls are correctly called with matching arguments.

    This function does not check the order of the tool calls!

    Args:
        actual_tool_calls: List of actual tool calls with their arguments.
        expected_tool_calls: List of expected tool calls with their arguments.
        strict: If True, the function will return 0 if not all expected tool calls are matched.
        subset: If True, extra actual args are allowed. If False, the args must match exactly.
        justification_key: Key to use for the justification in the returned dict.

    Returns:
        tuple[float, dict]: Score based on the number of matches, and the justification dict.
    """
    if not expected_tool_calls and not actual_tool_calls:
        return 1.0, {
            "expected": str(expected_tool_calls),
            "actual": str(actual_tool_calls),
            justification_key: {
                "_result": "Both expected and actual tool calls are empty"
            },
        }
    elif not expected_tool_calls or not actual_tool_calls:
        return 0.0, {
            "expected": str(expected_tool_calls),
            "actual": str(actual_tool_calls),
            justification_key: {
                "_result": "Either expected or actual tool calls are empty"
            },
        }

    cnt = 0
    visited: set[int] = set()
    justifications: dict[str, Any] = {
        "expected": str(expected_tool_calls),
        "actual": str(actual_tool_calls),
        justification_key: {},
    }
    tool_counters: dict[str, int] = {}
    assigned = assign_calls(actual_tool_calls, expected_tool_calls, subset)

    for expected_idx, expected_tool_call in enumerate(expected_tool_calls):
        for idx, call in enumerate(actual_tool_calls):
            if calls_match(call, expected_tool_call) and idx not in visited:
                args_match = assigned.get(expected_idx) == idx
                if not args_match and arguments_match(call, expected_tool_call, subset):
                    # It matches, but another expected call needs it.
                    continue

                # Get or initialize counter for this tool name
                tool_counters[call.name] = tool_counters.get(call.name, 0)
                tool_key = f"{call.name}_{tool_counters[call.name]}"
                tool_counters[call.name] += 1

                justifications[justification_key][tool_key] = (
                    f"Actual: {call.args}, Expected: {expected_tool_call.args}, Score: {float(args_match)}"
                )
                if args_match:
                    cnt += 1
                    visited.add(idx)
                    break
                # In case of mismatch, DON'T add to visited in non-strict mode
                # so this actual tool call can be matched against other expected calls

    return (
        cnt / len(expected_tool_calls)
        if not strict
        else float(cnt == len(expected_tool_calls))
    ), justifications


def tool_calls_output_score(
    actual_tool_calls_outputs: Sequence[CallWithOutput],
    expected_tool_calls_outputs: Sequence[ExpectedCallWithOutput],
    strict: bool = False,
    justification_key: str = "explained_tool_calls_outputs",
) -> tuple[float, dict[str, Any]]:
    """Check if the expected tool calls are correctly called, where expected args must be a subset of actual args.

    Args:
        actual_tool_calls_outputs: List of actual tool calls outputs.
        expected_tool_calls_outputs: List of expected tool calls outputs.
        strict: If True, the function will return 0 if not all expected tool calls are matched.

    Returns:
        tuple[float, str]: Score based on the number of matches, and the justification.
    """
    if not expected_tool_calls_outputs and not actual_tool_calls_outputs:
        return 1.0, {
            "expected": str(expected_tool_calls_outputs),
            "actual": str(actual_tool_calls_outputs),
            justification_key: {
                "_result": "Both expected and actual tool calls outputs are empty"
            },
        }
    elif not expected_tool_calls_outputs or not actual_tool_calls_outputs:
        return 0.0, {
            "expected": str(expected_tool_calls_outputs),
            "actual": str(actual_tool_calls_outputs),
            justification_key: {
                "_result": "Either expected or actual tool calls outputs are empty"
            },
        }

    cnt = 0.0
    justifications: dict[str, Any] = {
        "expected": str(expected_tool_calls_outputs),
        "actual": str(actual_tool_calls_outputs),
        justification_key: {},
    }
    visited: set[int] = set()
    tool_counters: dict[str, int] = {}

    for expected_tool_call_output in expected_tool_calls_outputs:
        matched = False
        mismatches: dict[str, str] = {}

        # Look through ALL actual tool calls to find a match
        for idx, actual_tool_call_output in enumerate(actual_tool_calls_outputs):
            if idx in visited:
                continue
            if calls_match(actual_tool_call_output, expected_tool_call_output):
                # Get or initialize counter for this tool name
                tool_counters[actual_tool_call_output.name] = tool_counters.get(
                    actual_tool_call_output.name, 0
                )
                tool_key = f"{actual_tool_call_output.name}_{tool_counters[actual_tool_call_output.name]}"
                tool_counters[actual_tool_call_output.name] += 1

                justifications[justification_key][tool_key] = (
                    f"Actual: {actual_tool_call_output.output}, Expected: {expected_tool_call_output.output}, Score: {float(actual_tool_call_output.output == expected_tool_call_output.output)}"
                )

                if actual_tool_call_output.output == expected_tool_call_output.output:
                    # Perfect match found
                    cnt += 1.0
                    visited.add(idx)
                    matched = True
                    break
                mismatches[tool_key] = justifications[justification_key][tool_key]
                # Keep looking: a later call of the same tool can still match.

        # If no match found and we're in strict mode, return 0
        if not matched and strict:
            return 0.0, {
                "expected": str(expected_tool_calls_outputs),
                "actual": str(actual_tool_calls_outputs),
                justification_key: mismatches
                or {
                    "_result": f"No matching actual tool call found for expected {expected_tool_call_output.name}"
                },
            }

    return (
        cnt / len(expected_tool_calls_outputs)
        if not strict
        else float(cnt == len(expected_tool_calls_outputs))
    ), justifications
