"""Scoring the order of tool calls."""

from collections.abc import Sequence
from typing import Any

from .tool_match import Call, call_matches_key


def _strict_order_score(
    actual: Sequence[Call],
    expected: Sequence[str],
    justification: dict[str, Any],
) -> tuple[float, dict[str, Any]]:
    """Strict-mode evaluation — only an exact positional match scores 1.0."""
    if len(actual) != len(expected):
        return 0.0, justification
    for i, key in enumerate(expected):
        if not call_matches_key(actual[i], key):
            return 0.0, justification
    justification["lcs"] = list(expected)
    return 1.0, justification


def _build_lcs_dp(actual: Sequence[Call], expected: Sequence[str]) -> list[list[int]]:
    """Fill the LCS dynamic-programming table for id-aware matching."""
    m, n = len(actual), len(expected)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if call_matches_key(actual[i - 1], expected[j - 1]):
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
    return dp


def _reconstruct_lcs(
    actual: Sequence[Call],
    expected: Sequence[str],
    dp: list[list[int]],
) -> list[str]:
    """Walk the DP table backwards to recover the LCS as a list of expected keys."""
    lcs: list[str] = []
    i, j = len(actual), len(expected)
    while i > 0 and j > 0:
        if call_matches_key(actual[i - 1], expected[j - 1]):
            lcs.append(expected[j - 1])
            i -= 1
            j -= 1
        elif dp[i - 1][j] > dp[i][j - 1]:
            i -= 1
        else:
            j -= 1
    lcs.reverse()
    return lcs


def tool_calls_order_score_with_ids(
    actual_tool_calls: Sequence[Call],
    expected_tool_calls_keys: Sequence[str],
    strict: bool = False,
) -> tuple[float, dict[str, Any]]:
    """LCS-based ordering score with id-aware matching.

    Identical scoring algorithm to `tool_calls_order_score`, but each expected
    key string is allowed to match either the actual call's `id` or its
    `name`. Use this when eval-set criteria may be authored against the
    stable tool id so renames of `name` don't silently break ordering checks.

    Args:
        actual_tool_calls: Tool calls in the actual order. Each may carry
            an `id` from the runtime's `tool.id` span attribute.
        expected_tool_calls_keys: List of names OR ids in the expected order.
        strict: When True, only perfect matches score above 0.

    Returns:
        Same shape as `tool_calls_order_score`. The "actual" justification
        shows each call by its id, or by its name when it has no id or when it
        can be named by either and the criteria do not contain its id. "lcs"
        uses the keys from the criteria, so it can show a call differently.
    """
    actual_keys: list[str] = [
        c.name
        if c.id is None or (c.id_or_name and c.id not in expected_tool_calls_keys)
        else c.id
        for c in actual_tool_calls
    ]
    justification: dict[str, Any] = {
        "actual": str(list(actual_keys)),
        "expected": str(list(expected_tool_calls_keys)),
        "lcs": [],
    }

    if not expected_tool_calls_keys and not actual_tool_calls:
        return 1.0, justification
    if not expected_tool_calls_keys or not actual_tool_calls:
        return 0.0, justification

    if strict:
        return _strict_order_score(
            actual_tool_calls, expected_tool_calls_keys, justification
        )

    dp = _build_lcs_dp(actual_tool_calls, expected_tool_calls_keys)
    lcs = _reconstruct_lcs(actual_tool_calls, expected_tool_calls_keys, dp)
    justification["lcs"] = lcs
    return len(lcs) / len(expected_tool_calls_keys), justification
