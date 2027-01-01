import math
import re
from typing import Any

import pytest

from uipath_evals.scoring.edit_distance import levenshtein_distance
from uipath_evals.scoring.json_similarity import (
    compare_strings,
    compare_tokens,
    count_leaves,
)
from uipath_evals.scoring.lines import (
    split_into_lines,
    wrap_line_in_structure,
)
from uipath_evals.scoring.number_similarity import compare_numbers
from uipath_evals.scoring.number_text import (
    is_number,
    number_equals_text,
    number_value,
    text_to_number,
    with_plain_numbers,
)
from uipath_evals.scoring.output_path import resolve_output_path


@pytest.mark.parametrize(
    "source,target,distance",
    [
        ("", "", 0),
        ("abc", "", 3),
        ("same", "same", 0),
        ("kitten", "sitting", 3),
        ("ab", "xaby", 2),
        ("flaw", "lawn", 2),
    ],
)
def test_edit_distance(source: str, target: str, distance: int) -> None:
    assert levenshtein_distance(source, target) == distance
    assert levenshtein_distance(target, source) == distance


@pytest.mark.parametrize(
    "expected,actual,score",
    [
        (10, 10.0, 1.0),
        (10, 9, 0.9),
        (10, 30, 0.0),
        (0, 1, 0.0),
        (0.0, 0.0, 1.0),
        (0.0, 0.5, 0.0),
        (math.nan, math.nan, 1.0),
        (math.inf, 1.0, 0.0),
        (10**400, 1.0, 0.0),
    ],
)
def test_number_similarity(expected: float, actual: float, score: float) -> None:
    assert compare_numbers(expected, actual) == pytest.approx(score)


def test_long_integers_that_share_a_float_differ() -> None:
    assert compare_numbers(9007199254740992, 9007199254740993) < 1.0


def test_numbers_written_as_text() -> None:
    assert not is_number(True)
    assert number_value("02134") is None
    assert number_equals_text(10, "10.0")
    assert not number_equals_text("10", "10")
    assert text_to_number("1.5") == 1.5
    assert text_to_number("7") == 7
    assert text_to_number("n/a") == "n/a"
    assert repr(with_plain_numbers({"a": [10.0, 1.5]})) == "{'a': [10, 1.5]}"


@pytest.mark.parametrize(
    "expected,actual,leaves",
    [
        ({"a": 1, "b": "x"}, {"a": 1, "b": "x", "extra": 2}, (2.0, 2.0)),
        ({"a": 1, "b": {"c": 1, "d": 2}}, {"a": 1}, (1.0, 3.0)),
        ([1, 2, 3], [1, 2], (2.0, 3.0)),
        ([1, 2], [1, 2, 3], (2.0, 2.0)),
        ({"a": [1, 2]}, "text", (0.0, 2.0)),
        (True, False, (0.0, 1.0)),
        (True, True, (1.0, 1.0)),
        (None, None, (1.0, 1.0)),
        ("abcd", "abcx", (0.75, 1.0)),
        ([], [], (1.0, 1.0)),
        ([], [0], (0.0, 1.0)),
        ({}, {}, (1.0, 1.0)),
        ({}, {"a": 1}, (0.0, 1.0)),
        ([], {}, (0.0, 1.0)),
        ({"a": "x", "b": []}, {"a": "x", "b": [0, 1, 2]}, (1.0, 2.0)),
        ({"a": "x", "b": []}, {"a": "x"}, (1.0, 2.0)),
        ([[], 1], [[], 1], (2.0, 2.0)),
    ],
)
def test_json_similarity(
    expected: object, actual: object, leaves: tuple[float, float]
) -> None:
    assert compare_tokens(expected, actual) == leaves


def test_empty_strings_match_and_an_empty_container_is_one_leaf() -> None:
    assert compare_strings("", "") == (1.0, 1.0)
    assert count_leaves({"a": [], "b": 1, "c": {}}) == 3.0


def test_output_path() -> None:
    output = {"items": [{"name": "a"}, {"name": "b"}]}
    assert resolve_output_path(output, "*") is output
    assert resolve_output_path(output, "items[1].name") == "b"
    with pytest.raises(KeyError):
        resolve_output_path(output, "missing")
    with pytest.raises(IndexError):
        resolve_output_path(output, "items[5]")
    with pytest.raises(TypeError):
        resolve_output_path(output, "items.name")
    with pytest.raises(TypeError):
        resolve_output_path({"a": 1}, "a[0]")
    with pytest.raises(ValueError):
        resolve_output_path(output, "")


@pytest.mark.parametrize(
    "path",
    ["a..b", ".a", "a.", "items[0]junk", "items.[0]", "items[", "items[]", "a[b]"],
)
def test_a_malformed_output_path_fails_and_is_named(path: str) -> None:
    output = {"a": {"b": 1}, "items": [{"junk": 2}]}
    with pytest.raises(ValueError, match=re.escape(f"Invalid path: '{path}'")):
        resolve_output_path(output, path)


@pytest.mark.parametrize(
    ("output", "path"),
    [
        ([{"b": 1}], "[0].b"),
        ({"m": [[0, 1]]}, "m[0][1]"),
        ({"agent-1": {"Line Item": 1}}, "agent-1.Line Item"),
        ({"$a": {"*": 1}}, "$a.*"),
    ],
)
def test_unusual_but_valid_output_paths(output: Any, path: str) -> None:
    assert resolve_output_path(output, path) == 1


def test_lines() -> None:
    assert split_into_lines({"out": "a\n\nb"}, "\n", "out") == ["a", "b"]
    assert split_into_lines(12, "\n") == ["12"]
    assert split_into_lines("a\r\nb\r\nc", "\n") == ["a", "b", "c"]
    assert split_into_lines("a\r\nb|c", "|") == ["a\r\nb", "c"]
    assert wrap_line_in_structure("a", "*") == "a"
    assert wrap_line_in_structure("a", "out") == {"out": "a"}
