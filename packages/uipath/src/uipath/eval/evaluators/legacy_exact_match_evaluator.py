"""Exact match evaluator for binary pass/fail evaluation of workload outputs."""

from uipath_evals.scoring.output_path import resolve_output_path

from uipath.eval.models import BooleanEvaluationResult, EvaluationResult

from ..models.models import WorkloadExecution
from ._conversation_messages import drop_unexpected_citations
from .base_legacy_evaluator import LegacyEvaluationCriteria, LegacyEvaluatorConfig
from .legacy_deterministic_evaluator_base import BaseLegacyDeterministicEvaluator


class LegacyExactMatchEvaluatorConfig(LegacyEvaluatorConfig):
    """Configuration for legacy exact-match evaluators."""

    name: str = "LegacyExactMatchEvaluator"


class LegacyExactMatchEvaluator(
    BaseLegacyDeterministicEvaluator[LegacyExactMatchEvaluatorConfig]
):
    """Evaluator that performs exact structural matching between expected and actual outputs.

    This evaluator returns True if the actual output exactly matches the expected output
    after canonical JSON normalization, and False otherwise. Numbers are normalized
    to floats for consistent comparison.
    """

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate whether actual output exactly matches expected output.

        Args:
            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - actual_output: The actual output from the agent
                - spans: The execution spans to use for the evaluation
            evaluation_criteria: The criteria to evaluate

        Returns:
            EvaluationResult: Boolean result indicating exact match (True/False)
        """
        actual_output, expected_output = drop_unexpected_citations(
            workload_execution.workload_output,
            evaluation_criteria.expected_output,
            self.target_output_key,
        )

        if self.target_output_key and self.target_output_key != "*":
            if isinstance(actual_output, dict) and isinstance(expected_output, dict):
                actual_resolved = True
                expected_resolved = True

                try:
                    actual_output = resolve_output_path(
                        actual_output, self.target_output_key
                    )
                except (KeyError, IndexError, TypeError):
                    actual_resolved = False

                try:
                    expected_output = resolve_output_path(
                        expected_output, self.target_output_key
                    )
                except (KeyError, IndexError, TypeError):
                    expected_resolved = False

                if not actual_resolved or not expected_resolved:
                    actual_output = expected_output = {}

        return BooleanEvaluationResult(
            score=self._canonical_json(actual_output)
            == self._canonical_json(expected_output)
        )
