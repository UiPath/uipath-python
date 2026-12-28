"""Deterministic Agent Builder assertions on selected output values."""


def contains(actual: object, expected: object, *, negated: bool = False) -> bool:
    """Case-sensitive substring or typed element membership."""
    if isinstance(actual, str) and isinstance(expected, str) and expected.strip():
        match = expected in actual
    elif isinstance(actual, list) and expected is not None:
        # A JSON boolean must not compare equal to the number one.
        match = any(
            type(item) is type(expected) and item == expected for item in actual
        )
    else:
        raise ValueError("Contains needs a string pair or a list and an element")
    return match != negated


def regex_match(actual: object, pattern: object, *, negated: bool = False) -> bool:
    """Search with the two-second RegexAssertion match budget."""
    if (
        not isinstance(actual, str)
        or not isinstance(pattern, str)
        or not pattern.strip()
    ):
        raise ValueError("Regex needs a string output and a non-empty pattern")
    import regex

    try:
        match = regex.search(pattern, actual, timeout=2.0) is not None
    except regex.error as exc:
        raise ValueError("Invalid regular expression") from exc
    return match != negated
