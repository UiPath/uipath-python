"""Tests for the results table that ``uipath eval`` prints."""

import io
import logging

import pytest
from rich.console import Console

from uipath._cli._evals._console_progress_reporter import ConsoleProgressReporter
from uipath.eval.evaluators import ExactMatchEvaluator
from uipath.eval.models import EvalItemResult, NumericEvaluationResult
from uipath.eval.models.evaluation_set import EvaluationItem
from uipath.eval.runtime.events import (
    EvalItemExceptionDetails,
    EvalRunCreatedEvent,
    EvalRunUpdatedEvent,
    EvalSetRunCreatedEvent,
    EvalSetRunUpdatedEvent,
)


def _evaluator(id: str, name: str) -> ExactMatchEvaluator:
    return ExactMatchEvaluator.model_validate(
        {"id": id, "evaluatorConfig": {"name": name}}
    )


async def test_results_table_shows_each_score_under_its_evaluator() -> None:
    reporter = ConsoleProgressReporter()
    output = io.StringIO()
    reporter.console = Console(file=output, width=200)
    await reporter.handle_create_eval_set_run(
        EvalSetRunCreatedEvent(
            execution_id="set-execution",
            entrypoint="agent.json",
            eval_set_id="set",
            no_of_evals=1,
            evaluators=[
                _evaluator("id-1", "Exact Match"),
                _evaluator("id-2", "Tone Check"),
                _evaluator("id-3", "Tone Check"),
            ],
        )
    )
    await reporter.handle_update_eval_run(
        EvalRunUpdatedEvent(
            execution_id="execution",
            eval_item=EvaluationItem(
                id="item", name="Refund", inputs={}, evaluation_criterias={}
            ),
            eval_results=[
                EvalItemResult(
                    evaluator_id="id-2", result=NumericEvaluationResult(score=0.25)
                ),
                EvalItemResult(
                    evaluator_id="id-1", result=NumericEvaluationResult(score=0.75)
                ),
                EvalItemResult(
                    evaluator_id="id-3", result=NumericEvaluationResult(score=0.95)
                ),
            ],
            success=True,
            agent_output={},
            agent_execution_time=1.0,
            spans=[],
            logs=[],
        )
    )
    output.truncate(0)
    output.seek(0)
    await reporter.handle_update_eval_set_run(
        EvalSetRunUpdatedEvent(
            execution_id="set-execution",
            evaluator_scores={"Exact Match": 0.75, "Tone Check": 0.6},
        )
    )

    rows = [
        [cell.strip() for cell in line.strip("┃│").replace("┃", "│").split("│")]
        for line in output.getvalue().splitlines()
        if line.startswith(("┃", "│"))
    ]
    assert rows == [
        ["Evaluation", "Exact Match", "Tone Check"],
        ["Refund", "0.8", "0.6"],
        ["Average", "0.8", "0.6"],
    ]


@pytest.mark.parametrize("scores", [{}, {"Exact Match": 0.5}])
@pytest.mark.parametrize("crashed", [True, False])
async def test_summary_counts_the_evaluations_that_failed_to_run(
    crashed: bool, scores: dict[str, float]
) -> None:
    reporter = ConsoleProgressReporter()
    output = io.StringIO()
    reporter.console = Console(file=output, width=200)
    for name in ("ok", "other"):
        failed = crashed and name == "other"
        await reporter.handle_update_eval_run(
            EvalRunUpdatedEvent(
                execution_id=name,
                eval_item=EvaluationItem(
                    id=name, name=name, inputs={}, evaluation_criterias={}
                ),
                eval_results=[],
                success=not failed,
                agent_output={},
                agent_execution_time=1.0,
                spans=[],
                logs=[],
                exception_details=EvalItemExceptionDetails(exception=ValueError("x"))
                if failed
                else None,
            )
        )
    await reporter.handle_update_eval_set_run(
        EvalSetRunUpdatedEvent(execution_id="set", evaluator_scores=scores)
    )

    text = output.getvalue()
    assert ("1 of 2 evaluations failed to run" in text) == crashed
    assert ("completed successfully" in text) == (not crashed and not scores)


@pytest.mark.parametrize("text", ["a [/unit]", "[happy] a", "a [red] b", "a :x: \\"])
@pytest.mark.parametrize("success", [True, False])
async def test_names_and_messages_are_printed_as_typed(
    text: str, success: bool
) -> None:
    reporter = ConsoleProgressReporter()
    output = io.StringIO()
    reporter.console.file = output
    reporter.console.width = 200
    item = EvaluationItem(id="item", name=text, inputs={}, evaluation_criterias={})
    log = logging.LogRecord("agent", logging.INFO, "", 0, f"log {text}", None, None)
    await reporter.handle_create_eval_set_run(
        EvalSetRunCreatedEvent(
            execution_id="set",
            entrypoint="agent.json",
            eval_set_id="set",
            no_of_evals=1,
            evaluators=[_evaluator("id-1", f"check {text}")],
        )
    )
    await reporter.handle_create_eval_run(
        EvalRunCreatedEvent(execution_id="run", eval_item=item)
    )
    await reporter.handle_update_eval_run(
        EvalRunUpdatedEvent(
            execution_id="run",
            eval_item=item,
            eval_results=[
                EvalItemResult(
                    evaluator_id="id-1", result=NumericEvaluationResult(score=1.0)
                )
            ],
            success=success,
            agent_output={},
            agent_execution_time=1.0,
            spans=[],
            logs=[log],
            exception_details=None
            if success
            else EvalItemExceptionDetails(
                exception=ValueError(f"error {text}"), runtime_exception=True
            ),
        )
    )
    progress = output.getvalue()
    assert f"○ {text} - Running..." in progress
    assert f"Execution Logs: {text}" in progress
    assert f"log {text}" in progress
    assert (f"check {text}" in progress) == success
    assert (f"error {text}" in progress) == (not success)

    output.truncate(0)
    output.seek(0)
    await reporter.handle_update_eval_set_run(
        EvalSetRunUpdatedEvent(
            execution_id="set", evaluator_scores={f"check {text}": 1.0}
        )
    )
    header, *rows = [
        line for line in output.getvalue().splitlines() if line.startswith(("┃", "│"))
    ]
    assert f"check {text}" in header
    assert (f"│  {text} " in rows[0]) == success


def test_output_to_a_file_does_not_use_the_legacy_windows_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("rich.console.detect_legacy_windows", lambda: True)
    monkeypatch.setattr("sys.stdout", io.StringIO())
    assert not ConsoleProgressReporter().console.legacy_windows
