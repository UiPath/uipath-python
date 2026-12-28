"""JSON similarity evaluator for flexible structural comparison of outputs."""

from typing import Any

from uipath_evals.scoring.json_similarity import (
    check_text_size,
    compare_strings,
    compare_tokens,
)

from .._helpers.helpers import to_json_value
from ..models import (
    EvaluationResult,
    EvaluatorType,
    NumericEvaluationResult,
    WorkloadExecution,
)
from .base_evaluator import BaseEvaluatorJustification
from .output_evaluator import (
    OutputEvaluationCriteria,
    OutputEvaluator,
    OutputEvaluatorConfig,
)


class JsonSimilarityJustification(BaseEvaluatorJustification):
    """Justification for the JSON similarity evaluator."""

    matched_leaves: float
    total_leaves: float


class JsonSimilarityEvaluatorConfig(OutputEvaluatorConfig[OutputEvaluationCriteria]):
    """Configuration for the json similarity evaluator."""

    name: str = "JsonSimilarityEvaluator"


class JsonSimilarityEvaluator(
    OutputEvaluator[
        OutputEvaluationCriteria,
        JsonSimilarityEvaluatorConfig,
        JsonSimilarityJustification,
    ]
):
    """Deterministic evaluator that scores structural JSON similarity between expected and actual output.

    Compares expected versus actual JSON-like structures and returns a
    numerical score in the range [0, 100]. The comparison is token-based
    and tolerant for numbers and strings (via Levenshtein distance).
    """

    _compare_strings = staticmethod(compare_strings)

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.JSON_SIMILARITY.value

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: OutputEvaluationCriteria,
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
        expected_output = self._get_expected_output(evaluation_criteria)
        actual_output = self._get_actual_output(workload_execution)
        score, justification = self._compare_json(
            expected_output,
            actual_output,
        )
        validated_justification = self.validate_justification(justification)
        return NumericEvaluationResult(
            score=score,
            details=validated_justification,
        )

    def _compare_json(self, expected: Any, actual: Any) -> tuple[float, dict[str, Any]]:
        check_text_size(expected, actual)
        matched_leaves, total_leaves = compare_tokens(expected, actual)
        if total_leaves == 0:
            sim = 1.0
        else:
            sim = matched_leaves / total_leaves
        return (
            max(0.0, min(1.0, sim)),
            {
                "expected": to_json_value(expected),
                "actual": to_json_value(actual),
                "matched_leaves": matched_leaves,
                "total_leaves": total_leaves,
            },
        )
