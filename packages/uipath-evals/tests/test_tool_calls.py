from dataclasses import dataclass, field
from typing import Any

import pytest

from uipath_evals.scoring.tool_match import (
    calls_match,
    count_tool_calls_by_name,
    count_tool_calls_by_name_and_id,
    match_key,
    sanitize_tool_name,
)
from uipath_evals.scoring.tool_order import tool_calls_order_score_with_ids
from uipath_evals.scoring.tool_scores import (
    tool_calls_args_score,
    tool_calls_count_score,
    tool_calls_output_score,
)
from uipath_evals.tool_calls import _parse_tool_args


@dataclass(frozen=True)
class Expected:
    name: str
    id: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    output: str = ""


@dataclass(frozen=True)
class Call(Expected):
    id_or_name: bool = False


def test_a_call_with_an_id_matches_only_by_it() -> None:
    assert calls_match(Call("Search", "s1"), Expected("s1"))
    assert calls_match(Call("Other", "s1"), Expected("Search", "s1"))
    assert not calls_match(Call("Search", "s1"), Expected("Search"))
    assert not calls_match(Call("Search", "s2"), Expected("Search", "s1"))


def test_a_call_named_by_id_or_name_matches_by_either() -> None:
    call = Call("Search", "s1", id_or_name=True)
    assert calls_match(call, Expected("s1"))
    assert calls_match(call, Expected("Search"))
    assert not calls_match(call, Expected("Search", "s2"))
    assert count_tool_calls_by_name_and_id([call]) == {"Search": 1, "s1": 1}
    score, why = tool_calls_order_score_with_ids([call], ["Search"])
    assert score == 1.0
    assert why["actual"] == "['Search']"


def test_match_key() -> None:
    assert match_key("Search", "s1", "s1")
    assert not match_key("Search", "s1", "Search")


def test_a_call_without_an_id_matches_by_cleaned_name() -> None:
    assert sanitize_tool_name(None) == ""
    assert sanitize_tool_name("Web  Search!") == "Web_Search"
    assert calls_match(Call("Web_Search"), Expected("Web Search"))
    assert calls_match(Call("Web_Search"), Expected("Web Search", "s1"))


def test_keys_and_counts() -> None:
    calls = [Call("a"), Call("a"), Call("b", "b1")]
    assert count_tool_calls_by_name_and_id(calls) == {"a": 2, "b1": 1}
    assert count_tool_calls_by_name(calls) == {"a": 2}
    assert count_tool_calls_by_name([Call("b", "b1", id_or_name=True)]) == {"b": 1}


def test_count_finds_another_spelling_only_among_names() -> None:
    by_id = [Call("Search", "Get_Price")]
    counts = count_tool_calls_by_name_and_id(by_id)
    names = count_tool_calls_by_name(by_id)
    expected = {"Get Price": ("=", 0)}
    assert tool_calls_count_score(counts, expected, counts_by_name=names)[0] == 1.0


@pytest.mark.parametrize(
    "actual,expected,strict,score",
    [
        ([], [], False, 1.0),
        (["a"], [], False, 0.0),
        (["a", "b"], ["a", "b"], True, 1.0),
        (["a", "x", "b"], ["a", "b"], True, 0.0),
        (["a", "x", "b"], ["a", "b"], False, 1.0),
        (["b", "a"], ["a", "b"], False, 0.5),
        (["a", "x"], ["a", "y"], True, 0.0),
    ],
)
def test_order(
    actual: list[str], expected: list[str], strict: bool, score: float
) -> None:
    calls = [Call(name) for name in actual]
    assert tool_calls_order_score_with_ids(calls, expected, strict)[0] == score


@pytest.mark.parametrize(
    "actual,expected,strict,score",
    [
        ({}, {}, False, 1.0),
        ({"a": 1}, {}, False, 0.0),
        ({"a": 2}, {"a": (">=", 1), "b": ("=", 1)}, False, 0.5),
        ({"a": 2}, {"a": (">=", 1), "b": ("=", 1)}, True, 0.0),
        ({"Web_Search": 1}, {"Web Search": ("=", 1)}, True, 1.0),
        ({"Web Search": 1}, {"Web_Search": ("=", 1)}, True, 1.0),
        ({"Get Price": 1, "Get  Price": 2}, {"Get_Price": ("=", 3)}, True, 1.0),
        ({"計算": 2}, {"検索": ("=", 0)}, True, 1.0),
    ],
)
def test_count(
    actual: dict[str, int],
    expected: dict[str, tuple[str, int]],
    strict: bool,
    score: float,
) -> None:
    assert tool_calls_count_score(actual, expected, strict)[0] == score


def test_args() -> None:
    actual = [Call("a", args={"x": 1, "y": 2}), Call("b", args={"z": 3})]
    expected = [Expected("a", args={"x": 1}), Expected("b", args={"z": 3})]
    assert tool_calls_args_score([], [])[0] == 1.0
    assert tool_calls_args_score(actual, [])[0] == 0.0
    assert tool_calls_args_score(actual, expected)[0] == 0.5
    assert tool_calls_args_score(actual, expected, strict=True)[0] == 0.0
    assert tool_calls_args_score(actual, expected, subset=True)[0] == 1.0


@pytest.mark.parametrize("subset", [True, False])
@pytest.mark.parametrize(
    "actual,expected,score",
    [(True, 1, 0.0), ({"a": [False]}, {"a": [0]}, 0.0), (1, 1.0, 1.0)],
)
def test_args_tell_booleans_from_numbers(
    actual: Any, expected: Any, subset: bool, score: float
) -> None:
    calls = [Call("a", args={"x": actual})]
    criteria = [Expected("a", args={"x": expected})]
    assert tool_calls_args_score(calls, criteria, subset=subset)[0] == score


def test_output() -> None:
    actual = [Call("a", output="1"), Call("a", output="2")]
    assert tool_calls_output_score([], [])[0] == 1.0
    assert tool_calls_output_score(actual, [])[0] == 0.0
    assert tool_calls_output_score(actual, [Expected("a", output="2")])[0] == 1.0
    missing = [Expected("a", output="1"), Expected("b", output="1")]
    assert tool_calls_output_score(actual, missing)[0] == 0.5
    score, why = tool_calls_output_score(actual, missing, strict=True)
    assert score == 0.0
    assert "No matching actual tool call" in str(why)


def test_count_by_the_written_name_wins_over_the_cleaned_name() -> None:
    actual = {"Web Search": 0, "Web_Search": 3}
    assert tool_calls_count_score(actual, {"Web Search": ("=", 0)})[0] == 1.0


def test_order_reports_the_common_calls() -> None:
    calls = [Call("a"), Call("x"), Call("b")]
    assert tool_calls_order_score_with_ids(calls, ["a", "b"])[1]["lcs"] == ["a", "b"]


@pytest.mark.parametrize("reverse", [False, True])
def test_the_order_of_expected_calls_does_not_change_a_subset_score(
    reverse: bool,
) -> None:
    actual = [
        Call("Search", args={"q": "a", "top": 1}),
        Call("Search", args={"q": "a"}),
    ]
    expected = [
        Expected("Search", args={"q": "a"}),
        Expected("Search", args={"top": 1}),
    ]
    if reverse:
        expected.reverse()

    assert tool_calls_args_score(actual, expected, subset=True)[0] == 1.0


@pytest.mark.parametrize(
    "text", ["[" * 200_000, "{'a':" * 200_000], ids=["lists", "dicts"]
)
def test_deeply_nested_arguments_read_as_none(text: str) -> None:
    assert _parse_tool_args(text) == {}
