"""Similarity of two numbers, shared by the JSON similarity evaluators."""

import math

# Large enough to survive summing over many leaves, small enough not to be seen
# as a real difference in the score.
_MAX_SCORE_OF_DIFFERENT_INTEGERS = 1.0 - 1e-9


def compare_numbers(expected: int | float, actual: int | float) -> float:
    """Score how close two numbers are, from 0 to 1.

    Two integers are compared without converting them to floats. Long ids such as
    9007199254740992 and 9007199254740993 are the same float and would otherwise get
    the full score.

    Args:
        expected: The number that is expected.
        actual: The number to compare with it.

    Returns:
        1.0 if the numbers are equal, otherwise 1 minus the relative difference.
    """
    if isinstance(expected, int) and isinstance(actual, int):
        return _compare_integers(expected, actual)
    try:
        expected, actual = float(expected), float(actual)
    except OverflowError:
        # Only one of them is an integer, and it is larger than any float.
        return 0.0
    if not (math.isfinite(expected) and math.isfinite(actual)):
        both_nan = math.isnan(expected) and math.isnan(actual)
        return 1.0 if both_nan or expected == actual else 0.0
    if math.isclose(expected, 0.0, abs_tol=1e-12):
        return 1.0 if math.isclose(actual, 0.0, abs_tol=1e-12) else 0.0
    ratio = abs(expected - actual) / abs(expected)
    return max(0.0, min(1.0, 1.0 - ratio))


def _compare_integers(expected: int, actual: int) -> float:
    if expected == actual:
        return 1.0
    difference = abs(expected - actual)
    if expected == 0 or difference >= abs(expected):
        return 0.0
    return min(_MAX_SCORE_OF_DIFFERENT_INTEGERS, 1.0 - difference / abs(expected))
