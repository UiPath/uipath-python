"""What an evaluator scores: one execution, and the tool calls in it."""

from collections.abc import Mapping
from typing import Annotated, Any, Protocol, runtime_checkable

from pydantic import BaseModel, BeforeValidator, ConfigDict, PrivateAttr


@runtime_checkable
class Span(Protocol):
    """A span of the trace. The OpenTelemetry spans have this shape."""

    @property
    def name(self) -> str:
        """The name of the span."""

    @property
    def attributes(self) -> Mapping[str, Any] | None:
        """The attributes of the span."""

    @property
    def context(self) -> Any:
        """The ids of the span and of its trace."""

    @property
    def kind(self) -> Any:
        """The kind of the span."""

    @property
    def start_time(self) -> int | None:
        """The start, in nanoseconds."""

    @property
    def end_time(self) -> int | None:
        """The end, in nanoseconds."""


def _require_span(value: Any) -> Any:
    if not isinstance(value, Span):
        raise ValueError("Input should be an instance of Span")
    return value


class WorkloadExecution(BaseModel):
    """Represents the execution data of a workload for evaluation purposes."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    agent_input: dict[str, Any] | None
    workload_output: dict[str, Any] | str
    # Typed Any, so that evaluators can read more of their spans than Span has.
    workload_trace: list[Annotated[Any, BeforeValidator(_require_span)]]
    expected_agent_behavior: str | None = None
    simulation_instructions: str = ""


class ToolCall(BaseModel):
    """Represents a tool call with its arguments.

    `id` is the stable identifier from the tool's resource definition (e.g. a
    UUID from `bindings.json`). When the expected criterion has an `id`,
    scorers match by `id` only, so a rename of `name` does not break eval sets
    and a call without an `id` does not match. When the criterion has no `id`,
    its `name` is matched with the `id` or the `name` of the call.
    """

    name: str
    args: dict[str, Any]
    id: str | None = None
    # Set on an actual call that criteria can name by its id or by its name.
    _id_or_name: bool = PrivateAttr(default=False)

    @property
    def id_or_name(self) -> bool:
        """Whether criteria can name this call by its id or by its name."""
        return self._id_or_name


class ToolOutput(BaseModel):
    """Represents a tool output with its output.

    See `ToolCall.id` for the id semantics.
    """

    name: str
    output: str
    id: str | None = None
    # See `ToolCall._id_or_name`.
    _id_or_name: bool = PrivateAttr(default=False)

    @property
    def id_or_name(self) -> bool:
        """Whether criteria can name this call by its id or by its name."""
        return self._id_or_name
