"""What an evaluator scores: one execution, and the tool calls in it."""

from collections.abc import Mapping
from typing import Annotated, Any, Protocol, Self, runtime_checkable

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    PrivateAttr,
    model_validator,
)

from .renamed_fields import warn_renamed_field, with_new_names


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

    @model_validator(mode="before")
    @classmethod
    def _accept_renamed_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        return with_new_names(data, stacklevel=3)

    def model_copy(
        self, *, update: Mapping[str, Any] | None = None, deep: bool = False
    ) -> Self:
        """Copy the execution. ``update`` also takes the deprecated field names."""
        if update:
            update = with_new_names(update, stacklevel=2)
        return super().model_copy(update=update, deep=deep)

    @property
    def agent_output(self) -> dict[str, Any] | str:
        """Deprecated name of ``workload_output``."""
        warn_renamed_field("agent_output", stacklevel=2)
        return self.workload_output

    @agent_output.setter
    def agent_output(self, value: dict[str, Any] | str) -> None:
        warn_renamed_field("agent_output", stacklevel=4)
        self.workload_output = value

    @property
    def agent_trace(self) -> list[Any]:
        """Deprecated name of ``workload_trace``."""
        warn_renamed_field("agent_trace", stacklevel=2)
        return self.workload_trace

    @agent_trace.setter
    def agent_trace(self, value: list[Any]) -> None:
        warn_renamed_field("agent_trace", stacklevel=4)
        self.workload_trace = value


class ToolCall(BaseModel):
    """Represents a tool call with its arguments.

    `id` is the stable identifier from the tool's resource definition (e.g. a
    UUID from `bindings.json`). When the expected criterion and the call both
    have an `id`, scorers match by `id` only, so a rename of `name` does not
    break eval sets. When the call has no `id`, they match by `name`. When the
    criterion has no `id`, its `name` is matched with the `id` or the `name` of
    the call.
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
