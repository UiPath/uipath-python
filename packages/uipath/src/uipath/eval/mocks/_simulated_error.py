"""Simulation failures that the eval author can act on."""

from uipath.runtime.errors import UiPathBaseRuntimeError, UiPathErrorCategory

from ._mocker import UiPathMockResponseGenerationError

SIMULATED_ERROR = "SIMULATED_ERROR"


class UiPathSimulationUserError(
    UiPathBaseRuntimeError, UiPathMockResponseGenerationError
):
    """A simulation that failed on its configuration, such as a rule that did not match."""

    def __init__(self, code: str, title: str, message: str) -> None:
        """Build the error from the simulator's code and message."""
        super().__init__(
            code=code,
            title=title,
            detail=message,
            category=UiPathErrorCategory.USER,
            include_traceback=False,
        )


class UiPathSimulatedToolError(UiPathSimulationUserError):
    """A tool failure that the eval author configured, with their message."""

    def __init__(self, tool_name: str, message: str) -> None:
        """Build the error from the tool's name and the rule's message."""
        super().__init__(
            SIMULATED_ERROR, f"Simulated error from '{tool_name}'", message
        )
