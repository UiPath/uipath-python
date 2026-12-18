"""Helpers for serializing, deserializing, and configuring OpenTelemetry spans."""

import json
import logging
from typing import Any

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.trace import (
    Span,
    SpanContext,
    SpanKind,
    Status,
    StatusCode,
    TraceFlags,
)
from pydantic import BaseModel, ConfigDict, Field

from uipath.runtime import UiPathRuntimeStorageProtocol
from uipath.runtime.schema import UiPathRuntimeSchema

logger = logging.getLogger(__name__)


# --- Serialization / Deserialization ---


def serialize_span(span: ReadableSpan) -> dict[str, Any]:
    """Serialize a ReadableSpan to a JSON-compatible dict for storage."""
    ctx = span.context
    context_data = None
    if ctx:
        context_data = {
            "trace_id": ctx.trace_id,
            "span_id": ctx.span_id,
            "trace_flags": int(ctx.trace_flags),
        }

    parent_data = None
    if span.parent:
        parent_data = {
            "trace_id": span.parent.trace_id,
            "span_id": span.parent.span_id,
            "trace_flags": int(span.parent.trace_flags),
        }

    attrs: dict[str, Any] = {}
    if span.attributes:
        for k, v in span.attributes.items():
            attrs[k] = list(v) if isinstance(v, tuple) else v

    events_data = []
    if span.events:
        for e in span.events:
            event_attrs: dict[str, Any] = {}
            if e.attributes:
                for k, v in e.attributes.items():
                    event_attrs[k] = list(v) if isinstance(v, tuple) else v
            events_data.append(
                {
                    "name": e.name,
                    "attributes": event_attrs,
                    "timestamp": e.timestamp,
                }
            )

    return {
        "name": span.name,
        "context": context_data,
        "parent": parent_data,
        "attributes": attrs,
        "events": events_data,
        "status_code": span.status.status_code.value if span.status else 0,
        "status_description": span.status.description if span.status else None,
        "start_time": span.start_time,
        "end_time": span.end_time,
        "kind": span.kind.value if span.kind else 0,
    }


def deserialize_span(data: dict[str, Any]) -> ReadableSpan:
    """Deserialize a dict back to a ReadableSpan."""
    context = None
    if data.get("context"):
        context = SpanContext(
            trace_id=data["context"]["trace_id"],
            span_id=data["context"]["span_id"],
            is_remote=False,
            trace_flags=TraceFlags(data["context"].get("trace_flags", 0)),
        )

    parent = None
    if data.get("parent"):
        parent = SpanContext(
            trace_id=data["parent"]["trace_id"],
            span_id=data["parent"]["span_id"],
            is_remote=False,
            trace_flags=TraceFlags(data["parent"].get("trace_flags", 0)),
        )

    status = Status(
        status_code=StatusCode(data.get("status_code", 0)),
        description=data.get("status_description"),
    )

    events = []
    for e in data.get("events", []):
        events.append(
            Event(
                name=e["name"],
                attributes=e.get("attributes"),
                timestamp=e.get("timestamp"),
            )
        )

    return ReadableSpan(
        name=data["name"],
        context=context,
        parent=parent,
        attributes=data.get("attributes"),
        events=events,
        status=status,
        start_time=data.get("start_time"),
        end_time=data.get("end_time"),
        kind=SpanKind(data.get("kind", 0)),
    )


# One stored part per suspended run of an eval item, keyed "<eval_item_id>:<index>".
SPAN_PARTS_NAMESPACE = "eval_execution_span_parts"
# The number of parts stored for an eval item, keyed by eval_item_id.
SPAN_PART_COUNT_NAMESPACE = "eval_execution_span_part_count"
# All spans of an eval item as one value, as versions before parts stored them.
LEGACY_SPANS_NAMESPACE = "eval_execution_spans"


def _span_part_key(eval_item_id: str, index: int) -> str:
    return f"{eval_item_id}:{index}"


async def _stored_span_part_count(
    storage: UiPathRuntimeStorageProtocol, execution_id: str, eval_item_id: str
) -> int:
    data = await storage.get_value(
        runtime_id=execution_id,
        namespace=SPAN_PART_COUNT_NAMESPACE,
        key=eval_item_id,
    )
    count = data.get("count") if isinstance(data, dict) else None
    return count if isinstance(count, int) and count > 0 else 0


async def save_execution_spans(
    storage: UiPathRuntimeStorageProtocol,
    execution_id: str,
    eval_item_id: str,
    spans: list[ReadableSpan],
    *,
    append: bool,
) -> None:
    """Store the spans of one suspended run of an eval item as its next part.

    Args:
        storage: The runtime storage that survives suspend and resume.
        execution_id: The eval execution the spans belong to.
        eval_item_id: The eval item the spans belong to.
        spans: The spans of this run only.
        append: True for a resumed run: the part goes after the parts already
            stored. False for a fresh run: earlier parts are dropped.
    """
    if append:
        index = await _stored_span_part_count(storage, execution_id, eval_item_id)
    else:
        index = 0
        await storage.set_value(
            runtime_id=execution_id,
            namespace=LEGACY_SPANS_NAMESPACE,
            key=eval_item_id,
            value=None,
        )
    await storage.set_value(
        runtime_id=execution_id,
        namespace=SPAN_PARTS_NAMESPACE,
        key=_span_part_key(eval_item_id, index),
        value={"spans": [serialize_span(s) for s in spans]},
    )
    await storage.set_value(
        runtime_id=execution_id,
        namespace=SPAN_PART_COUNT_NAMESPACE,
        key=eval_item_id,
        value={"count": index + 1},
    )
    logger.info(
        f"Saved {len(spans)} execution spans for eval_item {eval_item_id} "
        f"(part {index + 1})"
    )


