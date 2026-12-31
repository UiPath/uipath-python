"""The import paths from before the code moved to uipath-evals."""

import importlib
import logging

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval._helpers.helpers import track_evaluation_metrics
from uipath.eval.models import ErrorEvaluationResult, WorkloadExecution

MOVED = {
    "uipath.eval._helpers.evaluators_helpers": [
        "uipath_evals.scoring.tool_match",
        "uipath_evals.scoring.tool_order",
        "uipath_evals.scoring.tool_scores",
        "uipath_evals.tool_calls",
        "uipath_evals.trace_text",
    ],
    "uipath.eval.models.models": [
        "uipath_evals.errors",
        "uipath_evals.evaluators.types",
        "uipath_evals.execution",
        "uipath_evals.results",
    ],
    "uipath.eval.evaluators._aggregator_specs": ["uipath_evals.aggregators"],
    "uipath.eval.evaluators.base_evaluator": [
        "uipath_evals.errors",
        "uipath_evals.evaluators.base",
        "uipath_evals.evaluators.models",
        "uipath_evals.execution",
        "uipath_evals.results",
    ],
    "uipath.eval._helpers.helpers": [
        "uipath_evals.evaluators.tracking",
        "uipath_evals.evaluators.values",
        "uipath_evals.scoring.json_equal",
    ],
    "uipath.eval.evaluators.tool_call_args_evaluator": [
        "uipath_evals.evaluators.tool_call_args"
    ],
    "uipath.eval.evaluators.tool_call_count_evaluator": [
        "uipath_evals.evaluators.tool_call_count"
    ],
    "uipath.eval.evaluators.tool_call_order_evaluator": [
        "uipath_evals.evaluators.tool_call_order"
    ],
    "uipath.eval.evaluators.tool_call_output_evaluator": [
        "uipath_evals.evaluators.tool_call_output"
    ],
    "uipath.eval._helpers.renamed_keyword": [
        "uipath_evals.renamed_keyword",
    ],
}


@pytest.mark.parametrize("old", MOVED)
def test_an_old_path_gives_the_moved_object(old: str) -> None:
    module = importlib.import_module(old)
    for new in map(importlib.import_module, MOVED[old]):
        names = [n for n in module.__all__ if hasattr(new, n)]
        assert names
        assert all(getattr(module, n) is getattr(new, n) for n in names)


def test_an_execution_keeps_the_opentelemetry_spans() -> None:
    trace = [ReadableSpan(name="tool")]
    execution = WorkloadExecution(
        agent_input={}, workload_output="", workload_trace=trace
    )
    assert execution.workload_trace[0] is trace[0]


def test_the_deprecated_name_warns_and_is_the_same_class() -> None:
    with pytest.warns(FutureWarning, match="WorkloadExecution"):
        from uipath.eval.models.models import AgentExecution
    assert AgentExecution is WorkloadExecution


@pytest.mark.parametrize("level,shown", [(logging.WARNING, 1), (logging.ERROR, 0)])
async def test_the_level_of_the_old_logger_still_applies(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    level: int,
    shown: int,
) -> None:
    @track_evaluation_metrics
    async def evaluate() -> None:
        raise ValueError("the text of a file")

    logger = logging.getLogger("uipath.eval._helpers.helpers")
    # The CLI stops "uipath" from propagating, and other tests run the CLI.
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    caplog.set_level(level, logger=logger.name)
    result = await evaluate()

    assert isinstance(result, ErrorEvaluationResult)
    assert caplog.text.count("ValueError: the text of a file") == shown
