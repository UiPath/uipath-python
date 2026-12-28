"""Keeps the pre-2.12 ``agent_execution`` and ``agent_trace`` keywords working until uipath 3.0."""

import functools
import inspect
import warnings
from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar, cast

P = ParamSpec("P")
R = TypeVar("R")

_NEW_NAMES = {
    "agent_execution": "workload_execution",
    "agent_trace": "workload_trace",
}


def with_new_keyword(
    func: Callable[..., Any], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Rename the old keywords in kwargs, unless func still names them that way."""
    old_names = [k for k in kwargs if k in _NEW_NAMES and _NEW_NAMES[k] not in kwargs]
    if not old_names:
        return kwargs
    parameters = inspect.signature(func).parameters
    renamed = dict(kwargs)
    for old_name in old_names:
        if old_name in parameters:
            continue
        new_name = _NEW_NAMES[old_name]
        # FutureWarning, because Python hides a DeprecationWarning raised in an imported evaluator.
        warnings.warn(
            f"{old_name}= is deprecated and will be removed in uipath 3.0; "
            f"use {new_name}= instead.",
            FutureWarning,
            stacklevel=3,
        )
        renamed[new_name] = renamed.pop(old_name)
    return renamed


def execution_keyword(func: Callable[..., Any]) -> str:
    """The name an overridden method gives the execution."""
    old_name = "agent_execution"
    return (
        old_name
        if old_name in inspect.signature(func).parameters
        else _NEW_NAMES[old_name]
    )


def accepts_old_keyword(func: Callable[P, R]) -> Callable[P, R]:
    """Let callers of a function, async or not, still pass the old keyword."""
    if inspect.iscoroutinefunction(func):
        # Stays a coroutine function, so patch() still replaces it with an AsyncMock.
        @functools.wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            return await func(*args, **with_new_keyword(func, kwargs))

        return cast(Callable[P, R], async_wrapper)

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        renamed: Any = with_new_keyword(func, kwargs)
        return func(*args, **renamed)

    return wrapper
