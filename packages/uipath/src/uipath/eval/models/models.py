"""Models for evaluation framework including execution data and evaluation results."""

import warnings
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Annotated, Any, Literal, Self, Union

from opentelemetry.sdk.trace import ReadableSpan
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    model_serializer,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic_core import core_schema

# Field names before uipath 2.12, kept for existing custom evaluators until 3.0.
_RENAMED_EXECUTION_FIELDS = {
    "agent_output": "workload_output",
    "agent_trace": "workload_trace",
}


def _warn_renamed_field(old_name: str, stacklevel: int) -> None:
    warnings.warn(
        f"{old_name} is deprecated and will be removed in uipath 3.0; "
        f"use {_RENAMED_EXECUTION_FIELDS[old_name]} instead.",
        FutureWarning,
        stacklevel=stacklevel + 1,
    )


def _with_new_names(values: Mapping[str, Any], stacklevel: int) -> dict[str, Any]:
    renamed = dict(values)
    for old_name, new_name in _RENAMED_EXECUTION_FIELDS.items():
        if old_name not in renamed:
            continue
        _warn_renamed_field(old_name, stacklevel=stacklevel + 1)
        # When code that supports both versions sets both, the new name wins.
        renamed.setdefault(new_name, renamed.pop(old_name))
    return renamed


class WorkloadExecution(BaseModel):
    """Represents the execution data of a workload for evaluation purposes."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    agent_input: dict[str, Any] | None
    workload_output: dict[str, Any] | str
    workload_trace: list[ReadableSpan]
    expected_agent_behavior: str | None = None
    simulation_instructions: str = ""

    @model_validator(mode="before")
    @classmethod
    def _accept_renamed_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        return _with_new_names(data, stacklevel=3)

    def model_copy(
        self, *, update: Mapping[str, Any] | None = None, deep: bool = False
    ) -> Self:
        """Copy the execution. ``update`` also takes the deprecated field names."""
        if update:
            update = _with_new_names(update, stacklevel=2)
        return super().model_copy(update=update, deep=deep)

    @property
    def agent_output(self) -> dict[str, Any] | str:
        """Deprecated name of ``workload_output``."""
        _warn_renamed_field("agent_output", stacklevel=2)
        return self.workload_output

    @agent_output.setter
    def agent_output(self, value: dict[str, Any] | str) -> None:
        _warn_renamed_field("agent_output", stacklevel=4)
        self.workload_output = value

    @property
    def agent_trace(self) -> list[ReadableSpan]:
        """Deprecated name of ``workload_trace``."""
        _warn_renamed_field("agent_trace", stacklevel=2)
        return self.workload_trace

    @agent_trace.setter
    def agent_trace(self, value: list[ReadableSpan]) -> None:
        _warn_renamed_field("agent_trace", stacklevel=4)
        self.workload_trace = value


class LLMResponse(BaseModel):
    """Response from an LLM evaluator."""

    score: float
    justification: str


class ScoreType(IntEnum):
    """Types of evaluation scores."""

    BOOLEAN = 0
    NUMERICAL = 1
    ERROR = 2


class UiPathEvaluationErrorCategory(str, Enum):
    """Categories of evaluation errors."""

    SYSTEM = "System"
    USER = "User"
    UNKNOWN = "Unknown"


class UiPathEvaluationErrorContract(BaseModel):
    """Standard error contract used across the runtime."""

    code: str  # Human-readable code uniquely identifying this error type across the platform.
    # Format: <Component>.<PascalCaseErrorCode> (e.g. LangGraph.InvaliGraphReference)
    # Only use alphanumeric characters [A-Za-z0-9] and periods. No whitespace allowed.

    title: str  # Short, human-readable summary of the problem that should remain consistent
    # across occurrences.

    detail: (
        str  # Human-readable explanation specific to this occurrence of the problem.
    )
    # May include context, recommended actions, or technical details like call stacks
    # for technical users.

    category: UiPathEvaluationErrorCategory = UiPathEvaluationErrorCategory.UNKNOWN


EVALUATOR_FAILED_CODE = "Python.EVALUATOR_FAILED"


class BaseEvaluationResult(BaseModel):
    """Base class for evaluation results."""

    details: str | BaseModel | None = None
    # this is marked as optional, as it is populated inside the 'measure_execution_time' decorator
    evaluation_time: float | None = None


class BooleanEvaluationResult(BaseEvaluationResult):
    """Result of a boolean evaluation."""

    score: bool
    score_type: Literal[ScoreType.BOOLEAN] = ScoreType.BOOLEAN


class NumericEvaluationResult(BaseEvaluationResult):
    """Result of a numerical evaluation."""

    score: float
    score_type: Literal[ScoreType.NUMERICAL] = ScoreType.NUMERICAL


class ErrorEvaluationResult(BaseEvaluationResult):
    """Result of an evaluator that raised instead of returning a score.

    ``details`` keeps the legacy "Exception thrown by evaluator: ..." text;
    ``error_info`` carries the structured code, title and message.
    """

    score: float = 0.0
    score_type: Literal[ScoreType.ERROR] = ScoreType.ERROR
    error_info: UiPathEvaluationErrorContract | None = None

    @classmethod
    def from_exception(
        cls, exception: Exception, evaluation_time: float | None = None
    ) -> "ErrorEvaluationResult":
        """Build an error result that keeps the exception's error code."""
        if isinstance(exception, UiPathEvaluationError):
            error_info = exception.error_info.model_copy()
        else:
            error_info = UiPathEvaluationErrorContract(
                code=EVALUATOR_FAILED_CODE,
                title="The evaluator failed",
                detail=f"{type(exception).__name__}: {exception}",
                category=UiPathEvaluationErrorCategory.UNKNOWN,
            )
        return cls(
            details=f"Exception thrown by evaluator: {exception}",
            evaluation_time=evaluation_time,
            error_info=error_info,
        )


