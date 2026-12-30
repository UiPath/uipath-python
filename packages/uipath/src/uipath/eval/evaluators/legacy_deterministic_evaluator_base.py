"""Base class for deterministic evaluators that provide consistent outputs."""

import json
from abc import ABC
from typing import Any, Generic, TypeVar

from uipath_evals.scoring.output_path import resolve_output_path

from ..models import EvaluationResult
from ..models.models import (
    UiPathEvaluationError,
    UiPathEvaluationErrorCategory,
    WorkloadExecution,
)
from .base_legacy_evaluator import (
    BaseLegacyEvaluator,
    LegacyEvaluationCriteria,
    LegacyEvaluatorConfig,
    track_evaluation_metrics,
)

T = TypeVar("T", bound=LegacyEvaluatorConfig)


class BaseLegacyDeterministicEvaluator(BaseLegacyEvaluator[T], Generic[T], ABC):
    """Base class for evaluators that produce deterministic, reproducible results.

    This class provides utility methods for canonical JSON comparison and number normalization
    to ensure consistent evaluation results across runs.
    """

    def _resolve_target_outputs(
        self, actual: Any, expected: Any, *, is_line: bool | None = None
    ) -> tuple[Any, Any]:
        """Return the value at the target output key of both outputs.

        Args:
            actual: The agent's output.
            expected: The expected output.
            is_line: Whether the outputs are lines, which are wrapped under the whole
                key, dots included. By default, the evaluator's line-by-line setting.

        Raises:
            UiPathEvaluationError: If an output lacks the key. It names the key and
                the outputs that lack it.
        """
        key = self.target_output_key
        if is_line is None:
            is_line = self.line_by_line_evaluation
        values: list[Any] = []
        missing_in: list[str] = []
        for side, output in (("expected", expected), ("actual", actual)):
            try:
                values.append(resolve_output_path(output, key))
            except (KeyError, IndexError, TypeError):
                if is_line and isinstance(output, dict) and key in output:
                    values.append(output[key])
                else:
                    missing_in.append(side)
        if missing_in:
            where = f"{' and '.join(missing_in)} output"
            raise UiPathEvaluationError(
                code="TARGET_OUTPUT_KEY_NOT_FOUND",
                title=f"Target output key not found in {where}",
                detail=f"Target output key '{key}' not found in {where}",
                category=UiPathEvaluationErrorCategory.USER,
            )
        expected_value, actual_value = values
        return actual_value, expected_value

    @track_evaluation_metrics
    async def _evaluate_line_by_line(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Find the target key before the split, so a missing key is one error."""
        key = self.target_output_key
        actual = workload_execution.workload_output
        expected = evaluation_criteria.expected_output
        if (
            key
            and key != "*"
            and isinstance(actual, dict)
            and isinstance(expected, dict)
        ):
            actual, expected = self._resolve_target_outputs(
                actual, expected, is_line=False
            )
            workload_execution = workload_execution.model_copy(
                update={"workload_output": {key: actual}}
            )
            evaluation_criteria = evaluation_criteria.model_copy(
                update={"expected_output": {key: expected}}
            )
        return await super()._evaluate_line_by_line(
            workload_execution, evaluation_criteria
        )

    def _canonical_json(self, obj: Any) -> str:
        """Convert an object to canonical JSON string for consistent comparison.

        Args:
            obj: The object to convert to canonical JSON

        Returns:
            str: Canonical JSON string with normalized numbers and sorted keys
        """
        return json.dumps(
            self._normalize_numbers(obj),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    def _normalize_numbers(self, obj: Any) -> Any:
        """Recursively normalize numbers in nested data structures.

        Converts all numeric values (int, float) to float for consistent comparison,
        while preserving booleans and other data types.

        Args:
            obj: The object to normalize

        Returns:
            Any: Object with normalized numbers
        """
        if isinstance(obj, dict):
            return {k: self._normalize_numbers(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self._normalize_numbers(v) for v in obj]
        if isinstance(obj, (int, float)) and not isinstance(obj, bool):
            return float(obj)
        return obj