async def load_execution_spans(
    storage: UiPathRuntimeStorageProtocol,
    execution_id: str,
    eval_item_id: str,
) -> list[ReadableSpan]:
    """Load the spans every suspended run of an eval item stored, oldest first."""
    spans: list[ReadableSpan] = []
    legacy = await storage.get_value(
        runtime_id=execution_id,
        namespace=LEGACY_SPANS_NAMESPACE,
        key=eval_item_id,
    )
    if isinstance(legacy, dict) and "spans" in legacy:
        spans.extend(deserialize_span(s) for s in legacy["spans"])

    count = await _stored_span_part_count(storage, execution_id, eval_item_id)
    for index in range(count):
        part = await storage.get_value(
            runtime_id=execution_id,
            namespace=SPAN_PARTS_NAMESPACE,
            key=_span_part_key(eval_item_id, index),
        )
        if not isinstance(part, dict) or "spans" not in part:
            logger.warning(
                f"Stored span part {index + 1} of {count} is missing for "
                f"eval_item {eval_item_id}"
            )
            continue
        spans.extend(deserialize_span(s) for s in part["spans"])

    if spans:
        logger.info(
            f"Loaded {len(spans)} saved execution spans for eval_item {eval_item_id}"
        )
    return spans


# --- Span attribute configuration ---


class EvalSetRunOutput(BaseModel):
    """Output model for Evaluation Set Run span."""

    model_config = ConfigDict(populate_by_name=True)

    scores: dict[str, float] = Field(..., alias="scores")


class EvaluationOutput(BaseModel):
    """Output model for Evaluation span."""

    model_config = ConfigDict(populate_by_name=True)

    scores: dict[str, float] = Field(..., alias="scores")


class EvaluationOutputSpanOutput(BaseModel):
    """Output model for Evaluation output span."""

    model_config = ConfigDict(populate_by_name=True)

    type: int = Field(1, alias="type")
    score: float = Field(..., alias="score")
    evaluator_id: str | None = Field(None, alias="evaluatorId")
    justification: str | None = Field(None, alias="justification")


def normalize_score_to_100(score: float) -> float:
    """Normalize score to 0-100 range.

    Args:
        score: Score value (can be 0-1 or 0-100)

    Returns:
        Score normalized to 0-100 range
    """
    # If score is between 0-1, scale to 0-100
    if 0 <= score <= 1:
        return round(score * 100, 2)
    # Otherwise assume it's already 0-100
    return round(min(max(score, 0), 100), 2)


def extract_evaluator_scores(evaluation_run_results: Any) -> dict[str, float]:
    """Extract scores per evaluator from evaluation run results.

    Args:
        evaluation_run_results: UiPathEvalRunResult object containing evaluation results

    Returns:
        Dictionary mapping evaluator names to their normalized scores (0-100)
    """
    scores: dict[str, float] = {}
    if not evaluation_run_results.evaluation_run_results:
        return scores

    for result in evaluation_run_results.evaluation_run_results:
        evaluator_name = result.evaluator_name
        score = result.result.score
        scores[evaluator_name] = normalize_score_to_100(score)

    return scores


def set_eval_set_run_output_and_metadata(
    span: Span,
    evaluator_scores: dict[str, float],
    execution_id: str,
    input_schema: dict[str, Any] | None,
    output_schema: dict[str, Any] | None,
    success: bool = True,
) -> None:
    """Set output and metadata attributes for Evaluation Set Run span.

    Args:
        span: The OpenTelemetry span to set attributes on
        evaluator_scores: Dictionary mapping evaluator names to their average scores (0-100)
        execution_id: The execution ID for the evaluation set run
        input_schema: The input schema from the runtime
        output_schema: The output schema from the runtime
        success: Whether the evaluation set run was successful
    """
    # Set span output with scores per evaluator using Pydantic model (formatted for UI rendering)
    output = EvalSetRunOutput(scores=evaluator_scores)
    span.set_attribute("output", output.model_dump_json(by_alias=True, indent=2))

    # Set metadata attributes
    span.set_attribute("agentId", execution_id)
    span.set_attribute("agentName", "N/A")

    # Set schemas as formatted JSON strings for proper rendering in UI
    if input_schema:
        try:
            span.set_attribute("inputSchema", json.dumps(input_schema, indent=2))
        except (TypeError, ValueError):
            span.set_attribute("inputSchema", "{}")
    else:
        span.set_attribute("inputSchema", "{}")

    if output_schema:
        try:
            span.set_attribute("outputSchema", json.dumps(output_schema, indent=2))
        except (TypeError, ValueError):
            span.set_attribute("outputSchema", "{}")
    else:
        span.set_attribute("outputSchema", "{}")

    # Set span status
    if success:
        span.set_status(Status(StatusCode.OK))


