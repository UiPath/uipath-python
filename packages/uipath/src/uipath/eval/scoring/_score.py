"""Score pre-computed workload outputs with a project's evaluators, without running the workload."""

import asyncio
import json
import logging
import math
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ...functions.type_conversion import convert_from_class
from .._helpers.criteria import with_expected_output, with_item_value
from .._helpers.helpers import to_json_value
from ..constants import CUSTOM_EVALUATOR_PREFIX
from ..evaluators.base_evaluator import GenericBaseEvaluator
from ..evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from ..evaluators.evaluator_factory import EvaluatorFactory
from ..evaluators.llm_judge_trajectory_evaluator import TrajectoryEvaluationCriteria
from ..models.models import (
    EVALUATOR_FAILED_CODE,
    BooleanEvaluationResult,
    ErrorEvaluationResult,
    EvaluationResult,
    UiPathEvaluationError,
    UiPathEvaluationErrorContract,
    WorkloadExecution,
)
from ._missing_trace import TRACE_MISSING, TraceReads, without_trace
from ._models import (
    ScoringError,
    ScoringItem,
    ScoringRequest,
    ScoringResponse,
    ScoringResult,
)

logger = logging.getLogger(__name__)


def _pin_schema_inside(
    evaluator: dict[str, Any], evaluators_dir: Path
) -> dict[str, Any]:
    """Resolve a custom evaluator's source under evaluators_dir and pin it as an absolute path.

    The request may come from an Orchestrator attachment, so its schema is untrusted. The factory would
    try the path relative to the working directory first, so it only ever gets a path resolved here.
    """
    schema = evaluator.get("evaluatorSchema") or ""
    if not schema.startswith(CUSTOM_EVALUATOR_PREFIX):
        return evaluator
    file_part, _, class_name = schema[len(CUSTOM_EVALUATOR_PREFIX) :].rpartition(":")
    refused = ValueError(
        f"evaluatorSchema '{schema}' must point to a file under {evaluators_dir}"
    )
    relative = Path(file_part)
    if not file_part or relative.is_absolute() or ".." in relative.parts:
        raise refused
    root = evaluators_dir.resolve()
    for candidate in (root / relative, root / "custom" / relative):
        if candidate.is_file():
            resolved = candidate.resolve()
            if not resolved.is_relative_to(root):
                raise refused
            return {
                **evaluator,
                "evaluatorSchema": f"{CUSTOM_EVALUATOR_PREFIX}{resolved}:{class_name}",
            }
    raise ValueError(f"evaluatorSchema '{schema}': no such file under {evaluators_dir}")


def _criteria(
    evaluator: GenericBaseEvaluator[Any, Any, Any], item: ScoringItem
) -> dict[str, Any] | None:
    """This evaluator's criteria, filled with the item's values when it takes them."""
    criteria_type = evaluator.evaluation_criteria_type
    criteria = with_expected_output(
        (item.evaluation_criterias or {}).get(evaluator.id),
        criteria_type,
        item.expected_output,
    )
    behavior = item.expected_behavior or ""
    if issubclass(criteria_type, LegacyEvaluationCriteria):
        # Both are required there, and `uipath eval` fills them from the row too.
        if item.expected_output is not None:
            criteria = with_item_value(
                criteria, criteria_type, "expected_output", item.expected_output
            )
        return with_item_value(
            criteria, criteria_type, "expected_agent_behavior", behavior
        )
    if behavior and issubclass(criteria_type, TrajectoryEvaluationCriteria):
        criteria = with_item_value(
            criteria, criteria_type, "expected_agent_behavior", behavior
        )
    return criteria or None


def _error_text(error: UiPathEvaluationErrorContract) -> str:
    if error.code == EVALUATOR_FAILED_CODE:
        return error.detail
    return f"{error.title}. {error.detail}"


def _to_scoring_error(result: ErrorEvaluationResult) -> ScoringError:
    if result.error_info is None:
        message = str(result.details or "Evaluator failed")
        return ScoringError(code=EVALUATOR_FAILED_CODE, message=message)
    return ScoringError(
        code=result.error_info.code, message=_error_text(result.error_info)
    )


def _error_result(
    item: ScoringItem, evaluator_id: str, error: ScoringError
) -> ScoringResult:
    return ScoringResult(
        eval_item_id=item.eval_item_id,
        evaluator_id=evaluator_id,
        score_type="error",
        details=error.message,
        error=error,
    )


def _trace_missing(
    item: ScoringItem, evaluator: GenericBaseEvaluator[Any, Any, Any], elapsed: float
) -> ScoringResult:
    missing = _error_result(item, evaluator.id, TRACE_MISSING)
    return missing.model_copy(update={"evaluation_time_seconds": elapsed})


