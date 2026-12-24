"""The error a simulation rule asks a tool to raise."""

from uipath.runtime.errors import UiPathBaseRuntimeError, UiPathErrorCategory

from ._mocker import UiPathMockResponseGenerationError

SIMULATED_ERROR = "SIMULATED_ERROR"


class UiPathSimulatedToolError(
    UiPathBaseRuntimeError, UiPathMockResponseGenerationError
):
    """A tool failure that the eval author configured, with their message."""

    def __init__(self, tool_name: str, message: str) -> None:
        """Build the error from the tool's name and the rule's message."""
        super().__init__(
            code=SIMULATED_ERROR,
            title=f"Simulated error from '{tool_name}'",
            detail=message,
            category=UiPathErrorCategory.USER,
            include_traceback=False,
        )
