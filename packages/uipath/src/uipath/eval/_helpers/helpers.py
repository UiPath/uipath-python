"""Helper functions for evaluation process."""

import functools
import json
import logging
import time
from collections.abc import Callable
from typing import Any, cast

from pydantic import JsonValue
from pydantic_core import to_json

from ..models import ErrorEvaluationResult, EvaluationResult
from .renamed_keyword import with_new_keyword

logger = logging.getLogger(__name__)


def is_empty_value(value: Any) -> bool:
    """Check if a value is empty or contains only empty values.

    Handles multiple cases:
    - None or empty string
    - String with only whitespace
    - Dict where all values are empty strings or whitespace
    - Empty list or dict
    """
    if value is None:
        return True

    if isinstance(value, str):
        return not value.strip()

    if isinstance(value, dict):
        if not value:  # Empty dict
            return True
        # Check if all values are empty strings
        return all(isinstance(v, str) and not v.strip() for v in value.values())

    if isinstance(value, list):
        return len(value) == 0

    return False


def to_json_value(value: Any) -> JsonValue:
    """Return a JSON-compatible copy of value for an evaluator justification.

    Models are dumped, tuples and sets become lists, NaN and infinity become
    null, and anything the JSON encoder cannot represent falls back to ``str()``.
    """
    return cast(
        JsonValue, json.loads(to_json(value, fallback=str, inf_nan_mode="null"))
    )


def boolean_to_text(value: Any) -> Any:
    """Write a boolean as JSON does. In Python, str(True) is "True"."""
    return json.dumps(value) if isinstance(value, bool) else value


def track_evaluation_metrics(func: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator to track evaluation metrics and handle errors gracefully."""

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> EvaluationResult:
        start_time = time.time()
        kwargs = with_new_keyword(func, kwargs)
        try:
            result = await func(*args, **kwargs)
        except Exception as e:
            logger.warning("Evaluator raised an exception", exc_info=True)
            result = ErrorEvaluationResult.from_exception(
                e, evaluation_time=time.time() - start_time
            )
        end_time = time.time()
        execution_time = end_time - start_time

        result.evaluation_time = execution_time
        return result

    return wrapper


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
