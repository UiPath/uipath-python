"""Models for evaluation framework including execution data and evaluation results."""

import warnings
from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan
from pydantic import BaseModel, ConfigDict
from uipath_evals.errors import (
    UiPathEvaluationError,
    UiPathEvaluationErrorCategory,
    UiPathEvaluationErrorContract,
)
from uipath_evals.execution import (
    ToolCall,
    ToolOutput,
    WorkloadExecution,
)
from uipath_evals.results import (
    EVALUATOR_FAILED_CODE,
    BaseEvaluationResult,
    BooleanEvaluationResult,
    ErrorEvaluationResult,
    EvaluationResult,
    EvaluationResultDto,
    NumericEvaluationResult,
    ScoreType,
)

__all__ = [
    "BaseEvaluationResult",
    "BooleanEvaluationResult",
    "EVALUATOR_FAILED_CODE",
    "ErrorEvaluationResult",
    "EvalItemResult",
    "EvaluationResult",
    "EvaluationResultDto",
    "EvaluatorType",
    "LLMResponse",
    "LegacyEvaluatorCategory",
    "LegacyEvaluatorType",
    "NumericEvaluationResult",
    "ScoreType",
    "ToolCall",
    "ToolOutput",
    "TrajectoryEvaluationSpan",
    "TrajectoryEvaluationTrace",
    "UiPathEvaluationError",
    "UiPathEvaluationErrorCategory",
    "UiPathEvaluationErrorContract",
    "WorkloadExecution",
]


class LLMResponse(BaseModel):
    """Response from an LLM evaluator."""

    score: float
    justification: str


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


# ── Backward-compatibility shim ──────────────────────────────────────────────
# ``AgentExecution`` was renamed to ``WorkloadExecution`` (unified-evals naming).
# Per the release policy's deprecation requirements, the old name keeps working
# but emits a DeprecationWarning when accessed. Remove this shim in uipath 3.0.
_DEPRECATED_NAMES = {"AgentExecution": "WorkloadExecution"}


def __getattr__(name: str) -> Any:
    new_name = _DEPRECATED_NAMES.get(name)
    if new_name is not None:
        warnings.warn(
            f"{name} is deprecated and will be removed in uipath 3.0; "
            f"use {new_name} instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return globals()[new_name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
