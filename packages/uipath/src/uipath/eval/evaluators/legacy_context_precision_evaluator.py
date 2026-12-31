"""Legacy Context Precision evaluator for assessing the relevance of context chunks to queries."""

import math
from collections.abc import Callable
from typing import Any, Optional

from pydantic import Field

from uipath.platform import UiPath
from uipath.platform.chat import UiPathLlmChatService

from .._execution_context import eval_set_run_id_context
from ..models import NumericEvaluationResult
from ..models.models import (
    EvaluationResult,
    UiPathEvaluationError,
    UiPathEvaluationErrorCategory,
    WorkloadExecution,
)
from ._judge_reply import Reply, ask_for_reply, inside_tags, is_list_of, line_error_or
from ._retrievals import (
    distinct_retrievals,
    has_search_without_documents,
    require_retrieved_content,
)
from .base_legacy_evaluator import (
    BaseLegacyEvaluator,
    LegacyEvaluationCriteria,
    LegacyEvaluatorConfig,
    track_evaluation_metrics,
)
from .legacy_evaluator_utils import serialize_object


class LegacyContextPrecisionEvaluatorConfig(LegacyEvaluatorConfig):
    """Configuration for legacy context precision evaluators."""

    name: str = "LegacyContextPrecisionEvaluator"
    model: str = ""


PROMPT = """You are an expert evaluator assessing the relevance of context chunks to a given query.

TASK: Evaluate how relevant each provided context chunk is to answering the query.
Your scoring should be deterministic - the same chunk-query pair should always receive the same score.

EVALUATION CRITERIA:
Score each chunk using the HIGHEST applicable range (if multiple apply, use the highest):

- HIGHLY RELEVANT (80-100) - Directly answers or addresses the query:
  * 95-100: Contains the exact, complete answer to the query
  * 85-94: Directly addresses the query with comprehensive information (but not the complete answer)
  * 80-84: Provides a direct but partial answer to the query

- MODERATELY RELEVANT (50-79) - Provides useful supporting information:
  * 70-79: Contains substantial supporting information that helps understand the topic
  * 60-69: Provides relevant context or background information
  * 50-59: Has some connection to the query but limited usefulness

- SLIGHTLY RELEVANT (20-49) - Contains tangentially related information:
  * 35-49: Mentions related concepts, terms, or entities from the query
  * 20-34: Very indirect connection to the query topic

- NOT RELEVANT (0-19) - Has no meaningful connection to the query:
  * 10-19: Contains some keywords from the query but no meaningful connection
  * 0-9: Completely unrelated to the query or empty/malformed content

IMPORTANT INSTRUCTIONS:
1. Evaluate EACH chunk independently - do not let one chunk influence another's score
2. Base relevance ONLY on how well the chunk helps answer the specific query
3. Consider semantic meaning, not just keyword matches
4. If a chunk is empty or malformed, assign a score of 0
5. Scores must be integers between 0 and 100 inclusive
6. Be consistent: similar content should receive similar scores
7. Use the specific sub-ranges above to guide precise scoring
8. HIERARCHY RULE: If a chunk meets criteria for multiple ranges, always assign the HIGHEST applicable score

OUTPUT FORMAT:
You MUST respond using the provided tool with a JSON object containing:
- A "relevancies" field that is an array
- Each array element must be an object with "relevancy_score" (integer 0-100)
- The array must have the same number of elements as context chunks provided
- Order matters: the first score corresponds to the first chunk, etc.

EXAMPLE STRUCTURE (do not copy values, this is just format):
{
  "relevancies": [
    {"relevancy_score": 85},
    {"relevancy_score": 45},
    {"relevancy_score": 0}
  ]
}

<query>
{{Query}}
</query>

<context_chunks>
{{Chunks}}
</context_chunks>

Evaluate each chunk's relevance to the query and respond with the structured output."""


_TAGS = ("chunk", "context_chunks", "query")


def _is_score(item: Any) -> bool:
    try:
        # Above 100 is fine, the average is limited to 100.
        return 0 <= float(item["relevancy_score"]) < math.inf
    except (KeyError, TypeError, ValueError):
        return False


