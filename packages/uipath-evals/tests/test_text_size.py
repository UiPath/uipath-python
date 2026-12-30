from typing import Any

import pytest

from uipath_evals.scoring import json_similarity
from uipath_evals.scoring.edit_distance import character_pairs
from uipath_evals.scoring.json_similarity import check_text_size

LIMIT = 100


@pytest.fixture(autouse=True)
def small_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(json_similarity, "MAX_CHARACTER_PAIRS", LIMIT)


@pytest.mark.parametrize(
    ("expected", "actual"),
    [
        ("a" * 10, "b" * 10),
        ({"x": "a" * 5, "y": ["a" * 5]}, {"x": "b" * 10, "y": ["b" * 10]}),
        ("a" * 1000, "a" * 1000),
        ("a" * 1000 + "x" + "b" * 1000, "a" * 1000 + "y" + "b" * 1000),
        ({"only expected": "a" * 1000}, {"only actual": "b" * 1000}),
        ("a" * 1000, 3),
    ],
)
def test_up_to_the_limit_is_compared(expected: Any, actual: Any) -> None:
    check_text_size(expected, actual)


@pytest.mark.parametrize(
    ("expected", "actual", "pairs"),
    [
        ("a" * 10, "b" * 11, 110),
        ({"x": "a" * 10, "y": ["a"]}, {"x": "b" * 10, "y": ["b"]}, 101),
    ],
)
def test_above_the_limit_is_refused(expected: Any, actual: Any, pairs: int) -> None:
    message = f"too long to compare: {pairs} character pairs, and the limit is 100"
    with pytest.raises(ValueError, match=message):
        check_text_size(expected, actual)


def test_only_the_part_that_differs_counts() -> None:
    assert character_pairs("same abc same", "same xy same") == 6
