"""Matching numbers with the text that writes them."""

import re
from decimal import Decimal
from typing import Any

# No leading zeros: "02134" is a zip code or an account number, not 2134.
_PLAIN_NUMBER = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")


def is_number(value: Any) -> bool:
    """Whether value is a number; a boolean is not."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def number_value(value: Any) -> Decimal | None:
    """The exact value of a number or of a text that writes one, else None."""
    if is_number(value):
        return Decimal(str(value))
    if isinstance(value, str) and _PLAIN_NUMBER.fullmatch(value):
        return Decimal(value)
    return None


def number_equals_text(number: Any, text: Any) -> bool:
    """Whether text writes the same number, such as "10" or "10.0" for 10."""
    if not is_number(number) or not isinstance(text, str):
        return False
    return number_value(number) == number_value(text)


def text_to_number(text: str) -> int | float | str:
    """The number that text writes, or text itself when it writes none."""
    if number_value(text) is None:
        return text
    return float(text) if "." in text else int(text)


def with_plain_numbers(value: Any) -> Any:
    """Value with whole floats as integers at any depth, so 10 and 10.0 read the same."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: with_plain_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [with_plain_numbers(item) for item in value]
    return value
