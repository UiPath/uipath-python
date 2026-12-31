"""Checks and conversions of the values an evaluator reports."""

import json
from typing import Any, cast

from pydantic import JsonValue
from pydantic_core import to_json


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
