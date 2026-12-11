"""Score pre-computed workload outputs with a project's evaluators, without running the workload."""

import logging
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..constants import CUSTOM_EVALUATOR_PREFIX
from ..evaluators.base_evaluator import GenericBaseEvaluator
from ..evaluators.evaluator_factory import EvaluatorFactory
from ..models.models import (
    BooleanEvaluationResult,
    ErrorEvaluationResult,
    EvaluationResult,
    UiPathEvaluationError,
    WorkloadExecution,
)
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


def _with_expected_values(
    evaluator: GenericBaseEvaluator[Any, Any, Any], item: ScoringItem
) -> Any:
    """Criteria for this evaluator, filled with the item's expected output and behavior when it takes them."""
    criteria = (item.evaluation_criterias or {}).get(evaluator.id)
    if isinstance(criteria, dict) and not criteria:
        criteria = None
    criteria_type = getattr(evaluator, "evaluation_criteria_type", None)
    fields = set(getattr(criteria_type, "model_fields", {}) or {})
    additions: dict[str, Any] = {}
    if "expected_output" in fields and item.expected_output is not None:
        additions["expectedOutput"] = item.expected_output
    if "expected_agent_behavior" in fields:
        additions["expectedAgentBehavior"] = item.expected_behavior or ""
    if not additions:
        return criteria
    if criteria is None:
        return additions
    if isinstance(criteria, dict):
        return {**additions, **criteria}
    return criteria


def _details_text(details: Any) -> str | None:
    if details is None:
        return None
    if isinstance(details, BaseModel):
        return details.model_dump_json()
    return str(details)


def _to_result(
    item: ScoringItem,
    evaluator: GenericBaseEvaluator[Any, Any, Any],
    result: EvaluationResult,
    elapsed: float,
) -> ScoringResult:
    name = getattr(evaluator, "name", None)
    detail_dump: dict[str, Any] = {}
    if isinstance(result.details, BaseModel):
        detail_dump = result.details.model_dump()
    if isinstance(result, ErrorEvaluationResult):
        message = _details_text(result.details) or "Evaluator failed"
        return ScoringResult(
            eval_item_id=item.eval_item_id,
            evaluator_id=evaluator.id,
            evaluator_name=name,
            score_type="error",
            details=message,
            evaluation_time_seconds=elapsed,
            error=ScoringError(code="EvaluatorFailed", message=message),
        )
    is_boolean = isinstance(result, BooleanEvaluationResult)
    return ScoringResult(
        eval_item_id=item.eval_item_id,
        evaluator_id=evaluator.id,
        evaluator_name=name,
        score=(1.0 if result.score else 0.0) if is_boolean else float(result.score),
        score_type="boolean" if is_boolean else "numerical",
        details=_details_text(result.details),
        justification=detail_dump.get("justification"),
        expected_output=detail_dump.get("expected", item.expected_output),
        actual_output=detail_dump.get("actual", item.output),
        evaluation_time_seconds=elapsed,
    )


def _error_result(
    item_id: str, evaluator_id: str, code: str, message: str
) -> ScoringResult:
    return ScoringResult(
        eval_item_id=item_id,
        evaluator_id=evaluator_id,
        score_type="error",
        details=message,
        error=ScoringError(code=code, message=message),
    )


def _load(
    evaluator: dict[str, Any], evaluators_dir: Path
) -> GenericBaseEvaluator[Any, Any, Any]:
    return EvaluatorFactory.create_evaluator(
        _pin_schema_inside(evaluator, evaluators_dir), evaluators_dir
    )


async def score_request(
    request: ScoringRequest, evaluators_dir: Path
) -> ScoringResponse:
    """Score every item of the request with every evaluator in it.

    A failure is reported on the (item, evaluator) results it affects and never stops the other evaluators.

    Args:
        request: Evaluators and pre-computed workload results.
        evaluators_dir: The project's evaluations/evaluators directory, where custom evaluator source lives.
    """
    results: list[ScoringResult] = []
    loaded: list[tuple[str, GenericBaseEvaluator[Any, Any, Any] | ScoringError]] = []
    for config in request.evaluators:
        evaluator_id = str(config.get("id") or "")
        try:
            loaded.append((evaluator_id, _load(config, evaluators_dir)))
        except UiPathEvaluationError as e:
            loaded.append(
                (
                    evaluator_id,
                    ScoringError(code=e.error_info.code, message=e.error_info.title),
                )
            )
        except Exception as e:
            logger.warning("Could not load evaluator %s: %s", evaluator_id, e)
            loaded.append(
                (evaluator_id, ScoringError(code="EvaluatorLoadFailed", message=str(e)))
            )

    for item in request.items:
        execution = WorkloadExecution(
            agent_input=item.inputs,
            workload_output=item.output if item.output is not None else {},
            workload_trace=[span.to_readable_span() for span in item.spans],
            expected_agent_behavior=item.expected_behavior,
        )
        for evaluator_id, evaluator in loaded:
            if isinstance(evaluator, ScoringError):
                results.append(
                    _error_result(
                        item.eval_item_id,
                        evaluator_id,
                        evaluator.code,
                        evaluator.message,
                    )
                )
                continue
            start = time.perf_counter()
            try:
                result = await evaluator.validate_and_evaluate_criteria(
                    execution, _with_expected_values(evaluator, item)
                )
            except UiPathEvaluationError as e:
                results.append(
                    _error_result(
                        item.eval_item_id,
                        evaluator_id,
                        e.error_info.code,
                        e.error_info.title,
                    )
                )
                continue
            except Exception as e:
                results.append(
                    _error_result(
                        item.eval_item_id, evaluator_id, "EvaluatorFailed", str(e)
                    )
                )
                continue
            results.append(
                _to_result(item, evaluator, result, time.perf_counter() - start)
            )
    return ScoringResponse(results=results)
