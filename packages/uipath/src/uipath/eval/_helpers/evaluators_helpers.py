from collections.abc import Sequence
from typing import Any

from uipath_evals.scoring.tool_match import calls_match as _calls_match
from uipath_evals.scoring.tool_match import (
    count_tool_calls_by_name,
    count_tool_calls_by_name_and_id,
)
from uipath_evals.scoring.tool_match import match_key as _match_key
from uipath_evals.scoring.tool_match import sanitize_tool_name as _sanitize_tool_name
from uipath_evals.scoring.tool_order import tool_calls_order_score_with_ids
from uipath_evals.scoring.tool_scores import (
    tool_calls_args_score,
    tool_calls_count_score,
    tool_calls_output_score,
)
from uipath_evals.tool_calls import (
    extract_tool_calls,
    extract_tool_calls_names,
    extract_tool_calls_outputs,
)
from uipath_evals.trace_text import trace_to_str

__all__ = [
    "_calls_match",
    "_match_key",
    "_sanitize_tool_name",
    "count_tool_calls_by_name",
    "count_tool_calls_by_name_and_id",
    "extract_tool_calls",
    "extract_tool_calls_names",
    "extract_tool_calls_outputs",
    "tool_calls_args_score",
    "tool_calls_count_score",
    "tool_calls_order_score",
    "tool_calls_order_score_with_ids",
    "tool_calls_output_score",
    "trace_to_str",
]


def tool_calls_order_score(
    actual_tool_calls_names: Sequence[str],
    expected_tool_calls_names: Sequence[str],
    strict: bool = False,
) -> tuple[float, dict[str, Any]]:
    """The function calculates a score based on LCS applied to the order of the tool calls.

    It calculates the longest common subsequence between the actual tool calls
    and the expected tool calls and returns the ratio of the LCS length to the number of
    expected calls.

    Args:
        actual_tool_calls_names: List of tool names in the actual order
        expected_tool_calls_names: List of tool names in the expected order
        strict: If True, the function will return 0 if the actual calls do not match the expected calls exactly

    Returns:
        tuple[float, dict]: Ratio of the LCS length to the number of expected, and the justification dict
    """
    justification = {
        "actual": str(list(actual_tool_calls_names)),
        "expected": str(list(expected_tool_calls_names)),
        "lcs": [],
    }

    # Handle empty cases
    if not expected_tool_calls_names and not actual_tool_calls_names:
        return 1.0, justification
    elif not expected_tool_calls_names or not actual_tool_calls_names:
        return 0.0, justification

    # Handle exact match
    if expected_tool_calls_names == actual_tool_calls_names:
        justification["lcs"] = list(actual_tool_calls_names)
        return 1.0, justification

    # Handle strict mode - only perfect matches allowed
    if strict:
        return 0.0, justification

    # Calculate LCS with full DP table for efficient reconstruction
    m, n = len(actual_tool_calls_names), len(expected_tool_calls_names)
    dp = [[0] * (n + 1) for _ in range(m + 1)]

    # Build DP table - O(m*n)
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if actual_tool_calls_names[i - 1] == expected_tool_calls_names[j - 1]:
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])

    # Reconstruct LCS - O(m+n)
    lcs = []
    i, j = m, n
    while i > 0 and j > 0:
        if actual_tool_calls_names[i - 1] == expected_tool_calls_names[j - 1]:
            lcs.append(actual_tool_calls_names[i - 1])
            i -= 1
            j -= 1
        elif dp[i - 1][j] > dp[i][j - 1]:
            i -= 1
        else:
            j -= 1

    lcs.reverse()  # Reverse to get correct order
    lcs_length = len(lcs)
    justification["lcs"] = lcs
    return lcs_length / n, justification
