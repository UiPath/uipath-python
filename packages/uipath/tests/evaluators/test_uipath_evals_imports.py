"""The import paths from before the code moved to uipath-evals."""

import importlib

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval.models import WorkloadExecution

MOVED = {
    "uipath.eval._helpers.evaluators_helpers": [
        "uipath_evals.scoring.tool_match",
        "uipath_evals.scoring.tool_order",
        "uipath_evals.scoring.tool_scores",
    ],
    "uipath.eval.models.models": [
        "uipath_evals.errors",
        "uipath_evals.execution",
        "uipath_evals.results",
    ],
    "uipath.eval.evaluators._aggregator_specs": ["uipath_evals.aggregators"],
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
