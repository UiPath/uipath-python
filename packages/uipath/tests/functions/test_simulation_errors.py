"""A simulation error raised inside a coded function keeps its own title and code."""

from pathlib import Path

import pytest

from uipath.eval.mocks._simulated_error import UiPathSimulatedToolError
from uipath.functions.runtime import UiPathFunctionsRuntime
from uipath.runtime.events import UiPathRuntimeStateEvent, UiPathRuntimeStatePhase

SOURCE = """
from uipath.eval.mocks._simulated_error import UiPathSimulatedToolError


def main(input: dict) -> dict:
    raise UiPathSimulatedToolError("lookup", "The order service is down")
"""


@pytest.fixture
def runtime(tmp_path: Path) -> UiPathFunctionsRuntime:
    script = tmp_path / "main.py"
    script.write_text(SOURCE)
    return UiPathFunctionsRuntime(str(script), "main", "main")


def _assert_names_the_tool(error: UiPathSimulatedToolError) -> None:
    assert error.error_info.title == "Simulated error from 'lookup'"
    assert error.error_info.code.endswith("SIMULATED_ERROR")


async def test_execute_keeps_the_simulation_error(
    runtime: UiPathFunctionsRuntime,
) -> None:
    with pytest.raises(UiPathSimulatedToolError) as raised:
        await runtime.execute({})

    _assert_names_the_tool(raised.value)


async def test_stream_reports_a_fault_and_keeps_the_simulation_error(
    runtime: UiPathFunctionsRuntime,
) -> None:
    phases = []
    with pytest.raises(UiPathSimulatedToolError) as raised:
        async for event in runtime.stream({}):
            assert isinstance(event, UiPathRuntimeStateEvent)
            phases.append(event.phase)

    _assert_names_the_tool(raised.value)
    assert phases == [UiPathRuntimeStatePhase.STARTED, UiPathRuntimeStatePhase.FAULTED]