def set_evaluation_output_and_metadata(
    span: Span,
    evaluator_scores: dict[str, float],
    execution_id: str,
    input_data: dict[str, Any] | None = None,
    has_error: bool = False,
    error_message: str | None = None,
) -> None:
    """Set output and metadata attributes for Evaluation span.

    Args:
        span: The OpenTelemetry span to set attributes on
        evaluator_scores: Dictionary mapping evaluator names to their scores (0-100)
        execution_id: The execution ID for this evaluation
        input_data: The input data for this evaluation
        has_error: Whether the evaluation had an error
        error_message: Optional error message if has_error is True
    """
    # Set span output with scores per evaluator using Pydantic model (formatted for UI rendering)
    output = EvaluationOutput(scores=evaluator_scores)
    span.set_attribute("output", output.model_dump_json(by_alias=True, indent=2))

    # Set input data if provided (formatted JSON for UI rendering)
    if input_data is not None:
        try:
            span.set_attribute("input", json.dumps(input_data, indent=2))
        except (TypeError, ValueError):
            span.set_attribute("input", "{}")

    # Set metadata attributes
    span.set_attribute("agentId", execution_id)
    span.set_attribute("agentName", "N/A")

    # Set span status based on success
    if has_error and error_message:
        span.set_status(Status(StatusCode.ERROR, error_message))
    elif not has_error:
        span.set_status(Status(StatusCode.OK))


def set_evaluation_output_span_output(
    span: Span,
    score: float,
    evaluator_id: str | None = None,
    justification: str | None = None,
) -> None:
    """Set output attribute for Evaluation output span.

    Args:
        span: The OpenTelemetry span to set attributes on
        score: The evaluation score (0-100)
        evaluator_id: The ID of the evaluator that produced this score
        justification: Optional justification text for the score
    """
    # Normalize score to 0-100 range
    normalized_score = normalize_score_to_100(score)

    # Set output using Pydantic model (formatted for UI rendering)
    output = EvaluationOutputSpanOutput(
        score=normalized_score,
        evaluator_id=evaluator_id,
        justification=justification,
    )
    span.set_attribute(
        "output", output.model_dump_json(by_alias=True, exclude_none=True, indent=2)
    )


# High-level wrapper functions that handle complete flow


async def configure_eval_set_run_span(
    span: Span,
    evaluator_averages: dict[str, float],
    execution_id: str,
    schema: UiPathRuntimeSchema,
    success: bool = True,
) -> None:
    """Configure Evaluation Set Run span with output and metadata.

    This high-level function handles:
    - Normalizing evaluator scores to 0-100 range
    - Getting runtime schemas
    - Setting all span attributes

    Args:
        span: The OpenTelemetry span to configure
        evaluator_averages: Dictionary mapping evaluator names to their average scores
        execution_id: The execution ID for the evaluation set run
        schema: The runtime schema
        success: Whether the evaluation set run was successful
    """
    # Normalize all scores to 0-100 range
    evaluator_scores = {
        evaluator_name: normalize_score_to_100(score)
        for evaluator_name, score in evaluator_averages.items()
    }

    # Get runtime schemas
    try:
        input_schema = schema.input
        output_schema = schema.output
    except Exception:
        input_schema = None
        output_schema = None

    # Set span output and metadata
    set_eval_set_run_output_and_metadata(
        span=span,
        evaluator_scores=evaluator_scores,
        execution_id=execution_id,
        input_schema=input_schema,
        output_schema=output_schema,
        success=success,
    )


async def configure_evaluation_span(
    span: Span,
    evaluation_run_results: Any,
    execution_id: str,
    input_data: dict[str, Any] | None = None,
    agent_execution_output: Any | None = None,
) -> None:
    """Configure Evaluation span with output and metadata.

    This high-level function handles:
    - Extracting scores per evaluator from evaluation results
    - Normalizing scores to 0-100 range
    - Determining error status
    - Setting all span attributes

    Args:
        span: The OpenTelemetry span to configure
        evaluation_run_results: UiPathEvalRunResult object containing evaluation results
        execution_id: The execution ID for this evaluation
        input_data: The input data for this evaluation
        agent_execution_output: Optional workload execution output for error checking
    """
    # Extract evaluator scores (already normalized to 0-100)
    evaluator_scores = extract_evaluator_scores(evaluation_run_results)

    # Determine error status
    has_error = False
    error_message = None
    if agent_execution_output is not None:
        try:
            if agent_execution_output.result.error:
                has_error = True
                error_message = str(agent_execution_output.result.error)
        except (AttributeError, NameError, UnboundLocalError):
            pass

    # Set span output and metadata
    set_evaluation_output_and_metadata(
        span=span,
        evaluator_scores=evaluator_scores,
        execution_id=execution_id,
        input_data=input_data,
        has_error=has_error,
        error_message=error_message,
    )
