"""Mocker that routes tool calls through the simulate-component API."""

from __future__ import annotations

import inspect
import logging
import uuid
from typing import Any, Callable, cast

from pydantic import TypeAdapter

from uipath.platform.chat._llm_gateway_service import _cleanup_schema
from uipath.platform.common import UiPathConfig
from uipath.platform.errors import EnrichedException

from .._execution_context import execution_id_context, span_collector_context
from ._llm_mocker import LLMMocker
from ._mocker import (
    Mocker,
    R,
    T,
    UiPathMockResponseGenerationError,
    UiPathNoMockFoundError,
    format_exception_message,
)
from ._simulate_component_service import _create_simulate_component_service
from ._simulated_error import (
    SIMULATED_ERROR,
    UiPathSimulatedToolError,
    UiPathSimulationUserError,
)
from ._types import ComponentSimulationConfig, MockingContext

logger = logging.getLogger(__name__)

# SimulationErrorType.User on the wire.
_USER_ERROR = 0


def _describes_output(schema: dict[str, Any] | None) -> bool:
    """Return whether a schema says anything about the output.

    A tool without a configured output is saved with an empty object schema.
    """
    if not schema:
        return False
    if schema.get("type", "object") != "object":
        return True
    labels = {"type", "title", "$schema"}
    return any(value for key, value in schema.items() if key not in labels)


def _output_schema(
    saved: dict[str, Any] | None, declared: dict[str, Any]
) -> dict[str, Any]:
    """Return the saved schema, or the tool's own when the saved one can't be right.

    An MCP tool is saved with its server's object schema, but a call returns a list
    of content blocks. The simulator rejects a list for an object schema.
    """
    if not saved or not _describes_output(saved):
        return _cleanup_schema(declared)
    if declared.get("type") == "array" and saved.get("type", "object") == "object":
        return _cleanup_schema(declared)
    return saved


