"""Giving each expected tool call an actual call of its own."""

from collections import deque
from collections.abc import Sequence

from .json_equal import json_equal
from .tool_match import CallWithArgs, ExpectedCallWithArgs, calls_match


def arguments_match(
    actual: CallWithArgs, expected: ExpectedCallWithArgs, subset: bool
) -> bool:
    """Whether the call has the expected arguments, and no others unless subset."""
    if not subset:
        return json_equal(actual.args, expected.args)
    return all(
        key in actual.args and json_equal(actual.args[key], value)
        for key, value in expected.args.items()
    )


def assign_calls(
    actual_tool_calls: Sequence[CallWithArgs],
    expected_tool_calls: Sequence[ExpectedCallWithArgs],
    subset: bool,
) -> dict[int, int]:
    """Give as many expected calls as possible an actual call of their own.

    With subset, one actual call can match several expected calls, so taking the
    first match would make the score depend on the order of the expected calls.
    """
    candidates = [
        [
            index
            for index, call in enumerate(actual_tool_calls)
            if calls_match(call, expected) and arguments_match(call, expected, subset)
        ]
        for expected in expected_tool_calls
    ]
    actual_by_expected: dict[int, int] = {}
    expected_by_actual: dict[int, int] = {}

    for start in range(len(expected_tool_calls)):
        if len(expected_by_actual) == len(actual_tool_calls):
            break
        # Look for a free call, asking the holders of taken calls to move to another.
        asked_by: dict[int, int] = {}
        free: int | None = None
        queue = deque([start])
        while queue and free is None:
            asker = queue.popleft()
            for index in candidates[asker]:
                if index in asked_by:
                    continue
                asked_by[index] = asker
                if index not in expected_by_actual:
                    free = index
                    break
                queue.append(expected_by_actual[index])
        while free is not None:
            asker = asked_by[free]
            left = actual_by_expected.get(asker)
            expected_by_actual[free] = asker
            actual_by_expected[asker] = free
            free = left

    return actual_by_expected
