"""Trajectory evaluator for analyzing execution paths and decision sequences."""

import logging
from typing import Any, Optional

from opentelemetry.sdk.trace import ReadableSpan
from pydantic import Field, field_validator
from uipath_evals.scoring.number_text import with_plain_numbers

from uipath.platform import UiPath
from uipath.platform.chat import UiPathLlmChatService
from uipath.platform.chat.llm_gateway import RequiredToolChoice

from .._execution_context import eval_set_run_id_context
from .._helpers.evaluators_helpers import trace_to_str
from .._helpers.helpers import is_empty_value
from ..models import EvaluationResult
from ..models.models import (
    LLMResponse,
    NumericEvaluationResult,
    UiPathEvaluationError,
    UiPathEvaluationErrorCategory,
    WorkloadExecution,
)
from ._prompt_placeholders import as_prompt_json, fill_placeholders
from .base_legacy_evaluator import (
    BaseLegacyEvaluator,
    LegacyEvaluationCriteria,
    LegacyEvaluatorConfig,
)
from .legacy_llm_helpers import ask_judge, create_evaluation_tool

logger = logging.getLogger(__name__)


class LegacyTrajectoryEvaluatorConfig(LegacyEvaluatorConfig):
    """Configuration for legacy trajectory evaluators."""

    name: str = "LegacyTrajectoryEvaluator"


class LegacyTrajectoryEvaluator(BaseLegacyEvaluator[LegacyTrajectoryEvaluatorConfig]):
    """Legacy evaluator that analyzes the trajectory/path taken to reach outputs."""

    prompt: str
    model: str = Field(default="same-as-agent")
    expected_agent_behavior_placeholder: str = "{{ExpectedAgentBehavior}}"
    agent_run_history_placeholder: str = "{{AgentRunHistory}}"
    user_input_placeholder: str = "{{UserOrSyntheticInput}}"
    simulation_instructions_placeholder: str = "{{SimulationInstructions}}"
    actual_output_placeholder: str = "{{ActualOutput}}"
    expected_output_placeholder: str = "{{ExpectedOutput}}"
    llm: Optional[UiPathLlmChatService] = None

    @field_validator("prompt")
    @classmethod
    def validate_prompt_placeholder(cls, v: str) -> str:
        """Validate that prompt contains required placeholders."""
        if "{{ExpectedAgentBehavior}}" not in v or "{{AgentRunHistory}}" not in v:
            raise ValueError(
                "Prompt must contain {ExpectedAgentBehavior} and {{AgentRunHistory}} placeholders"
            )
        return v

    def model_post_init(self, __context: Any):
        """Initialize the evaluator after model creation."""
        super().model_post_init(__context)

    def _initialize_llm(self):
        """Initialize the LLM used for evaluation."""
        uipath = UiPath()
        self.llm = UiPathLlmChatService(
            uipath._config,
            uipath._execution_context,
            requesting_product="agentsplayground",
            requesting_feature="agents-evaluations",
            agenthub_config="agentsevals",
            action_id=eval_set_run_id_context.get(),
        )

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate using trajectory analysis.

        Analyzes the execution path and decision sequence taken by the agent.

        Args:
            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - actual_output: The actual output from the agent
                - workload_trace: The execution spans to use for the evaluation
                - expected_agent_behavior: The expected agent behavior
                - simulation_instructions: The simulation instructions for the agent
            evaluation_criteria: The criteria to evaluate
        Returns:
            EvaluationResult: Score based on trajectory analysis

        Raises:
            NotImplementedError: This evaluator is not yet implemented
        """
        # Lazily initialize the LLM on first evaluation call
        if self.llm is None:
            self._initialize_llm()

        evaluation_prompt = self._create_evaluation_prompt(
            expected_agent_behavior=workload_execution.expected_agent_behavior,
            agent_run_history=workload_execution.workload_trace,
            workload_output=workload_execution.workload_output,
            agent_input=workload_execution.agent_input,
            simulation_instructions=workload_execution.simulation_instructions,
            expected_output=evaluation_criteria.expected_output,
        )
        llm_response = await self._get_llm_response(evaluation_prompt)

        return NumericEvaluationResult(
            score=llm_response.score,
            details=llm_response.justification,
        )

    def _create_evaluation_prompt(
        self,
        expected_agent_behavior: Any,
        agent_run_history: Any,
        workload_output: dict[str, Any] | str | None = None,
        agent_input: dict[str, Any] | None = None,
        simulation_instructions: str = "",
        expected_output: Any = None,
    ) -> str:
        """Create the evaluation prompt for the LLM."""
        # Validate that expected agent behavior is not empty
        if is_empty_value(expected_agent_behavior):
            logger.error(
                "❌ EMPTY_EXPECTED_AGENT_BEHAVIOR: Expected agent behavior is empty or contains only empty values. "
                f"Received: {repr(expected_agent_behavior)}"
            )
            raise UiPathEvaluationError(
                code="EMPTY_EXPECTED_AGENT_BEHAVIOR",
                title="Expected agent behavior cannot be empty",
                detail="The evaluation criteria must contain a non-empty expected agent behavior.",
                category=UiPathEvaluationErrorCategory.USER,
            )

        # Trim extra properties from the spans (such as timestamps which are not relevant to the eval)
        is_span_trace = isinstance(agent_run_history, list) and (
            not agent_run_history or isinstance(agent_run_history[0], ReadableSpan)
        )
        # A run with no tool spans still has an output to grade, so an empty
        # trace goes through trace_to_str whenever there is one to append.
        if is_span_trace and (agent_run_history or workload_output is not None):
            agent_run_history = trace_to_str(agent_run_history, workload_output)
        else:
            agent_run_history = str(agent_run_history)

        return fill_placeholders(
            self.prompt,
            {
                self.user_input_placeholder: as_prompt_json(agent_input),
                self.simulation_instructions_placeholder: simulation_instructions,
                self.expected_agent_behavior_placeholder: str(expected_agent_behavior),
                self.agent_run_history_placeholder: agent_run_history,
                self.actual_output_placeholder: as_prompt_json(
                    with_plain_numbers(workload_output)
                ),
                self.expected_output_placeholder: as_prompt_json(
                    with_plain_numbers(expected_output)
                ),
            },
        )

    async def _get_llm_response(self, evaluation_prompt: str) -> LLMResponse:
        """Get response from the LLM using universal function calling.

        Args:
            evaluation_prompt: The formatted prompt to send to the LLM

        Returns:
            LLMResponse with score and justification
        """
        assert self.llm, "LLM should be initialized before calling this method."

        model = self.model

        # Create evaluation tool for function calling (works across all models)
        evaluation_tool = create_evaluation_tool()
        tool_choice = RequiredToolChoice()

        # Prepare the request with function calling
        request_data = {
            "model": model,
            "messages": [{"role": "user", "content": evaluation_prompt}],
            "tools": [evaluation_tool],
            "tool_choice": tool_choice,
        }

        return await ask_judge(self.llm, request_data)