class LegacyContextPrecisionEvaluator(
    BaseLegacyEvaluator[LegacyContextPrecisionEvaluatorConfig]
):
    """Legacy evaluator that assesses context precision using an LLM.

    This evaluator extracts context grounding spans from workload execution traces
    and uses an LLM to score the relevance of each chunk to its corresponding query.
    The final score is the mean of all chunk relevancy scores (normalized to 0-1).
    """

    model: str = Field(default="same-as-agent")
    query_placeholder: str = "{{Query}}"
    chunks_placeholder: str = "{{Chunks}}"
    llm: Optional[UiPathLlmChatService] = None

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

    @track_evaluation_metrics
    async def _evaluate_line_by_line(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        return line_error_or(
            await super()._evaluate_line_by_line(
                workload_execution, evaluation_criteria
            )
        )

    @track_evaluation_metrics
    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate context precision from workload execution traces.

        Args:
            workload_execution: The execution details containing workload_trace with spans
            evaluation_criteria: Legacy evaluation criteria (unused for context precision)

        Returns:
            NumericEvaluationResult with normalized score (0-1) and detailed justification
        """
        # Lazily initialize the LLM on first evaluation call
        if self.llm is None:
            self._initialize_llm()

        require_retrieved_content(workload_execution.workload_trace)

        # Extract context grounding spans from the trace
        context_groundings = self._extract_context_groundings(
            workload_execution.workload_trace
        )

        if not context_groundings:
            if has_search_without_documents(workload_execution.workload_trace):
                raise UiPathEvaluationError(
                    code="NO_DOCUMENTS_TO_RANK",
                    title="The search returned no documents to rank",
                    detail="DeepRAG and batch transform return an answer or a file, "
                    "and Context Precision scores the documents of a search.",
                    category=UiPathEvaluationErrorCategory.USER,
                )
            return NumericEvaluationResult(
                score=0.0,
                details="No context grounding tool calls found in the workload execution trace.",
            )

        if not all(grounding["query"].strip() for grounding in context_groundings):
            raise UiPathEvaluationError(
                code="RETRIEVAL_QUERY_MISSING",
                title="The search query is missing from the trace",
                detail="A search in the trace has documents but no query, "
                "so their relevance can't be scored.",
                category=UiPathEvaluationErrorCategory.SYSTEM,
            )

        # Evaluate each context grounding call
        all_scores = []
        evaluation_details = []

        for idx, grounding in enumerate(context_groundings, 1):
            query = grounding["query"]
            scores = await self._evaluate_context_grounding(query, grounding["chunks"])
            mean_score = min(100.0, sum(scores) / len(scores))
            all_scores.append(mean_score)

            # Format score summaries for this grounding
            score_summaries = [f"Relevancy: {s:g}/100" for s in scores]
            evaluation_details.append(
                f'{idx}. Query: "{query}"\n'
                f"\tAvg. Score: {mean_score:.1f}/100 ({len(scores)} chunks). "
                f"Chunk Relevancies: [{', '.join(score_summaries)}]."
            )

        # Calculate overall mean score (0-100 range)
        overall_mean = sum(all_scores) / len(all_scores)
        overall_mean = max(0, min(100, overall_mean))

        # Build justification
        justification = f"Overall Context Precision: {overall_mean:.1f}/100 ({len(context_groundings)} Context Tool Call(s) evaluated).\n"
        if evaluation_details:
            justification += "---\nPer-Context Tool Call Details:\n\n"
            justification += "\n\n".join(evaluation_details)

        return NumericEvaluationResult(
            score=overall_mean,
            details=justification,
        )

    def _extract_context_groundings(
        self, workload_trace: list[Any]
    ) -> list[dict[str, Any]]:
        """Extract the query and chunks of each retrieval in the trace."""
        return [
            {"query": query, "chunks": self._normalize_chunks(chunks)}
            for query, chunks in distinct_retrievals(
                getattr(span, "attributes", None) or {} for span in workload_trace
            )
        ]

    def _normalize_chunks(self, results: Any) -> list[str]:
        """Normalize various chunk representations to a list of strings."""
        if isinstance(results, list):
            return [self._serialize_chunk(chunk) for chunk in results]
        elif isinstance(results, dict):
            # Handle dict representations of chunks
            return [self._serialize_chunk(results)]
        elif isinstance(results, str):
            return [results]
        else:
            return [str(results)]

    def _serialize_chunk(self, chunk: Any) -> str:
        """Serialize a single chunk to string format."""
        return serialize_object(chunk, sort_keys=True)

    async def _evaluate_context_grounding(
        self, query: str, chunks: list[str]
    ) -> list[float]:
        """Evaluate the relevance of chunks to a query using the LLM.

        Args:
            query: The query string
            chunks: List of context chunks to evaluate

        Returns:
            List of relevancy scores for each chunk
        """
        # Create evaluation prompt
        # Tagged, so a chunk with several lines still counts as one.
        chunks_text = "\n".join(
            f'<chunk number="{number}">\n{inside_tags(chunk, *_TAGS)}\n</chunk>'
            for number, chunk in enumerate(chunks, 1)
        )
        # Split first, so a placeholder typed in the query is not filled.
        before, after = PROMPT.split(self.chunks_placeholder)
        before = before.replace(self.query_placeholder, inside_tags(query, *_TAGS))
        prompt = before + chunks_text + after

        def one_score_per_chunk(reply: Reply) -> bool:
            relevancies = reply["relevancies"]
            return is_list_of(relevancies, _is_score) and len(relevancies) == len(
                chunks
            )

        reply = await self._get_structured_llm_response(prompt, one_score_per_chunk)
        return [float(item["relevancy_score"]) for item in reply["relevancies"]]

    async def _get_structured_llm_response(
        self, evaluation_prompt: str, valid: Callable[[Reply], bool]
    ) -> Reply:
        """Get a complete structured LLM response using function calling."""
        from uipath.platform.chat.llm_gateway import RequiredToolChoice

        model = self.model

        # A dict keeps "items"; ToolDefinition drops it and Gemini rejects the request.
        tool = {
            "name": "submit_context_precision_evaluation",
            "description": "Submit relevancy scores for context chunks",
            "parameters": {
                "type": "object",
                "properties": {
                    "relevancies": {
                        "type": "array",
                        "description": "List of relevancy scores for each context chunk",
                        "items": {
                            "type": "object",
                            "properties": {
                                "relevancy_score": {
                                    "type": "number",
                                    "description": "Relevancy score for the chunk (0-100).",
                                }
                            },
                            "required": ["relevancy_score"],
                        },
                    }
                },
                "required": ["relevancies"],
            },
        }

        tool_choice = RequiredToolChoice()

        # Prepare the request with function calling
        request_data = {
            "model": model,
            "messages": [
                {"role": "system", "content": "Context Precision Evaluation"},
                {"role": "user", "content": evaluation_prompt},
            ],
            "tools": [tool],
            "tool_choice": tool_choice,
        }

        assert self.llm, "LLM should be initialized before calling this method."
        return await ask_for_reply(self.llm, request_data, valid)
