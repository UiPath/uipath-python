"""Mocking interface."""

from contextvars import ContextVar
from typing import Any, Callable

from ._cache_manager import CacheManager
from ._mocker import Mocker, UiPathNoMockFoundError
from ._types import (
    LLMMockingStrategy,
    MockingContext,
    MockitoMockingStrategy,
)

# Context variables for evaluation items and mockers
mocking_context: ContextVar[MockingContext | None] = ContextVar(
    "mocking_context", default=None
)

mocker_context: ContextVar[Mocker | None] = ContextVar("mocker", default=None)

# Cache manager for LLM and input mocker responses
cache_manager_context: ContextVar[CacheManager | None] = ContextVar(
    "cache_manager", default=None
)


def _normalize_tool_name(name: str) -> str:
    """Normalize tool name by replacing underscores with spaces.

    Tool names may use spaces in configuration but underscores in execution.
    """
    return name.replace("_", " ")


def is_tool_simulated(tool_name: str) -> bool:
    """Check if a tool will be simulated based on the current mocking strategy context.

    Args:
        tool_name: The name of the tool to check.

    Returns:
        True if we're in an mocking strategy context and the tool is configured
        to be simulated, False otherwise.
    """
    ctx = mocking_context.get()
    if ctx is None:
        return False

    normalized_tool_name = _normalize_tool_name(tool_name)

    if ctx.components:
        return any(
            _normalize_tool_name(c.component_id) == normalized_tool_name
            and not c.child_simulations
            for c in ctx.components
        )

    strategy = ctx.strategy
    if strategy is None:
        return False

    if isinstance(strategy, LLMMockingStrategy):
        return normalized_tool_name in [
            _normalize_tool_name(t.name) for t in strategy.tools_to_simulate
        ]
    elif isinstance(strategy, MockitoMockingStrategy):
        return any(
            _normalize_tool_name(b.function) == normalized_tool_name
            for b in strategy.behaviors
        )

    return False


def get_child_simulation(tool_name: str) -> dict[str, Any] | None:
    """Return the simulation config for the agent a tool calls.

    A tool that passes this on to the agent it starts declares it with
    ``@mockable(..., passes_child_simulations=True)``. Pass it as ``simulation`` to
    ``processes.invoke``, ``processes.invoke_async`` or ``InvokeProcess``.

    Args:
        tool_name: The name of the tool that calls the agent.

    Returns:
        A config in the simulation.json format, or None when no tool of the
        called agent is to be simulated.
    """
    ctx = mocking_context.get()
    if ctx is None:
        return None

    normalized_tool_name = _normalize_tool_name(tool_name)
    # Exact name first, as the mocker does.
    for component in sorted(
        ctx.components or [], key=lambda c: c.component_id != tool_name
    ):
        if (
            _normalize_tool_name(component.component_id) == normalized_tool_name
            and component.child_simulations
        ):
            return {
                "enabled": True,
                "components": [
                    child.model_dump(mode="json", by_alias=True, exclude_unset=True)
                    for child in component.child_simulations
                ],
            }
    return None


async def get_mocked_response(
    func: Callable[[Any], Any],
    params: dict[str, Any],
    invocation: tuple[tuple[Any, ...], dict[str, Any]],
) -> Any:
    """Get a mocked response."""
    mocker = mocker_context.get()
    if mocker is None:
        raise UiPathNoMockFoundError()
    else:
        return await mocker.response(func, params, invocation)
