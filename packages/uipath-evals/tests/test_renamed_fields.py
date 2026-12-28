from types import SimpleNamespace
from typing import Any

import pytest

from uipath_evals.execution import WorkloadExecution


def _span(name: str) -> Any:
    return SimpleNamespace(
        name=name, attributes={}, context=None, kind=None, start_time=0, end_time=1
    )


def test_the_old_field_names_still_work() -> None:
    old: dict[str, Any] = {"agent_output": "a", "agent_trace": [_span("x")]}
    with pytest.warns(FutureWarning, match="workload_output"):
        execution = WorkloadExecution(agent_input={}, **old)
    with pytest.warns(FutureWarning):
        assert execution.agent_output == execution.workload_output == "a"
    with pytest.warns(FutureWarning):
        assert execution.agent_trace == execution.workload_trace
    with pytest.warns(FutureWarning):
        execution.agent_output = "b"
    with pytest.warns(FutureWarning):
        execution.agent_trace = []
    with pytest.warns(FutureWarning):
        copy = execution.model_copy(update={"agent_output": "c"})
    assert (execution.workload_output, execution.workload_trace) == ("b", [])
    assert copy.workload_output == "c"


def test_the_new_name_wins_when_both_are_set() -> None:
    both: dict[str, Any] = {"workload_output": "new", "agent_output": "old"}
    with pytest.warns(FutureWarning):
        execution = WorkloadExecution(agent_input={}, workload_trace=[], **both)
    assert execution.workload_output == "new"
