import ast
import json
import re
from collections import deque
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan

from ..models import (
    ToolCall,
    ToolOutput,
)
from .renamed_keyword import accepts_old_keyword
from .search_results import (
    describe_search,
    limit_per_document,
    recorded_result,
    result_as_json,
    search_of,
    searches_by_tool_span,
)

TOOL_NAME_ATTR = "tool.name"
# Set on the attributes of a call that a UiPath span reports with an id, never on a span.
_NAMED_BY_ID_OR_NAME = "uipath.eval.named_by_id_or_name"

# Mirrors uipath_langchain.agent.tools.utils.sanitize_tool_name; pinned by TestSanitizedNameMatch.
_TOOL_NAME_DISALLOWED = re.compile(r"[^a-zA-Z0-9_-]")


def _sanitize_tool_name(name: str | None) -> str:
    """Sanitise a tool name the same way the LangChain runtime does."""
    if not name:
        return ""
    return _TOOL_NAME_DISALLOWED.sub("", "_".join(name.split()))[:64]


COMPARATOR_MAPPINGS = {
    ">": "gt",
    "<": "lt",
    ">=": "ge",
    "<=": "le",
    "=": "eq",
    "==": "eq",
    "!=": "ne",
}


def _unsynthesized_tool_attrs(span: ReadableSpan) -> Mapping[str, Any] | None:
    """Return span.attributes if this is a real tool invocation, else None."""
    attrs = span.attributes
    if (
        not attrs
        or attrs.get("tool.synthesized", False)
        or not attrs.get(TOOL_NAME_ATTR)
    ):
        return None
    return attrs


def _same_arguments(uipath_span: ReadableSpan, framework_span: ReadableSpan) -> bool:
    """Whether both spans of a pair hold the same tool arguments."""
    args = _parse_tool_args((uipath_span.attributes or {}).get("input"))
    raw = (framework_span.attributes or {}).get("input.value")
    # The framework reports a single text argument as the bare text.
    return args == _parse_tool_args(raw) or list(args.values()) == [raw]


def _pair_with_framework_spans(
    spans: Sequence[ReadableSpan],
) -> list[tuple[ReadableSpan, ReadableSpan]]:
    """Pair each UiPath tool span with the framework span of the same call.

    Low-code agents trace each tool call twice: in a UiPath span, and in the
    span of the framework (OpenInference), which holds `input.value`. A span is
    in at most one pair, so a call that has only one span is in none.
    """
    candidates = []
    for span in spans:
        attrs = span.attributes or {}
        if not attrs.get("uipath.custom_instrumentation") or "input.value" in attrs:
            continue
        for other in spans:
            other_attrs = other.attributes or {}
            if (
                other_attrs.get("openinference.span.kind") == "TOOL"
                and other_attrs.get(TOOL_NAME_ATTR) == attrs.get(TOOL_NAME_ATTR)
                and (other.start_time or 0) <= (span.end_time or 0)
                and (span.start_time or 0) <= (other.end_time or 0)
            ):
                distance = abs((other.start_time or 0) - (span.start_time or 0))
                rank = (not _same_arguments(span, other), distance)
                candidates.append((rank, span, other))

    pairs = []
    paired: set[int] = set()
    for _, span, other in sorted(candidates, key=lambda candidate: candidate[0]):
        if id(span) not in paired and id(other) not in paired:
            paired.update((id(span), id(other)))
            pairs.append((span, other))
    return pairs


def _tool_call_attributes(
    spans: Sequence[ReadableSpan],
) -> list[Mapping[str, Any]]:
    """Return the attributes of each tool call, one entry per call.

    The two spans of a low-code agent's call become one entry, with the id and
    the named arguments of the UiPath span and the output of the framework span.
    A call that UiPath answers without the framework has only the UiPath span.
    Criteria can name either call by id or by name, so both are marked for that.
    """
    tool_spans = [s for s in spans if _unsynthesized_tool_attrs(s) is not None]
    pairs = _pair_with_framework_spans(tool_spans)
    reported_by_framework = {id(span) for span, _ in pairs}
    uipath_span_of = {id(other): span for span, other in pairs}
    searches = searches_by_tool_span(spans)

    calls: list[Mapping[str, Any]] = []
    for span in tool_spans:
        if id(span) in reported_by_framework:
            continue
        attrs = dict(span.attributes or {})
        if (uipath_span := uipath_span_of.get(id(span))) is not None:
            uipath_attrs = uipath_span.attributes or {}
            if uipath_attrs.get("input"):
                attrs["input.value"] = uipath_attrs["input"]
            tool_id = _tool_id_from(uipath_attrs)
            if tool_id is not None:
                attrs["tool.id"] = tool_id
                attrs[_NAMED_BY_ID_OR_NAME] = True
        elif attrs.get("uipath.custom_instrumentation") and _tool_id_from(attrs):
            attrs[_NAMED_BY_ID_OR_NAME] = True
        if not attrs.get("output.value") and not attrs.get("output"):
            search = search_of(uipath_span or span, searches)
            result = recorded_result(search or {})
            if result is not None:
                attrs.pop("output.value", None)
                attrs["output"] = result_as_json(result)
        calls.append(attrs)
    return calls


