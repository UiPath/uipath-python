"""JSON similarity evaluator for flexible structural comparison of outputs."""

from typing import Any, TypeVar

from uipath_evals.scoring.json_similarity import (
    check_text_size,
    compare_strings,
    compare_tokens,
)
from uipath_evals.scoring.output_path import resolve_output_path

from ..models import EvaluationResult, NumericEvaluationResult
from ..models.models import WorkloadExecution
from .base_legacy_evaluator import LegacyEvaluationCriteria, LegacyEvaluatorConfig
from .legacy_deterministic_evaluator_base import BaseLegacyDeterministicEvaluator

T = TypeVar("T")


class LegacyJsonSimilarityEvaluatorConfig(LegacyEvaluatorConfig):
    """Configuration for legacy json-similarity evaluators."""

    name: str = "LegacyJsonSimilarityEvaluator"


class LegacyJsonSimilarityEvaluator(
    BaseLegacyDeterministicEvaluator[LegacyJsonSimilarityEvaluatorConfig]
):
    """Legacy deterministic evaluator that scores structural JSON similarity between expected and actual output.

    Compares expected versus actual JSON-like structures and returns a
    numerical score in the range [0, 100]. The comparison is token-based
    and tolerant for numbers and strings (via Levenshtein distance).
    """

    _compare_strings = staticmethod(compare_strings)

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate similarity between expected and actual JSON outputs.

        Uses token-based comparison with tolerance for numeric differences
        and Levenshtein distance for string similarity.

            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - actual_output: The actual output from the agent
                - spans: The execution spans to use for the evaluation
            evaluation_criteria: The criteria to evaluate

        Returns:
            EvaluationResult: Numerical score between 0-100 indicating similarity
        """
        actual_output = workload_execution.workload_output
        expected_output = evaluation_criteria.expected_output

        if self.target_output_key and self.target_output_key != "*":
            try:
                actual_output = resolve_output_path(
                    actual_output, self.target_output_key
                )
            except (KeyError, IndexError, TypeError):
                actual_output = {}

            try:
                expected_output = resolve_output_path(
                    expected_output, self.target_output_key
                )
            except (KeyError, IndexError, TypeError):
                expected_output = {}

        return NumericEvaluationResult(
            score=self._compare_json(expected_output, actual_output)
        )

    def _compare_json(self, expected: Any, actual: Any) -> float:
        check_text_size(expected, actual)
        matched_leaves, total_leaves = compare_tokens(expected, actual)
        if total_leaves == 0:
            return 100.0
        sim = (matched_leaves / total_leaves) * 100.0
        return max(0.0, min(100.0, sim))
