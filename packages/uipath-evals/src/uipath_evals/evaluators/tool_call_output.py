"""Tool call order evaluator for validating correct sequence of tool calls."""

from ..execution import ToolOutput, WorkloadExecution
from ..results import EvaluationResult, NumericEvaluationResult
from ..scoring.tool_scores import tool_calls_output_score
from ..tool_calls import extract_tool_calls_outputs
from .base import BaseEvaluator
from .models import (
    BaseEvaluationCriteria,
    BaseEvaluatorConfig,
    BaseEvaluatorJustification,
)
from .types import EvaluatorType


class ToolCallOutputEvaluationCriteria(BaseEvaluationCriteria):
    """Evaluation criteria for the tool call order evaluator."""

    # TODO: name field of ToolCall needs to be validated such that it contains only the tools available
    tool_outputs: list[ToolOutput]


class ToolCallOutputEvaluatorConfig(
    BaseEvaluatorConfig[ToolCallOutputEvaluationCriteria]
):
    """Configuration for the tool call count evaluator."""

    name: str = "ToolCallOutputEvaluator"
    strict: bool = False


class ToolCallOutputEvaluatorJustification(BaseEvaluatorJustification):
    """Justification for the tool call output evaluator."""

    explained_tool_calls_outputs: dict[str, str]


class ToolCallOutputEvaluator(
    BaseEvaluator[
        ToolCallOutputEvaluationCriteria,
        ToolCallOutputEvaluatorConfig,
        ToolCallOutputEvaluatorJustification,
    ]
):
    """Evaluator that checks if the tool calls are in the correct order.

    This evaluator returns True if the tool calls are in the correct order, and False otherwise.
    """

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.TOOL_CALL_OUTPUT.value

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: ToolCallOutputEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate if the tool calls are in the correct order.

        Args:
            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - workload_output: The final output of the agent
                - workload_trace: The execution spans to use for the evaluation
            evaluation_criteria: The criteria to evaluate
        Returns:
            EvaluationResult: Boolean result indicating correct tool call order (True/False)
        """
        tool_calls_outputs = extract_tool_calls_outputs(
            workload_execution.workload_trace
        )
        score, justification = tool_calls_output_score(
            tool_calls_outputs,
            evaluation_criteria.tool_outputs,
            self.evaluator_config.strict,
        )
        validated_justification = self.validate_justification(justification)
        return NumericEvaluationResult(
            score=score,
            details=validated_justification,
        )