def _match_key(
    actual_name: str,
    actual_id: str | None,
    expected_key: str,
    id_or_name: bool = False,
) -> bool:
    """Id-only when actual has one, sanitised-name otherwise. With `id_or_name`, either one."""
    if actual_id is not None and (expected_key == actual_id or not id_or_name):
        return expected_key == actual_id
    return _sanitize_tool_name(expected_key) == _sanitize_tool_name(actual_name)


def _calls_match(actual, expected) -> bool:
    """By id when both have one. By name when the trace has no id for the call."""
    if expected.id is not None and actual.id is not None:
        return actual.id == expected.id
    # Picker stores the id under `expected.name` when an id was chosen.
    return _match_key(actual.name, actual.id, expected.name, actual._id_or_name)


def _parse_tool_args(input_value: Any) -> dict[str, Any]:
    """Coerce a span's `input.value` into a dict of tool args.

    Tries JSON first (handles `true`/`false`/`null` and double-quoted keys),
    falls back to `ast.literal_eval` for Python literal syntax (single-quoted
    dict repr). Returns `{}` for non-dict parsed values or any parse failure.
    """
    if isinstance(input_value, dict):
        return input_value
    if not isinstance(input_value, str):
        return {}
    try:
        try:
            parsed = json.loads(input_value)
        except ValueError:  # JSONDecodeError is a ValueError
            parsed = ast.literal_eval(input_value)
    except (SyntaxError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _tool_id_from(attrs: Mapping[str, Any]) -> str | None:
    """Return the span's `tool.id` as a string when present, else None.

    Uses `is not None` (not truthiness) so an id of 0 or '' isn't dropped.
    """
    tool_id = attrs.get("tool.id")
    return str(tool_id) if tool_id is not None else None


def _build_tool_call(attrs: Mapping[str, Any], include_args: bool) -> ToolCall:
    """Build a ToolCall from the attributes of a tool call."""
    # UiPath's own spans name the arguments without ".value".
    raw_args = attrs.get("input.value", attrs.get("input", {}))
    call = ToolCall(
        name=str(attrs[TOOL_NAME_ATTR]),
        args=_parse_tool_args(raw_args) if include_args else {},
        id=_tool_id_from(attrs),
    )
    call._id_or_name = _NAMED_BY_ID_OR_NAME in attrs
    return call


def count_tool_calls_by_name_and_id(tool_calls: Sequence[ToolCall]) -> dict[str, int]:
    """Bucket each call under its id when present, else its name. A call that criteria can name by either is under both."""
    counts: dict[str, int] = {}
    for c in tool_calls:
        keys = {c.id if c.id is not None else c.name}
        if c._id_or_name:
            keys.add(c.name)
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
    return counts


def extract_tool_calls_names(spans: Sequence[ReadableSpan]) -> list[str]:
    """Extract the tool call names from execution spans IN ORDER.

    Args:
        spans: List of ReadableSpan objects from workload execution.

    Returns:
        List of tool names in the order they were called.
    """
    return [str(attrs[TOOL_NAME_ATTR]) for attrs in _tool_call_attributes(spans)]


def extract_tool_calls(
    spans: Sequence[ReadableSpan],
    include_args: bool = True,
) -> list[ToolCall]:
    """Extract the tool calls from execution spans.

    Args:
        spans: List of ReadableSpan objects from workload execution.
        include_args: When False, skip parsing `input.value` and return
            ToolCall objects with `args={}`. Use for evaluators that only
            need name/id (count, order) — avoids a parse per span on large
            traces.

    Returns:
        List of tool calls with their arguments.
    """
    return [
        _build_tool_call(attrs, include_args) for attrs in _tool_call_attributes(spans)
    ]


def _framework_tool_output(output: Any) -> Any:
    """Return the result of a tool from the `output.value` of a framework span.

    An object holds the result in `content`, at the top level or, in a serialized
    LangChain message, under `data`. Any other value is the result itself.
    """
    parsed = output
    if isinstance(output, str):
        try:
            parsed = json.loads(output)
        except ValueError:  # JSONDecodeError is a ValueError
            return output
    # An empty object is a result too, a message always has fields.
    if not isinstance(parsed, dict) or not parsed:
        return str(output)
    if "content" in parsed:
        return parsed["content"]
    message = parsed.get("data")
    return message.get("content", "") if isinstance(message, dict) else ""


def extract_tool_calls_outputs(spans: Sequence[ReadableSpan]) -> list[ToolOutput]:
    """Extract the outputs of the tool calls from execution spans.

    Args:
        spans: List of ReadableSpan objects from workload execution.

    Returns:
        List of tool calls outputs.
    """
    tool_calls_outputs = []
    for attrs in _tool_call_attributes(spans):
        tool_name = str(attrs[TOOL_NAME_ATTR])
        tool_id = _tool_id_from(attrs)
        if "output.value" in attrs:
            final_output = _framework_tool_output(attrs["output.value"])
        else:
            # UiPath's own spans hold the plain result, without ".value".
            final_output = attrs.get("output", "")

        tool_output = ToolOutput(
            name=tool_name,
            output="" if final_output is None else str(final_output),
            id=tool_id,
        )
        tool_output._id_or_name = _NAMED_BY_ID_OR_NAME in attrs
        tool_calls_outputs.append(tool_output)
    return tool_calls_outputs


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


def _call_matches_key(call: ToolCall, expected_key: str) -> bool:
    """`_match_key` for a tool call."""
    return _match_key(call.name, call.id, expected_key, call._id_or_name)


def _strict_order_score(
    actual: Sequence[ToolCall],
    expected: Sequence[str],
    justification: dict[str, Any],
) -> tuple[float, dict[str, Any]]:
    """Strict-mode evaluation — only an exact positional match scores 1.0."""
    if len(actual) != len(expected):
        return 0.0, justification
    for i, key in enumerate(expected):
        if not _call_matches_key(actual[i], key):
            return 0.0, justification
    justification["lcs"] = list(expected)
    return 1.0, justification


def _build_lcs_dp(
    actual: Sequence[ToolCall], expected: Sequence[str]
) -> list[list[int]]:
    """Fill the LCS dynamic-programming table for id-aware matching."""
    m, n = len(actual), len(expected)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if _call_matches_key(actual[i - 1], expected[j - 1]):
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
    return dp


def _reconstruct_lcs(
    actual: Sequence[ToolCall],
    expected: Sequence[str],
    dp: list[list[int]],
) -> list[str]:
    """Walk the DP table backwards to recover the LCS as a list of expected keys."""
    lcs: list[str] = []
    i, j = len(actual), len(expected)
    while i > 0 and j > 0:
        if _call_matches_key(actual[i - 1], expected[j - 1]):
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
    actual_tool_calls: Sequence[ToolCall],
    expected_tool_calls_keys: Sequence[str],
    strict: bool = False,
) -> tuple[float, dict[str, Any]]:
    """LCS-based ordering score with id-aware matching.

    Identical scoring algorithm to `tool_calls_order_score`, but each expected
    key string is allowed to match either the actual call's `id` or its
    `name`. Use this when eval-set criteria may be authored against the
    stable tool id so renames of `name` don't silently break ordering checks.

    Args:
        actual_tool_calls: ToolCall objects in the actual order. Each may carry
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
        if c.id is None or (c._id_or_name and c.id not in expected_tool_calls_keys)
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


def tool_calls_count_score(
    actual_tool_calls_count: Mapping[str, int],
    expected_tool_calls_count: Mapping[str, tuple[str, int]],
    strict: bool = False,
    justification_key: str = "explained_tool_calls_count",
) -> tuple[float, dict[str, Any]]:
    """Check if the expected tool call counts match the actual tool call counts.

    Args:
        actual_tool_calls_count: Mapping of tool names to their actual call counts.
        expected_tool_calls_count: Mapping of tool names to expected (comparator, count) tuples.
        strict: If True, the function will return 0 if not all expected tool calls are matched.
        justification_key: Key to use for the justification in the returned dict.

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
        # Raw key first (id-keyed / exact-match), then sanitised (legacy display-name). `is None` not `or`: count of 0 is a hit.
        actual_count = actual_tool_calls_count.get(tool_name)
        if actual_count is None:
            actual_count = actual_tool_calls_count.get(
                _sanitize_tool_name(tool_name), 0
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


def _arguments_match(actual: ToolCall, expected: ToolCall, subset: bool) -> bool:
    """Whether the call has the expected arguments, and no others unless subset."""
    if not subset:
        return actual.args == expected.args
    return all(
        key in actual.args and actual.args[key] == value
        for key, value in expected.args.items()
    )


def _assign_calls(
    actual_tool_calls: list[ToolCall],
    expected_tool_calls: list[ToolCall],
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
            if _calls_match(call, expected) and _arguments_match(call, expected, subset)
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


def tool_calls_args_score(
    actual_tool_calls: list[ToolCall],
    expected_tool_calls: list[ToolCall],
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
    assigned = _assign_calls(actual_tool_calls, expected_tool_calls, subset)

    for expected_idx, expected_tool_call in enumerate(expected_tool_calls):
        for idx, call in enumerate(actual_tool_calls):
            if _calls_match(call, expected_tool_call) and idx not in visited:
                args_match = assigned.get(expected_idx) == idx
                if not args_match and _arguments_match(
                    call, expected_tool_call, subset
                ):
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
    actual_tool_calls_outputs: list[ToolOutput],
    expected_tool_calls_outputs: list[ToolOutput],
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
            if _calls_match(actual_tool_call_output, expected_tool_call_output):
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


def _format_workload_output(workload_output: dict[str, Any] | str) -> str:
    """Render a workload's own output for the run-history string."""
    if isinstance(workload_output, str):
        return workload_output
    try:
        return json.dumps(workload_output, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(workload_output)


@accepts_old_keyword
def trace_to_str(
    workload_trace: Sequence[ReadableSpan],
    workload_output: dict[str, Any] | str | None = None,
) -> str:
    """Convert OTEL spans to a platform-style workload run history string.

    Creates a similar structure to LangChain message processing but using OTEL spans.
    Tool spans (spans with 'tool.name' attribute) are rendered as the trajectory;
    the workload's own output is appended as a final "Agent Output" block.

    LLM spans are deliberately not rendered — they carry the full system prompt
    and would swamp the judge's context. `workload_output` is the workload's
    answer, so it is passed in rather than recovered from the trace.

    Args:
        workload_trace: List of ReadableSpan objects from the workload execution
        workload_output: The workload's own output. Omit it to render the tool
            calls alone.

    Returns:
        String representation of the workload run history in platform format
    """
    platform_history = []
    seen_tool_calls = set()

    searches = searches_by_tool_span(workload_trace)
    document_limit = limit_per_document(searches.values())
    pairs = _pair_with_framework_spans(workload_trace)
    uipath_span_of = {id(other): span for span, other in pairs}
    reported_by_framework = {id(span) for span, _ in pairs}
    # The UiPath span names every argument, the framework's may hold only a value.
    arguments_by_span = {
        id(other): span.attributes["input"]
        for span, other in pairs
        if span.attributes and span.attributes.get("input")
    }

    for span in workload_trace:
        if span.attributes and (tool_name := span.attributes.get(TOOL_NAME_ATTR)):
            if id(span) in reported_by_framework:
                continue

            # Get span timing information
            start_time = span.start_time
            end_time = span.end_time

            # Convert nanoseconds to datetime if needed
            if isinstance(start_time, int):
                start_timestamp = datetime.fromtimestamp(start_time / 1e9)
            else:
                start_timestamp = start_time  # type:ignore

            if isinstance(end_time, int):
                end_timestamp = datetime.fromtimestamp(end_time / 1e9)
            else:
                end_timestamp = end_time  # type:ignore

            timestamp_str = (
                start_timestamp.strftime("%Y-%m-%d %H:%M:%S") if start_timestamp else ""
            )

            # Get tool call information
            # UiPath's own spans name these without ".value".
            tool_args: Any = arguments_by_span.get(
                id(span),
                span.attributes.get("input.value", span.attributes.get("input", {})),
            )
            own_result = span.attributes.get(
                "output.value", span.attributes.get("output", {})
            )
            search = search_of(uipath_span_of.get(id(span), span), searches)
            if search and (not own_result or recorded_result(search) is not None):
                tool_result = describe_search(search, document_limit)
            else:
                tool_result = str(own_result).strip()

            span_id = (
                span.context.span_id
                if span.context
                else str(hash(f"{tool_name}_{timestamp_str}"))
            )

            # De-duplicate tool calls based on span ID
            if span_id in seen_tool_calls:
                continue
            seen_tool_calls.add(span_id)

            # Add tool selection (equivalent to AIMessage with tool_calls)
            platform_history.append(f"[{timestamp_str}] LLM Response:")
            platform_history.append("  Agent Selected 1 Tool(s):")
            platform_history.append("")
            platform_history.append(f"  Tool: {tool_name}")
            platform_history.append(f"  Arguments: {str(tool_args)}")
            platform_history.append("")

            # Add tool response (equivalent to ToolMessage)
            end_timestamp_str = (
                end_timestamp.strftime("%Y-%m-%d %H:%M:%S")
                if end_timestamp
                else timestamp_str
            )
            platform_history.append(
                f"[{end_timestamp_str}] Tool Call Response - {tool_name}:"
            )
            platform_history.append(f"{tool_result}")
            platform_history.append("")

    if workload_output is not None:
        platform_history.append("Agent Output:")
        platform_history.append(_format_workload_output(workload_output))
        platform_history.append("")

    return "\n".join(platform_history)
