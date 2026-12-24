"""CSV column equality, independent of SDK execution and attachment handling."""

import csv
import io
from dataclasses import dataclass
from itertools import zip_longest


def _record(content: str, columns: list[str]) -> list[str]:
    try:
        rows = csv.reader(io.StringIO(content, newline=""), strict=True)
        headers = next(rows, [])
        if not headers:
            raise ValueError("CSV must contain headers")
        index = {key.lower(): i for i, key in enumerate(headers)}
        if len(index) != len(headers):
            raise ValueError("Duplicate CSV headers")
        missing = [key for key in columns if key.lower() not in index]
        if missing:
            raise ValueError(f"Missing columns: {', '.join(missing)}")
        record = next((row for row in rows if row), None)
        if record is None:
            raise ValueError("CSV must contain one data row")
        return [record[index[key.lower()]].strip() for key in columns]
    except (csv.Error, IndexError) as exc:
        raise ValueError(f"Invalid CSV format: {exc}") from exc


def csv_column_match(actual: str, expected: str, target_columns: str) -> bool:
    """Compare the first record. Header lookup ignores case, values retain case."""
    columns = [key.strip() for key in target_columns.split(",") if key.strip()]
    if not columns:
        raise ValueError("At least one target column must be specified")
    return _record(actual, columns) == _record(expected, columns)


@dataclass(frozen=True)
class RecordScore:
    """One aligned record pair; a side is None when its row is missing."""

    actual: str | None
    expected: str | None
    match: bool


def _records(text: str, delimiter: str) -> list[str]:
    if delimiter not in ("\n", "\r\n", "\r"):
        text = text.replace(delimiter, "\n") if delimiter else text
    # Keep the original spelling for row details. csv.reader tracks the
    # physical lines consumed by each logical (possibly multiline) record.
    lines = list(io.StringIO(text, newline=""))
    reader = csv.reader(lines, strict=True)
    result = []
    start = 0
    for _ in reader:
        record = "".join(lines[start : reader.line_num]).rstrip("\r\n")
        start = reader.line_num
        if record.strip():
            result.append(record)
    if not result:
        raise ValueError("CSV must contain at least a header row")
    return result


def csv_record_scores(
    actual: str, expected: str, target_columns: str, delimiter: str = "\n"
) -> list[RecordScore]:
    """Align by position. A missing row always fails, even for empty cells."""
    left = _records(actual, delimiter)
    right = _records(expected, delimiter)
    scores = []
    for a, b in zip_longest(left[1:], right[1:]):
        match = False
        if a is not None and b is not None:
            try:
                match = csv_column_match(
                    left[0] + "\n" + a, right[0] + "\n" + b, target_columns
                )
            except ValueError:
                # Preserve the SDK failed-row policy for invalid columns.
                match = False
        scores.append(RecordScore(a, b, match))
    return scores
