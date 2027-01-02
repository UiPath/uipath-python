"""Whether two JSON values are the same."""

from typing import Any


def json_equal(actual: Any, expected: Any, *, case_sensitive: bool = True) -> bool:
    """Whether two JSON values are equal at every level. In Python, True == 1."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            json_equal(value, expected[key], case_sensitive=case_sensitive)
            for key, value in actual.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            json_equal(value, other, case_sensitive=case_sensitive)
            for value, other in zip(actual, expected, strict=True)
        )
    if isinstance(actual, str) and isinstance(expected, str) and not case_sensitive:
        return actual.lower() == expected.lower()
    return actual == expected
