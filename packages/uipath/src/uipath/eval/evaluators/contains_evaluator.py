"""Contains evaluator for workload outputs."""

from .._helpers.helpers import to_json_value
from ..models import (
    EvaluationResult,
    EvaluatorType,
    NumericEvaluationResult,
    WorkloadExecution,
)
from .base_evaluator import BaseEvaluationCriteria, BaseEvaluatorJustification
from .output_evaluator import (
    BaseOutputEvaluator,
    OutputEvaluatorConfig,
)


class ContainsEvaluationCriteria(BaseEvaluationCriteria):
    """Evaluation criteria for the contains evaluator."""

    search_text: str


class ContainsEvaluatorConfig(OutputEvaluatorConfig[ContainsEvaluationCriteria]):
    """Configuration for the contains evaluator."""

    name: str = "ContainsEvaluator"
    case_sensitive: bool = False
    negated: bool = False


class ContainsEvaluator(
    BaseOutputEvaluator[
        ContainsEvaluationCriteria, ContainsEvaluatorConfig, BaseEvaluatorJustification
    ]
):
    """Evaluator that checks if the actual output contains the expected output.

    This evaluator returns True if the actual output contains the expected output,
    and False otherwise. It supports case sensitivity and negation options.
    """

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.CONTAINS.value

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: ContainsEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate whether actual output contains the expected output.

        Args:
            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - workload_output: The actual output from the agent
                - workload_trace: The execution spans to use for the evaluation
            evaluation_criteria: The criteria to evaluate

        Returns:
            EvaluationResult: Boolean result indicating if output contains expected value (True/False)
        """
        raw_actual_output = self._get_actual_output(workload_execution)
        raw_expected_output = self._get_expected_output(evaluation_criteria)
        actual_output = str(raw_actual_output)
        expected_output = str(raw_expected_output)

        if not self.evaluator_config.case_sensitive:
            actual_output = actual_output.lower()
            expected_output = expected_output.lower()

        is_contains = expected_output in actual_output

        if self.evaluator_config.negated:
            is_contains = not is_contains

        validated_justification = self.validate_justification(
            {
                "expected": to_json_value(raw_expected_output),
                "actual": to_json_value(raw_actual_output),
            }
        )
        return NumericEvaluationResult(
            score=float(is_contains),
            details=validated_justification,
        )

    def _get_expected_output(
        self, evaluation_criteria: ContainsEvaluationCriteria
    ) -> str:
        """Get the expected output from the evaluation criteria."""
        return evaluation_criteria.search_text
