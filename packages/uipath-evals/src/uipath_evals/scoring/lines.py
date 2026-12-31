"""Splitting outputs into lines."""

from typing import Any


def split_into_lines(
    text: Any, delimiter: str, target_output_key: str | None = None
) -> list[str]:
    """Split text into lines using the configured delimiter.

    Args:
        text: The text to split (can be str or dict)
        delimiter: The delimiter to split on
        target_output_key: Optional key to extract from dict before splitting

    Returns:
        List of lines (empty lines filtered out)
    """
    # Handle dict case (when target_output_key is provided and != "*")
    if target_output_key and target_output_key != "*":
        if isinstance(text, dict) and target_output_key in text:
            text = text[target_output_key]

    # Convert to string if needed
    if not isinstance(text, str):
        text = str(text)

    # A Windows line ending separates lines too. Its "\r" is not part of the line.
    if delimiter == "\n":
        text = text.replace("\r\n", "\n")

    # Split by delimiter and filter empty lines
    lines = text.split(delimiter)
    return [line for line in lines if line.strip()]


def wrap_line_in_structure(line: Any, target_output_key: str | None = None) -> Any:
    """Wrap a line in the appropriate structure based on target_output_key.

    Args:
        line: The line to wrap
        target_output_key: The target output key (use "*" or None for no wrapping)

    Returns:
        Either the line directly (if "*") or wrapped in a dict
    """
    if not target_output_key or target_output_key == "*":
        return line
    return {target_output_key: line}
