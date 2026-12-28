"""Keeps the pre-2.12 ``agent_execution`` keyword working until uipath 3.0."""

import functools
import inspect
import warnings
from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar, cast

P = ParamSpec("P")
R = TypeVar("R")

_OLD_NAME = "agent_execution"
_NEW_NAME = "workload_execution"


def with_new_keyword(
    func: Callable[..., Any], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Rename ``agent_execution`` in kwargs, unless func still names it that way."""
    if _OLD_NAME not in kwargs or _NEW_NAME in kwargs:
        return kwargs
    if _OLD_NAME in inspect.signature(func).parameters:
        return kwargs
    warnings.warn(
        f"{_OLD_NAME}= is deprecated and will be removed in uipath 3.0; "
        f"use {_NEW_NAME}= instead.",
        DeprecationWarning,
        stacklevel=3,
    )
    return {_NEW_NAME if k == _OLD_NAME else k: v for k, v in kwargs.items()}


def accepts_old_keyword(func: Callable[P, R]) -> Callable[P, R]:
    """Let callers of a method, async or not, still pass ``agent_execution=``."""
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
