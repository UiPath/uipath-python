"""Contains evaluator for low-code eval sets."""

from typing import Any

from pydantic import Field

from ..models import BooleanEvaluationResult, EvaluationResult
from ..models.models import WorkloadExecution
from .base_legacy_evaluator import (
    LegacyEvaluationCriteria,
    LegacyEvaluatorConfig,
    track_evaluation_metrics,
)
from .legacy_deterministic_evaluator_base import BaseLegacyDeterministicEvaluator


class LegacyContainsEvaluatorConfig(LegacyEvaluatorConfig):
    """Configuration for legacy contains evaluators."""

    name: str = "LegacyContainsEvaluator"


class LegacyContainsEvaluator(
    BaseLegacyDeterministicEvaluator[LegacyContainsEvaluatorConfig]
):
    """Evaluator that checks that a text or a list contains the expected value.

    Texts are compared with case. A list contains a value when one of its elements
    equals it, with numbers normalized to floats.
    """

    value: Any = Field(
        default=None, description="Used by a row that has no expected output"
    )
    is_negated: bool = Field(default=False, alias="isNegated")

    def _resolve_target_outputs(
        self, actual: Any, expected: Any, *, is_line: bool | None = None
    ) -> tuple[Any, Any]:
        """Return both values, with the evaluator's value for a missing expected one.

        Raises:
            UiPathEvaluationError: If an output lacks the target output key
            ValueError: If there is no expected value
        """
        # A row without an expected output has an empty object.
        if expected in (None, {}):
            actual, _ = super()._resolve_target_outputs(actual, actual, is_line=is_line)
            expected = self.value
        else:
            actual, expected = super()._resolve_target_outputs(
                actual, expected, is_line=is_line
            )
        if expected is None or (isinstance(expected, str) and not expected.strip()):
            raise ValueError("Contains needs an expected value")
        return actual, expected

    @track_evaluation_metrics
    async def _evaluate_line_by_line(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Check a text line by line. A list has no lines, so it is checked whole."""
        actual, expected = self._resolve_target_outputs(
            workload_execution.workload_output,
            evaluation_criteria.expected_output,
            is_line=False,
        )
        if isinstance(actual, list):
            return await self.evaluate(workload_execution, evaluation_criteria)
        if evaluation_criteria.expected_output in (None, {}):
            # With a key, the base class resolves {} to the evaluator's value.
            whole = self.target_output_key == "*"
            evaluation_criteria = evaluation_criteria.model_copy(
                update={"expected_output": expected if whole else {}}
            )
        return await super()._evaluate_line_by_line(
            workload_execution, evaluation_criteria
        )

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate whether the actual output contains the expected output.

        Args:
            workload_execution: The execution details with the actual output
            evaluation_criteria: The criteria with the expected output

        Returns:
            EvaluationResult: Boolean result, inverted when the evaluator is negated

        Raises:
            UiPathEvaluationError: If an output lacks the target output key
            ValueError: If the values cannot be checked, also when negated
        """
        actual, expected = self._resolve_target_outputs(
            workload_execution.workload_output, evaluation_criteria.expected_output
        )
        if isinstance(actual, list):
            wanted = self._canonical_json(expected)
            found = any(self._canonical_json(item) == wanted for item in actual)
        elif isinstance(actual, str) and isinstance(expected, str):
            found = expected in actual
        else:
            raise ValueError(
                "Contains needs a list, or a text and an expected text, but got "
                f"{type(actual).__name__} and {type(expected).__name__}"
            )
        return BooleanEvaluationResult(score=found != self.is_negated)
