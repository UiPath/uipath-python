"""`spans: null` says there is no trace, `spans: []` that the agent made no calls."""

from pathlib import Path
from typing import Any

import pytest

from tests.cli.eval.test_score_only import EXACT_MATCH_CONFIG, _check, _score
from uipath.eval.scoring import ScoringResult

TOOL_COUNT = {
    "version": "1.0",
    "id": "calls",
    "evaluatorTypeId": "uipath-tool-call-count",
    "evaluatorConfig": {
        "name": "calls",
        "defaultEvaluationCriteria": {"toolCallsCount": {"get_price": ["=", 1]}},
    },
}
COUNTS = (
    "return NumericEvaluationResult(score=len(workload_execution.workload_trace) == 0)"
)


@pytest.fixture
def custom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path / "evaluations" / "evaluators" / "custom"


async def _one(tmp_path: Path, config: dict[str, Any], **item: Any) -> ScoringResult:
    row = {"evalItemId": "row", "output": {"total": 3}, **item}
    return (await _score(tmp_path, config, items=[row]))[("row", config["id"])]


def _is_trace_missing(result: ScoringResult) -> bool:
    return (
        result.score_type == "error"
        and result.error is not None
        and result.error.code == "TraceMissing"
    )


@pytest.mark.parametrize(
    "body",
    [
        COUNTS,
        "return NumericEvaluationResult(score=len(workload_execution.agent_trace))",
        "copied = workload_execution.model_copy(deep=True)\n"
        "return NumericEvaluationResult(score=len(copied.workload_trace))",
        "return NumericEvaluationResult(score=len(getattr(workload_execution, 'workload_trace', [])))",
        "text = workload_execution.model_dump_json()\n"
        "return NumericEvaluationResult(score=0, details=text)",
        # An evaluator that swallows the error would store a 0 that looks real.
        "try:\n"
        "    calls = len(workload_execution.workload_trace)\n"
        "except Exception:\n"
        "    calls = 0\n"
        "return NumericEvaluationResult(score=calls)",
    ],
    ids=["field", "old_name", "deep_copy", "getattr", "dump", "swallowed"],
)
async def test_reading_a_missing_trace_is_an_error(
    tmp_path: Path, custom: Path, body: str
):
    result = await _one(tmp_path, _check(custom, "reads", body), spans=None)

    assert _is_trace_missing(result), result


async def test_a_built_in_tool_call_evaluator_needs_the_trace(
    tmp_path: Path, custom: Path
):
    assert _is_trace_missing(await _one(tmp_path, TOOL_COUNT, spans=None))

    no_calls = await _one(tmp_path, TOOL_COUNT, spans=[])
    assert (no_calls.error, no_calls.score) == (None, 0.0)


async def test_a_request_without_spans_has_no_trace(tmp_path: Path, custom: Path):
    assert _is_trace_missing(await _one(tmp_path, _check(custom, "reads", COUNTS)))


async def test_an_empty_trace_means_no_calls(tmp_path: Path, custom: Path):
    result = await _one(tmp_path, _check(custom, "reads", COUNTS), spans=[])

    assert (result.error, result.score) == (None, 1.0)


async def test_an_evaluator_that_does_not_read_the_trace_scores_as_usual(
    tmp_path: Path, custom: Path
):
    config = _check(
        custom,
        "output",
        "changed = workload_execution.model_copy(update={'workload_output': {'total': 4}})\n"
        "return NumericEvaluationResult(\n"
        "    score=workload_execution.workload_output['total'] + changed.workload_output['total']\n"
        ")",
    )

    result = await _one(tmp_path, config, spans=None)

    assert (result.error, result.score) == (None, 7.0)


async def test_a_line_by_line_evaluator_does_not_need_the_trace(
    tmp_path: Path, custom: Path
):
    config = {
        **EXACT_MATCH_CONFIG,
        "evaluatorConfig": {
            "name": "lines",
            "targetOutputKey": "text",
            "lineByLineEvaluator": True,
        },
    }

    result = await _one(
        tmp_path,
        config,
        output={"text": "a\nb"},
        expectedOutput={"text": "a\nc"},
        spans=None,
    )

    assert (result.error, result.score) == (None, 0.5)


async def test_a_missing_trace_only_affects_the_evaluator_that_reads_it(
    tmp_path: Path, custom: Path
):
    reads = _check(custom, "reads", COUNTS)
    fine = _check(custom, "fine", "return NumericEvaluationResult(score=1)")
    rows = [
        {"evalItemId": "without", "spans": None},
        {"evalItemId": "with", "spans": []},
    ]

    results = await _score(tmp_path, reads, fine, items=rows)

    assert {key: r.error and r.error.code for key, r in results.items()} == {
        ("without", "reads"): "TraceMissing",
        ("without", "fine"): None,
        ("with", "reads"): None,
        ("with", "fine"): None,
    }