def _named_arguments(
    func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Return a call's arguments by parameter name, which simulation rules match on.

    Parameters left on their default are included, so a rule can match them too.

    Falls back to the raw args and kwargs when the call does not fit the signature.
    """
    try:
        signature = inspect.signature(func)
        bound = signature.bind(*args, **kwargs)
    except (TypeError, ValueError):
        return {"args": list(args), "kwargs": kwargs}
    bound.apply_defaults()
    named = dict(bound.arguments)
    for name, parameter in signature.parameters.items():
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            named.update(named.pop(name))
        elif parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            if extra := named.pop(name):
                named[name] = list(extra)
    return named


def _failure_reason(error: Exception) -> str:
    """Return why the API call failed, on one line and without the response body."""
    if isinstance(error, EnrichedException):
        return f"HTTP {error.status_code}"
    return format_exception_message(error)


def _current_run_id() -> str | None:
    """Return the execution id when it is a UUID, the only form the API accepts."""
    execution_id = execution_id_context.get()
    try:
        return str(uuid.UUID(execution_id)) if execution_id else None
    except ValueError:
        return None


class SimulateComponentMocker(Mocker):
    """Routes each tool call to the simulate-component API based on per-component config."""

    def __init__(self, context: MockingContext) -> None:
        self._context = context
        self._components: dict[str, ComponentSimulationConfig] = {
            c.component_id: c for c in (context.components or [])
        }
        self._normalized: dict[str, ComponentSimulationConfig] = {
            c.component_id.replace("_", " "): c for c in (context.components or [])
        }
        self._workload_id = context.workload_id or ""

    def _find_component(self, tool_name: str) -> ComponentSimulationConfig | None:
        return self._components.get(tool_name) or self._normalized.get(
            tool_name.replace("_", " ")
        )

    async def response(
        self,
        func: Callable[[T], R],
        params: dict[str, Any],
        invocation: tuple[tuple[Any, ...], dict[str, Any]],
    ) -> R:
        tool_name = params.get("name") or func.__name__
        component = self._find_component(tool_name)

        if component is None:
            raise UiPathNoMockFoundError(f"No simulation config for '{tool_name}'.")

        if component.child_simulations:
            if params.get("passes_child_simulations"):
                raise UiPathNoMockFoundError(
                    f"'{tool_name}' runs for real and simulates its own tools."
                )
            # Running it for real would also run the tools meant to be simulated.
            raise UiPathMockResponseGenerationError(
                f"'{tool_name}' was not run: it doesn't pass the simulations of the "
                "called agent's tools on to that agent. Simulate the whole agent, or "
                "remove the simulations of its tools. In a coded tool, start the agent "
                "with get_child_simulation() and declare "
                "@mockable(passes_child_simulations=True)."
            )

        args, kwargs = invocation

        return_type: Any = func.__annotations__.get("return", None) or Any
        raw_output_schema = (
            params.get("output_schema") or TypeAdapter(return_type).json_schema()
        )
        output_schema = _output_schema(component.output_schema, raw_output_schema)
        input_payload = _named_arguments(func, args, kwargs)
        input_schema = component.input_schema or params.get("input_schema")

        execution_history = self._build_execution_history()
        trace_id, parent_span_id = self._get_span_context()
        workload_info = {
            "name": self._context.name,
            "userInput": self._context.inputs,
        }

        example_calls = [
            {"id": ex.id, "input": ex.input, "output": ex.output}
            for ex in (params.get("example_calls") or [])
        ]

        payload: dict[str, Any] = {
            "workloadId": self._workload_id,
            "runId": _current_run_id(),
            "componentId": component.component_id,
            "componentType": component.component_type or "tool",
            "componentDescription": component.component_description
            or params.get("description"),
            "input": input_payload,
            "inputSchema": input_schema,
            "outputSchema": output_schema,
            "simulationInstruction": component.simulation_instruction,
            "simulationStrategy": int(component.simulation_strategy),
            "mockValue": component.mock_value,
            "behaviors": (
                [b.model_dump() for b in component.behaviors]
                if component.behaviors
                else None
            ),
            "exampleCalls": example_calls or None,
            "executionHistory": execution_history or None,
            "workloadInfo": workload_info,
            "traceId": trace_id,
            "parentSpanId": parent_span_id,
            "folderKey": UiPathConfig.folder_key,
        }

        logger.info(
            "simulate-component: calling API for '%s' "
            "(traceId=%s, parentSpanId=%s, folderKey=%s)",
            tool_name,
            trace_id,
            parent_span_id,
            UiPathConfig.folder_key,
        )
        try:
            service = _create_simulate_component_service()
            result = await service.simulate(payload)
        except Exception as e:
            logger.error(
                "simulate-component: API call failed for '%s': %s", tool_name, e
            )
            raise UiPathMockResponseGenerationError(
                f"simulate-component API call failed for '{tool_name}': "
                f"{_failure_reason(e)}"
            ) from e

        status = result.get("status")
        if status == 1:  # Completed
            logger.info("simulate-component: '%s' simulated successfully", tool_name)
            return cast(R, result.get("simulatedOutput"))

        error = result.get("error") or {}
        error_message = error.get("message") or "The simulator gave no reason."
        logger.error("simulate-component: '%s' failed — %s", tool_name, error_message)
        code = error.get("title") or "SIMULATION_FAILED"
        if code == SIMULATED_ERROR:
            raise UiPathSimulatedToolError(tool_name, error_message)
        if error.get("errorType") == _USER_ERROR:
            raise UiPathSimulationUserError(
                code, f"Could not simulate '{tool_name}'", error_message
            )
        raise UiPathMockResponseGenerationError(
            f"Simulation of '{tool_name}' failed: {error_message}"
        )

    def _build_execution_history(self) -> str | None:
        span_collector = span_collector_context.get()
        execution_id = execution_id_context.get()
        if span_collector and execution_id:
            spans = span_collector.get_spans(execution_id)
            return LLMMocker.spans_to_llm_context(spans) if spans else None
        return None

    @staticmethod
    def _get_span_context() -> tuple[str | None, str | None]:
        """Return (traceId, parentSpanId) from the current OTel span, or (None, None)."""
        from opentelemetry import trace

        span_ctx = trace.get_current_span().get_span_context()
        if not span_ctx.is_valid:
            return None, None
        trace_id = f"{span_ctx.trace_id:032x}"
        span_id = f"{span_ctx.span_id:016x}"
        return trace_id, span_id