def _to_result(
    item: ScoringItem,
    evaluator: GenericBaseEvaluator[Any, Any, Any],
    result: EvaluationResult,
    elapsed: float,
) -> ScoringResult:
    if isinstance(result, ErrorEvaluationResult):
        failed = _error_result(item, evaluator.id, _to_scoring_error(result))
        return failed.model_copy(update={"evaluation_time_seconds": elapsed})

    score = float(result.score)
    if not math.isfinite(score):
        raise ValueError(
            f"The evaluator returned {score}, which is not a finite number."
        )

    # Details can hold anything, and one value JSON can't write would lose every score.
    details = result.details
    fields: dict[str, Any] = {}
    if isinstance(details, BaseModel):
        fields = {k: to_json_value(v) for k, v in details.model_dump().items()}
        details = json.dumps(fields, ensure_ascii=False)
    is_boolean = isinstance(result, BooleanEvaluationResult)
    return ScoringResult(
        eval_item_id=item.eval_item_id,
        evaluator_id=evaluator.id,
        evaluator_name=getattr(evaluator, "name", None),
        score=score,
        score_type="boolean" if is_boolean else "numerical",
        details=details,
        justification=fields.get("justification"),
        expected_output=fields.get("expected", item.expected_output),
        actual_output=fields.get("actual", item.output),
        evaluation_time_seconds=elapsed,
    )


def _load(
    evaluator: dict[str, Any], evaluators_dir: Path, agent_model: str | None
) -> GenericBaseEvaluator[Any, Any, Any]:
    # A name sent as null would overwrite the one in evaluatorConfig.
    config = {k: v for k, v in evaluator.items() if v is not None}
    return EvaluatorFactory.create_evaluator(
        _pin_schema_inside(config, evaluators_dir), evaluators_dir, agent_model
    )


def _load_or_error(
    evaluator: dict[str, Any], evaluators_dir: Path, agent_model: str | None
) -> GenericBaseEvaluator[Any, Any, Any] | ScoringError:
    try:
        return _load(evaluator, evaluators_dir, agent_model)
    except UiPathEvaluationError as e:
        return ScoringError(code=e.error_info.code, message=_error_text(e.error_info))
    except SystemExit as e:
        message = f"The evaluator's file ended the process (SystemExit: {e.code})."
    except Exception as e:
        message = str(e)
    logger.warning("Could not load evaluator %s: %s", evaluator.get("id"), message)
    return ScoringError(code="EvaluatorLoadFailed", message=message)


def _workload_output(output: Any) -> dict[str, Any] | str:
    """The output as `uipath eval` hands it over: a list or number is under "result"."""
    if isinstance(output, str):
        return output or {}
    return convert_from_class(output)


def _execution(item: ScoringItem, trace_reads: TraceReads) -> WorkloadExecution:
    execution = WorkloadExecution(
        agent_input=item.inputs,
        workload_output=_workload_output(item.output),
        workload_trace=[span.to_readable_span() for span in item.spans or []],
        expected_agent_behavior=item.expected_behavior,
        simulation_instructions=item.simulation_instructions or "",
    )
    return (
        execution if item.spans is not None else without_trace(execution, trace_reads)
    )


async def _score_item(
    item: ScoringItem, evaluator: GenericBaseEvaluator[Any, Any, Any]
) -> ScoringResult:
    start = time.perf_counter()
    trace_reads = TraceReads()
    try:
        # A copy for each evaluator, because its code can change what it reads.
        own = item.model_copy(deep=True)
        result = await evaluator.validate_and_evaluate_criteria(
            _execution(own, trace_reads), _criteria(evaluator, own)
        )
        if trace_reads.seen:
            return _trace_missing(item, evaluator, time.perf_counter() - start)
        return _to_result(item, evaluator, result, time.perf_counter() - start)
    except SystemExit as e:
        failure: Exception = RuntimeError(
            f"The evaluator ended the process (SystemExit: {e.code})."
        )
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if task and task.cancelling():
            raise
        failure = RuntimeError("A call inside the evaluator was cancelled.")
    except Exception as e:
        failure = e
    elapsed = time.perf_counter() - start
    if trace_reads.seen:
        return _trace_missing(item, evaluator, elapsed)
    return _to_result(
        item, evaluator, ErrorEvaluationResult.from_exception(failure), elapsed
    )


async def score_request(
    request: ScoringRequest, evaluators_dir: Path
) -> ScoringResponse:
    """Score every item of the request with every evaluator in it.

    A failure is reported on the (item, evaluator) results it affects and never stops the other evaluators.
    One evaluator instance scores all items, as in `uipath eval`.

    Args:
        request: Evaluators and pre-computed workload results.
        evaluators_dir: The project's evaluators directory, where custom evaluator source lives.
    """
    loaded = [
        (
            str(config.get("id") or ""),
            _load_or_error(config, evaluators_dir, request.agent_model),
        )
        for config in request.evaluators
    ]
    results: list[ScoringResult] = []
    for item in request.items:
        for evaluator_id, evaluator in loaded:
            if request.skip_left_out_evaluators and evaluator_id not in (
                item.evaluation_criterias or {}
            ):
                continue
            results.append(
                _error_result(item, evaluator_id, evaluator)
                if isinstance(evaluator, ScoringError)
                else await _score_item(item, evaluator)
            )
    return ScoringResponse(results=results)
