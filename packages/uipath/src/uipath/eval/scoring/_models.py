"""Wire format for scoring pre-computed workload outputs (`uipath eval --score-request-*`)."""

import json
from typing import Any, Literal

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanContext, SpanKind, TraceFlags
from opentelemetry.trace.status import Status, StatusCode
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

SCORING_SCHEMA_VERSION = 1


_JSON_TEXT_KEYS = {"input.value", "output.value"}
# Objects that the trace exporter adds itself, so they never were text.
_EXPORTER_KEYS = {
    "input",
    "output",
    "arguments",
    "result",
    "usage",
    "settings",
    "toolCalls",
}


def _as_recorded(key: str, value: Any) -> Any:
    """Turn an attribute that the trace exporter parsed back into its JSON text."""
    if key in _JSON_TEXT_KEYS:
        return (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
    if not isinstance(value, (dict, list)) or key in _EXPORTER_KEYS:
        return value
    # A span can hold a list of plain values, but no objects.
    is_plain_list = isinstance(value, list) and not any(
        isinstance(v, (dict, list)) for v in value
    )
    return value if is_plain_list else json.dumps(value, ensure_ascii=False)


class _CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="ignore"
    )


class ScoringSpan(_CamelModel):
    """A span of the scored workload's trace.

    Snake-case keys are accepted as well, so an LLMOps span adapted by the eval worker passes through
    unchanged. Ids may be integers or hex strings.
    """

    name: str
    attributes: dict[str, Any] = Field(default_factory=dict)
    start_time: int = 0
    end_time: int = 0
    span_id: int = 0
    trace_id: int = 0
    parent_span_id: int | None = None
    parent_trace_id: int | None = None
    status_code: int = 0
    kind: int = 0

    @field_validator(
        "span_id", "trace_id", "parent_span_id", "parent_trace_id", mode="before"
    )
    @classmethod
    def _hex_id(cls, value: Any) -> Any:
        """Accept OTel hex or GUID-formatted ids as well as integers."""
        if isinstance(value, str):
            return int(value.replace("-", ""), 16) if value else None
        return value

    def to_readable_span(self) -> ReadableSpan:
        """Build the OpenTelemetry span evaluators read."""
        parent = None
        if self.parent_span_id is not None:
            parent = SpanContext(
                trace_id=self.parent_trace_id or self.trace_id,
                span_id=self.parent_span_id,
                is_remote=False,
                trace_flags=TraceFlags(0),
            )
        status = self.status_code if self.status_code in (0, 1, 2) else 0
        return ReadableSpan(
            name=self.name,
            context=SpanContext(
                trace_id=self.trace_id,
                span_id=self.span_id,
                is_remote=False,
                trace_flags=TraceFlags(0),
            ),
            parent=parent,
            attributes={k: _as_recorded(k, v) for k, v in self.attributes.items()},
            events=[],
            kind=SpanKind(self.kind) if self.kind in range(5) else SpanKind.INTERNAL,
            status=Status(StatusCode(status)),
            start_time=self.start_time,
            end_time=self.end_time,
        )


class ScoringItem(_CamelModel):
    """One already executed eval item."""

    eval_item_id: str
    inputs: dict[str, Any] | None = None
    output: Any = None
    # None when there is no trace, and an empty list when the agent made no calls.
    spans: list[ScoringSpan] | None = None
    # Criteria keyed by evaluator id.
    evaluation_criterias: dict[str, Any] | None = None
    expected_output: Any = None
    expected_behavior: str | None = None
    simulation_instructions: str | None = None


class ScoringRequest(_CamelModel):
    """Evaluators to run and the items to score with each of them."""

    schema_version: int = SCORING_SCHEMA_VERSION
    # Evaluator definitions as stored in evaluations/evaluators/*.json.
    evaluators: list[dict[str, Any]]
    items: list[ScoringItem]
    # Don't run an evaluator on an item without an entry for it, as `uipath eval` does.
    skip_left_out_evaluators: bool = False
    # For low-code evaluators whose model is "same-as-agent".
    agent_model: str | None = None

    @field_validator("schema_version")
    @classmethod
    def _known_version(cls, value: int) -> int:
        if value != SCORING_SCHEMA_VERSION:
            raise ValueError(
                f"The scoring request has version {value}, and this uipath reads only "
                f"version {SCORING_SCHEMA_VERSION}. Please update the uipath package."
            )
        return value


class ScoringError(_CamelModel):
    """Why an evaluator produced no score for an item."""

    code: str
    message: str


class ScoringResult(_CamelModel):
    """One evaluator's score for one item."""

    eval_item_id: str
    evaluator_id: str
    evaluator_name: str | None = None
    score: float = 0.0
    score_type: Literal["boolean", "numerical", "error"] = "numerical"
    details: str | None = None
    justification: Any = None
    expected_output: Any = None
    actual_output: Any = None
    evaluation_time_seconds: float = 0.0
    error: ScoringError | None = None


class ScoringResponse(_CamelModel):
    """Every (item, evaluator) result of a scoring request."""

    schema_version: int = SCORING_SCHEMA_VERSION
    results: list[ScoringResult]
