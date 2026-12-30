"""LLM judge output evaluators for evaluating workload outputs."""

import logging
from typing import Any, TypeVar

from pydantic import BaseModel, Field

from ..models import EvaluationResult, EvaluatorType, LLMResponse, WorkloadExecution
from ..models.llm_judge_types import (
    LLMJudgeOutputSchema,
    LLMJudgePromptTemplates,
    LLMJudgeStrictJSONSimilarityOutputSchema,
)
from ._judge_retry import score_unless_penalty
from .llm_as_judge_evaluator import (
    BaseLLMJudgeEvaluatorConfig,
    LLMJudgeJustification,
    LLMJudgeMixin,
)
from .output_evaluator import (
    OutputEvaluationCriteria,
    OutputEvaluator,
    OutputEvaluatorConfig,
)

logger = logging.getLogger(__name__)


class BaseLLMJudgeOutputCriteriaEvaluatorConfig(
    OutputEvaluatorConfig[OutputEvaluationCriteria],
    BaseLLMJudgeEvaluatorConfig[OutputEvaluationCriteria],
):
    """Base configuration for LLM judge output criteria evaluators."""

    pass


class LLMJudgeOutputEvaluatorConfig(BaseLLMJudgeOutputCriteriaEvaluatorConfig):
    """Configuration for the LLM judge output evaluator."""

    name: str = "LLMJudgeOutputEvaluator"
    prompt: str = LLMJudgePromptTemplates.LLM_JUDGE_DEFAULT_USER_PROMPT


class LLMJudgeStrictJSONSimilarityOutputEvaluatorConfig(LLMJudgeOutputEvaluatorConfig):
    """Configuration for the LLM judge strict JSON similarity output evaluator."""

    name: str = "LLMJudgeStrictJSONSimilarityOutputEvaluator"
    prompt: str = (
        LLMJudgePromptTemplates.LLM_JUDGE_STRICT_JSON_SIMILARITY_DEFAULT_USER_PROMPT
    )


OC = TypeVar("OC", bound=LLMJudgeOutputEvaluatorConfig)


# NOTE: This evaluator is only used in coded evaluators
class BaseLLMOutputEvaluator(
    OutputEvaluator[OutputEvaluationCriteria, OC, LLMJudgeJustification],
    LLMJudgeMixin[OutputEvaluationCriteria, OC],
):
    """Base class for LLM judge output evaluators that contains all shared functionality.

    This class encapsulates the common evaluation logic for output-based LLM evaluators,
    combining OutputEvaluator (for output extraction) with LLMJudgeMixin (for LLM functionality).
    """

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.LLM_JUDGE_OUTPUT.value

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: OutputEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate using an LLM as a judge."""
        # Explicitly delegate to LLMJudgeMixin's evaluate method to override BaseEvaluator
        return await LLMJudgeMixin.evaluate(
            self, workload_execution, evaluation_criteria
        )


class LLMJudgeOutputEvaluator(BaseLLMOutputEvaluator[LLMJudgeOutputEvaluatorConfig]):
    """Evaluator that uses an LLM to judge the quality of workload output.

    Inherits all functionality from BaseLLMOutputEvaluator but uses the standard
    system prompt and output schema for general output evaluation.
    """

    system_prompt: str = LLMJudgePromptTemplates.LLM_JUDGE_SYSTEM_PROMPT
    output_schema: type[BaseModel] = Field(default=LLMJudgeOutputSchema, exclude=True)

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.LLM_JUDGE_OUTPUT_SEMANTIC_SIMILARITY.value


class LLMJudgeStrictJSONSimilarityOutputEvaluator(
    BaseLLMOutputEvaluator[LLMJudgeStrictJSONSimilarityOutputEvaluatorConfig]
):
    """Evaluator that uses an LLM to judge the quality of workload output with strict JSON similarity.

    Inherits all functionality from BaseLLMOutputEvaluator but uses a different system prompt
    and output schema specific to strict JSON similarity evaluation.
    """

    system_prompt: str = (
        LLMJudgePromptTemplates.LLM_JUDGE_STRICT_JSON_SIMILARITY_SYSTEM_PROMPT
    )
    output_schema: type[BaseModel] = Field(
        default=LLMJudgeStrictJSONSimilarityOutputSchema, exclude=True
    )

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.LLM_JUDGE_OUTPUT_STRICT_JSON_SIMILARITY.value

    def _extract_tool_call_response(self, response: Any, model: str) -> LLMResponse:
        """Extract the answer, with the final score when the judge sent the penalty."""
        answer = super()._extract_tool_call_response(response, model)
        score = score_unless_penalty(answer.score, answer.justification)
        if score != answer.score:
            logger.warning(
                f"Judge {model} sent its penalty {answer.score} as the score, "
                f"using its final score {score}"
            )
        return LLMResponse(score=score, justification=answer.justification)
