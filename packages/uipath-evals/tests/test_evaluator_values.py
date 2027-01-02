from typing import Any

import pytest

from uipath_evals.evaluators.types import EvaluatorType
from uipath_evals.evaluators.values import (
    boolean_to_text,
    is_empty_value,
    to_json_value,
)


@pytest.mark.parametrize("value", [None, "", "  ", {}, {"a": " "}, []])
def test_empty_values(value: Any) -> None:
    assert is_empty_value(value)


@pytest.mark.parametrize("value", [0, False, "a", {"a": 0}, [None]])
def test_values_that_are_not_empty(value: Any) -> None:
    assert not is_empty_value(value)


def test_a_value_becomes_json() -> None:
    value = {"tuple": (1, 2), "nan": float("nan"), "type": EvaluatorType.CONTAINS}
    assert to_json_value(value) == {
        "tuple": [1, 2],
        "nan": None,
        "type": "uipath-contains",
    }


def test_a_boolean_is_written_as_in_json() -> None:
    assert boolean_to_text(True) == "true"
    assert boolean_to_text(1) == 1