EvaluationResult = Annotated[
    Union[BooleanEvaluationResult, NumericEvaluationResult, ErrorEvaluationResult],
    Field(discriminator="score_type"),
]


class EvaluationResultDto(BaseModel):
    """Serializable evaluation result used for aggregation and transport."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    score: float
    details: str | dict[str, Any] | None = None
    evaluation_time: float | None = None

    @model_serializer(mode="wrap")
    def serialize_model(
        self,
        serializer: core_schema.SerializerFunctionWrapHandler,
        info: core_schema.SerializationInfo,
    ) -> Any:
        """Omit 'details' key from serialized output when it is None."""
        data = serializer(self)
        if self.details is None and isinstance(data, dict):
            data.pop("details", None)
        return data

    @classmethod
    def from_evaluation_result(
        cls, evaluation_result: EvaluationResult
    ) -> "EvaluationResultDto":
        """Convert an EvaluationResult to a serializable DTO."""
        score_type = evaluation_result.score_type
        score: float
        if score_type == ScoreType.BOOLEAN:
            score = 100 if evaluation_result.score else 0
        elif score_type == ScoreType.ERROR:
            score = 0
        else:
            score = evaluation_result.score

        # Convert BaseModel details to dict so Pydantic doesn't lose subclass fields
        if isinstance(evaluation_result.details, BaseModel):
            details: str | dict[str, Any] | None = (
                evaluation_result.details.model_dump()
            )
        else:
            details = evaluation_result.details

        return cls(
            score=score,
            details=details,
            evaluation_time=evaluation_result.evaluation_time,
        )


class EvalItemResult(BaseModel):
    """Result of a single evaluation item."""

    evaluator_id: str
    result: EvaluationResult


class LegacyEvaluatorCategory(IntEnum):
    """Types of evaluators."""

    Deterministic = 0
    LlmAsAJudge = 1
    AgentScorer = 2
    Trajectory = 3

    @classmethod
    def from_int(cls, value: int) -> "LegacyEvaluatorCategory":
        """Construct EvaluatorCategory from an int value."""
        if value in cls._value2member_map_:
            return cls(value)
        else:
            raise ValueError(f"{value} is not a valid EvaluatorCategory value")


class LegacyEvaluatorType(IntEnum):
    """Subtypes of evaluators."""

    Unknown = 0
    Equals = 1
    Contains = 2
    Regex = 3
    Factuality = 4
    Custom = 5
    JsonSimilarity = 6
    Trajectory = 7
    ContextPrecision = 8
    Faithfulness = 9
    CSVColumnExactMatch = 10

    @classmethod
    def from_int(cls, value: int) -> "LegacyEvaluatorType":
        """Construct EvaluatorCategory from an int value."""
        if value in cls._value2member_map_:
            return cls(value)
        else:
            raise ValueError(f"{value} is not a valid EvaluatorType value")


@dataclass
class TrajectoryEvaluationSpan:
    """Simplified span representation for trajectory evaluation.

    Contains span information needed for evaluating workload execution paths,
    excluding timestamps which are not useful for trajectory analysis.
    """

    name: str
    status: str
    attributes: dict[str, Any]
    parent_name: str | None = None
    events: list[dict[str, Any]] | None = None

    def __post_init__(self):
        """Initialize default values."""
        if self.events is None:
            self.events = []

    @classmethod
    def from_readable_span(
        cls, span: ReadableSpan, parent_spans: dict[int, str] | None = None
    ) -> "TrajectoryEvaluationSpan":
        """Convert a ReadableSpan to a TrajectoryEvaluationSpan.

        Args:
            span: The OpenTelemetry ReadableSpan to convert
            parent_spans: Optional mapping of span IDs to names for parent lookup

        Returns:
            TrajectoryEvaluationSpan with relevant data extracted
        """
        # Extract status
        status_map = {0: "unset", 1: "ok", 2: "error"}
        status = status_map.get(span.status.status_code.value, "unknown")

        # Extract attributes - keep all attributes for now
        attributes = {}
        if span.attributes:
            attributes = dict(span.attributes)

        # Get parent name if available
        parent_name = None
        if span.parent and parent_spans and span.parent.span_id in parent_spans:
            parent_name = parent_spans[span.parent.span_id]

        # Extract events (without timestamps)
        events = []
        if hasattr(span, "events") and span.events:
            for event in span.events:
                event_data = {
                    "name": event.name,
                    "attributes": dict(event.attributes) if event.attributes else {},
                }
                events.append(event_data)

        return cls(
            name=span.name,
            status=status,
            attributes=attributes,
            parent_name=parent_name,
            events=events,
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "name": self.name,
            "status": self.status,
            "parent_name": self.parent_name,
            "attributes": self.attributes,
            "events": self.events,
        }


class TrajectoryEvaluationTrace(BaseModel):
    """Container for a collection of trajectory evaluation spans."""

    spans: list[TrajectoryEvaluationSpan]

    @classmethod
    def from_readable_spans(
        cls, spans: list[ReadableSpan]
    ) -> "TrajectoryEvaluationTrace":
        """Convert a list of ReadableSpans to TrajectoryEvaluationTrace.

        Args:
            spans: List of OpenTelemetry ReadableSpans to convert

        Returns:
            TrajectoryEvaluationTrace with converted spans
        """
        # Create a mapping of span IDs to names for parent lookup
        span_id_to_name = {
            span_context.span_id: span.name
            for span in spans
            if (span_context := span.get_span_context()) is not None
        }

        evaluation_spans = [
            TrajectoryEvaluationSpan.from_readable_span(span, span_id_to_name)
            for span in spans
        ]

        return cls(spans=evaluation_spans)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class EvaluatorType(str, Enum):
    """Evaluator type."""

    CONTAINS = "uipath-contains"
    EXACT_MATCH = "uipath-exact-match"
    JSON_SIMILARITY = "uipath-json-similarity"
    LLM_JUDGE_OUTPUT_SEMANTIC_SIMILARITY = "uipath-llm-judge-output-semantic-similarity"
    LLM_JUDGE_OUTPUT_STRICT_JSON_SIMILARITY = (
        "uipath-llm-judge-output-strict-json-similarity"
    )
    LLM_JUDGE_TRAJECTORY_SIMILARITY = "uipath-llm-judge-trajectory-similarity"
    LLM_JUDGE_TRAJECTORY_SIMULATION = "uipath-llm-judge-trajectory-simulation"
    LLM_JUDGE_TRAJECTORY = "uipath-llm-judge-trajectory"
    LLM_JUDGE_OUTPUT = "uipath-llm-judge-output"
    TOOL_CALL_ARGS = "uipath-tool-call-args"
    TOOL_CALL_COUNT = "uipath-tool-call-count"
    TOOL_CALL_ORDER = "uipath-tool-call-order"
    TOOL_CALL_OUTPUT = "uipath-tool-call-output"
    BINARY_CLASSIFICATION = "uipath-binary-classification"
    MULTICLASS_CLASSIFICATION = "uipath-multiclass-classification"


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


class UiPathEvaluationError(Exception):
    """Base exception class for UiPath evaluation errors with structured error information."""

    def __init__(
        self,
        code: str,
        title: str,
        detail: str,
        category: UiPathEvaluationErrorCategory = UiPathEvaluationErrorCategory.UNKNOWN,
        prefix: str = "Python",
        include_traceback: bool = True,
    ):
        """Initialize the UiPathEvaluationError.

        ``detail`` is stored as given. ``include_traceback`` is kept for
        backward compatibility and has no effect: the traceback stays on the
        exception (``__traceback__``, ``__cause__``) for logging.
        """
        self.error_info = UiPathEvaluationErrorContract(
            code=f"{prefix}.{code}",
            title=title,
            detail=detail,
            category=category,
        )
        super().__init__(detail)

    @property
    def as_dict(self) -> dict[str, Any]:
        """Get the error information as a dictionary."""
        return self.error_info.model_dump()


# ── Backward-compatibility shim ──────────────────────────────────────────────
# ``AgentExecution`` was renamed to ``WorkloadExecution`` (unified-evals naming).
# Per the release policy's deprecation requirements, the old name keeps working
# but emits a FutureWarning when accessed. Remove this shim in uipath 3.0.
_DEPRECATED_NAMES = {"AgentExecution": "WorkloadExecution"}


def __getattr__(name: str) -> Any:
    new_name = _DEPRECATED_NAMES.get(name)
    if new_name is not None:
        warnings.warn(
            f"{name} is deprecated and will be removed in uipath 3.0; "
            f"use {new_name} instead.",
            FutureWarning,
            stacklevel=2,
        )
        return globals()[new_name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
