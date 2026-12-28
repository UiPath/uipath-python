"""Similarity of two JSON values, leaf by leaf."""

from collections.abc import Iterator
from typing import Any

from .edit_distance import character_pairs, levenshtein_distance
from .number_similarity import compare_numbers
from .number_text import is_number

# About 20 seconds for long texts. Many short ones take longer for the same pairs.
MAX_CHARACTER_PAIRS = 100_000_000_000


def check_text_size(expected: Any, actual: Any) -> None:
    """Raise when the texts of a row are too long to compare."""
    pairs = sum(character_pairs(*texts) for texts in _compared_texts(expected, actual))
    if pairs > MAX_CHARACTER_PAIRS:
        raise ValueError(
            "The texts are too long to compare: "
            f"{pairs:,} character pairs, and the limit is {MAX_CHARACTER_PAIRS:,}. "
            "Compare a smaller field with the target output key, or use another evaluator."
        )


def _compared_texts(expected: Any, actual: Any) -> Iterator[tuple[str, str]]:
    if isinstance(expected, str) and isinstance(actual, str):
        yield expected, actual
    elif isinstance(expected, dict) and isinstance(actual, dict):
        for key in expected.keys() & actual.keys():
            yield from _compared_texts(expected[key], actual[key])
    elif isinstance(expected, list) and isinstance(actual, list):
        for pair in zip(expected, actual, strict=False):
            yield from _compared_texts(*pair)


def compare_tokens(expected_token: Any, actual_token: Any) -> tuple[float, float]:
    """Return how many expected leaves match, and how many there are."""
    if is_number(expected_token) and is_number(actual_token):
        return compare_numbers(expected_token, actual_token), 1.0

    if type(expected_token) is not type(actual_token):
        return 0.0, count_leaves(expected_token)

    if isinstance(expected_token, dict):
        matched_leaves = total_leaves = 0.0
        # Only expected keys count
        for expected_key, expected_value in expected_token.items():
            if isinstance(actual_token, dict) and expected_key in actual_token:
                matched, total = compare_tokens(
                    expected_value, actual_token[expected_key]
                )
            else:
                matched, total = (0.0, count_leaves(expected_value))
            matched_leaves += matched
            total_leaves += total
        return matched_leaves, total_leaves

    if isinstance(expected_token, list):
        matched_leaves = total_leaves = 0.0
        common_length = min(len(expected_token), len(actual_token))
        for index in range(common_length):
            matched, total = compare_tokens(expected_token[index], actual_token[index])
            matched_leaves += matched
            total_leaves += total
        for index in range(common_length, len(expected_token)):
            total_leaves += count_leaves(expected_token[index])
        return (matched_leaves, total_leaves)

    if isinstance(expected_token, bool):
        return (1.0, 1.0) if expected_token == actual_token else (0.0, 1.0)

    if isinstance(expected_token, str):
        return compare_strings(expected_token, actual_token)

    return (1.0, 1.0) if str(expected_token) == str(actual_token) else (0.0, 1.0)


def compare_strings(expected_string: str, actual_string: str) -> tuple[float, float]:
    """Return the similarity of two strings, and the leaf count of 1."""
    total = 1.0
    if not expected_string and not actual_string:
        return 1.0, total
    distance = levenshtein_distance(expected_string, actual_string)
    max_length = max(len(expected_string), len(actual_string))
    similarity = 1.0 - (distance / max_length) if max_length else 1.0
    similarity = max(0.0, min(1.0, similarity))
    return similarity, total


def count_leaves(token_node: Any) -> float:
    """Count the leaves of a JSON value."""
    if isinstance(token_node, dict):
        return sum(count_leaves(child_value) for child_value in token_node.values())
    if isinstance(token_node, list):
        return sum(count_leaves(child_value) for child_value in token_node)
    return 1.0
