"""Comparing chosen columns of two CSV texts."""

import csv
import io
import json
from typing import Any


def extract_csv_content(output: Any) -> str:
    """Extract CSV content from various output formats.

    Args:
        output: The output value (can be string, dict with 'content' key, or other)

    Returns:
        CSV content as string

    Raises:
        ValueError: If output format is invalid or empty
    """
    csv_content = None

    # Handle dict with 'content' property
    if isinstance(output, dict):
        if "content" in output:
            csv_content = output["content"]
        else:
            # Try to serialize as JSON
            csv_content = json.dumps(output)
    # Handle string
    elif isinstance(output, str):
        csv_content = output
    else:
        # Try to convert to string
        csv_content = str(output)

    # Validate content is not empty
    if not csv_content or not csv_content.strip():
        raise ValueError("CSV output is null or empty")

    return csv_content


def parse_target_columns(target_sub_output_key: str) -> list[str]:
    """Parse comma-separated target columns.

    Args:
        target_sub_output_key: Comma-separated column names

    Returns:
        List of column names (trimmed and filtered)

    Raises:
        ValueError: If no valid columns are found
    """
    columns = [col.strip() for col in target_sub_output_key.split(",") if col.strip()]

    if not columns:
        raise ValueError("At least one target column must be specified")

    return columns


def extract_single_record(
    csv_content: str, target_columns: list[str]
) -> dict[str, str]:
    """Extract values for target columns from the first data row of CSV.

    Args:
        csv_content: The CSV content as string
        target_columns: List of column names to extract

    Returns:
        Dictionary mapping column names to values

    Raises:
        ValueError: If CSV format is invalid, headers missing, or columns not found
    """
    try:
        # Create CSV reader
        reader = csv.DictReader(io.StringIO(csv_content))

        # Get headers (field names)
        if reader.fieldnames is None:
            raise ValueError("CSV must contain headers")

        headers = reader.fieldnames

        # Create case-insensitive column mapping
        column_map = {h.lower(): h for h in headers}

        # Validate target columns exist (case-insensitive)
        missing_columns = []
        for col in target_columns:
            if col.lower() not in column_map:
                missing_columns.append(col)

        if missing_columns:
            raise ValueError(f"Missing columns: {', '.join(missing_columns)}")

        # Read first data row
        try:
            row = next(reader)
        except StopIteration as e:
            raise ValueError("CSV must contain one data row") from e

        # Extract target column values
        result = {}
        for col in target_columns:
            actual_col_name = column_map[col.lower()]
            value = row.get(actual_col_name, "")
            # Trim whitespace from values
            result[col] = value.strip() if value else ""

        return result

    except csv.Error as e:
        raise ValueError(f"Invalid CSV format: {e}") from e


def values_match(
    actual_values: dict[str, str], expected_values: dict[str, str]
) -> bool:
    """Compare actual and expected values.

    Args:
        actual_values: Dictionary of actual column values
        expected_values: Dictionary of expected column values

    Returns:
        True if all values match exactly, False otherwise
    """
    for column, expected_value in expected_values.items():
        actual_value = actual_values.get(column)
        # Use exact string comparison (case-sensitive for values)
        if actual_value != expected_value:
            return False
    return True
