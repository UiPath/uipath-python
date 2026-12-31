"""The evaluator of the tool call count."""

from ..execution import WorkloadExecution
from ..results import EvaluationResult, NumericEvaluationResult
from ..scoring.tool_match import (
    count_tool_calls_by_name,
    count_tool_calls_by_name_and_id,
)
from ..scoring.tool_scores import tool_calls_count_score
from ..tool_calls import extract_tool_calls
from .base import BaseEvaluator
from .models import (
    BaseEvaluationCriteria,
    BaseEvaluatorConfig,
    BaseEvaluatorJustification,
)
from .types import EvaluatorType


class ToolCallCountEvaluationCriteria(BaseEvaluationCriteria):
    """Evaluation criteria for the tool call count evaluator."""

    # TODO: str field needs to be validated against some criteria that allows ">x", "<x", ">=x", "<=x", "x"
    tool_calls_count: dict[str, tuple[str, int]]


class ToolCallCountEvaluatorConfig(
    BaseEvaluatorConfig[ToolCallCountEvaluationCriteria]
):
    """Configuration for the tool call count evaluator."""

    name: str = "ToolCallCountEvaluator"
    strict: bool = False


class ToolCallCountEvaluatorJustification(BaseEvaluatorJustification):
    """Justification for the tool call count evaluator."""

    explained_tool_calls_count: dict[str, str]


class ToolCallCountEvaluator(
    BaseEvaluator[
        ToolCallCountEvaluationCriteria,
        ToolCallCountEvaluatorConfig,
        ToolCallCountEvaluatorJustification,
    ]
):
    """Compares the count of the tool calls with the expected count."""

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.TOOL_CALL_COUNT.value

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: ToolCallCountEvaluationCriteria,
    ) -> EvaluationResult:
        """Score the tool call count.

        Args:
            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - workload_output: The final output of the agent
                - workload_trace: The execution spans to use for the evaluation
            evaluation_criteria: The criteria to evaluate
        Returns:
            EvaluationResult: The score, from 0 to 1, with its justification
        """
        tool_calls = extract_tool_calls(
            workload_execution.workload_trace, include_args=False
        )
        score, justification = tool_calls_count_score(
            count_tool_calls_by_name_and_id(tool_calls),
            evaluation_criteria.tool_calls_count,
            self.evaluator_config.strict,
            counts_by_name=count_tool_calls_by_name(tool_calls),
        )
        validated_justification = self.validate_justification(justification)
        return NumericEvaluationResult(
            score=score,
            details=validated_justification,
        )
