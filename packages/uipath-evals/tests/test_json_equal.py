from typing import Any

import pytest

from uipath_evals.scoring.json_equal import json_equal


@pytest.mark.parametrize(
    "actual,expected,equal",
    [
        (True, 1, False),
        (0, False, False),
        (1, 1.0, True),
        (None, None, True),
        (None, "null", False),
        ({"a": [1, True]}, {"a": [1, True]}, True),
        ({"a": [1, True]}, {"a": [1, 1]}, False),
        ({"a": 1}, {"a": 1, "b": 2}, False),
        ([1], [1, 2], False),
        ("Paris", "paris", False),
    ],
)
def test_json_equal(actual: Any, expected: Any, equal: bool) -> None:
    assert json_equal(actual, expected) is equal


def test_json_equal_without_case() -> None:
    assert json_equal({"a": ["Paris"]}, {"a": ["paris"]}, case_sensitive=False)
    assert not json_equal({"A": 1}, {"a": 1}, case_sensitive=False)
