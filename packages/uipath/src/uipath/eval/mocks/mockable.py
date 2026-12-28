"""Mockable interface."""

import asyncio
import functools
import inspect
import logging
import threading
from typing import Any

from opentelemetry import trace
from pydantic import TypeAdapter
from pydantic_function_models import (  # type: ignore[import-untyped]
    ValidatedFunction,
)

from uipath.core.tracing import UiPathSpanUtils

from ._mock_context import get_mocked_response
from ._mocker import UiPathNoMockFoundError
from ._result_validation import validate_result
from ._types import ExampleCall

_event_loop = None
logger = logging.getLogger(__name__)

MOCKED_ANNOTATION_KEY = "__uipath_response_mocked"


def run_coroutine(coro):
    """Run a coroutine synchronously."""
    global _event_loop
    if not _event_loop or not _event_loop.is_running():
        _event_loop = asyncio.new_event_loop()
        threading.Thread(target=_event_loop.run_forever, daemon=True).start()
    future = asyncio.run_coroutine_threadsafe(coro, _event_loop)
    return future.result()


def mocked_response_decorator(func, params: dict[str, Any]):
    """Mocked response decorator."""

    async def mock_response_generator(*args, **kwargs):
        mocked_response = await get_mocked_response(func, params, (args, kwargs))

        # Mocking successful.
        context = UiPathSpanUtils.get_parent_context()
        span = trace.get_current_span(context=context)
        span.set_attribute(MOCKED_ANNOTATION_KEY, True)

        return_type: Any = func.__annotations__.get("return", None)

        if return_type is not None:
            mocked_response = validate_result(
                params["name"], return_type, mocked_response
            )
        return mocked_response

    is_async = inspect.iscoroutinefunction(func)
    if is_async:

        @functools.wraps(func)
        async def decorated_func(*args, **kwargs):
            try:
                return await mock_response_generator(*args, **kwargs)
            except UiPathNoMockFoundError:
                return await func(*args, **kwargs)
    else:

        @functools.wraps(func)
        def decorated_func(*args, **kwargs):
            try:
                return run_coroutine(mock_response_generator(*args, **kwargs))
            except UiPathNoMockFoundError:
                return func(*args, **kwargs)

    return decorated_func


def get_output_schema(func):
    """Retrieves the JSON schema for a function's return type hint."""
    try:
        adapter = TypeAdapter(inspect.signature(func).return_annotation)
        return adapter.json_schema()
    except Exception:
        logger.warning(f"Unable to extract output schema for function {func.__name__}")
        return {}


def get_input_schema(func):
    """Retrieves the JSON schema for a function's input type."""
    try:
        return ValidatedFunction(func).model.model_json_schema()
    except Exception:
        logger.warning(f"Unable to extract input schema for function {func.__name__}")
        return {}


def mockable(
    name: str | None = None,
    description: str | None = None,
    input_schema: dict[str, Any] | None = None,
    output_schema: dict[str, Any] | None = None,
    example_calls: list[ExampleCall] | None = None,
    passes_child_simulations: bool = False,
    **kwargs,
):
    """Decorate a function to be a mockable.

    Args:
        name: The name that simulations match on. Defaults to the function's name.
        description: What the function does. Defaults to its docstring.
        input_schema: The JSON schema of the input. Defaults to the signature's.
        output_schema: The JSON schema of the output. Defaults to the return type's.
        example_calls: Example calls that a simulated answer can follow.
        passes_child_simulations: Whether the function starts the agent it calls
            with the config from ``get_child_simulation``. When only the tools of
            that agent are simulated, the function then runs. Otherwise it fails,
            so that those tools never run for real.
        **kwargs: Further parameters for the mocker.
    """

    def decorator(func):
        params = {
            "name": name or func.__name__,
            "description": description or func.__doc__,
            "input_schema": input_schema or get_input_schema(func),
            "output_schema": output_schema or get_output_schema(func),
            "example_calls": example_calls,
            "passes_child_simulations": passes_child_simulations,
            **kwargs,
        }
        return mocked_response_decorator(func, params)

    return decorator
