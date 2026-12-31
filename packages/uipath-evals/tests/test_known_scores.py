"""A score that moves needs a new minor version, released SDKs pin the old one."""

import json
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from uipath_evals.scoring.csv_match import (
    extract_csv_content,
    extract_single_record,
    parse_target_columns,
    split_records,
    values_match,
)
from uipath_evals.scoring.json_similarity import compare_tokens
from uipath_evals.scoring.lines import split_into_lines
from uipath_evals.scoring.number_text import (
    number_equals_text,
    text_to_number,
    with_plain_numbers,
)
from uipath_evals.scoring.output_path import resolve_output_path
from uipath_evals.scoring.tool_order import tool_calls_order_score_with_ids
from uipath_evals.scoring.tool_scores import (
    tool_calls_args_score,
    tool_calls_count_score,
    tool_calls_output_score,
)

MINOR = ".".join(version("uipath-evals").split(".")[:2])
KNOWN_SCORES = Path(__file__).parent / "known_scores" / f"{MINOR}.json"


def _json_similarity(expected: Any, actual: Any) -> float:
    matched, total = compare_tokens(expected, actual)
    return matched / total


def _long_texts(expected: str, actual: str, times: int) -> float:
    return _json_similarity(expected * times, actual * times)


def _csv_match(columns: str, expected: Any, actual: Any) -> bool:
    names = parse_target_columns(columns)
    expected_record, actual_record = (
        extract_single_record(extract_csv_content(value), names)
        for value in (expected, actual)
    )
    return values_match(actual_record, expected_record)


def _tool_count(actual: Any, expected: Any, strict: bool) -> float:
    return tool_calls_count_score(actual, expected, strict)[0]


def _tool_order(actual: Any, expected: Any, strict: bool) -> float:
    calls = [
        SimpleNamespace(name=name, id=tool_id, id_or_name=bool(either))
        for name, tool_id, *either in actual
    ]
    return tool_calls_order_score_with_ids(calls, expected, strict)[0]


def _calls(rows: Any, value: str) -> Any:
    return [
        SimpleNamespace(name=name, id=tool_id, id_or_name=False, **{value: given})
        for name, tool_id, given in rows
    ]


def _tool_args(actual: Any, expected: Any, strict: bool, subset: bool) -> float:
    return tool_calls_args_score(
        _calls(actual, "args"), _calls(expected, "args"), strict, subset
    )[0]


def _tool_output(actual: Any, expected: Any, strict: bool) -> float:
    return tool_calls_output_score(
        _calls(actual, "output"), _calls(expected, "output"), strict
    )[0]


RULES: dict[str, Callable[..., Any]] = {
    "json_similarity": _json_similarity,
    "long_texts": _long_texts,
    "csv_match": _csv_match,
    "csv_records": split_records,
    "number_equals_text": number_equals_text,
    "text_to_number": text_to_number,
    "with_plain_numbers": with_plain_numbers,
    "output_path": resolve_output_path,
    "lines": split_into_lines,
    "tool_count": _tool_count,
    "tool_order": _tool_order,
    "tool_args": _tool_args,
    "tool_output": _tool_output,
}


@pytest.mark.parametrize("rule", RULES)
def test_results_only_move_with_a_new_minor_version(rule: str) -> None:
    assert KNOWN_SCORES.exists(), f"Add the results of version {MINOR}."
    rows = json.loads(KNOWN_SCORES.read_text(encoding="utf-8"))[rule]
    # As JSON, so that 10 and 10.0 differ.
    moved = [
        (row, result)
        for row in rows
        if json.dumps(result := RULES[rule](*row[:-1])) != json.dumps(row[-1])
    ]
    assert not moved, "Raise the minor version and add its file to known_scores."
