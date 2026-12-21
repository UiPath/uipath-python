"""CSV column equality, independent of SDK execution and attachment handling."""

import csv
import io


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
