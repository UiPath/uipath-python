"""Legacy Faithfulness evaluator for assessing whether workload output claims are grounded in context."""

import json
from typing import Any, Optional

from pydantic import Field

from uipath.platform import UiPath
from uipath.platform.chat import UiPathLlmChatService

from .._execution_context import eval_set_run_id_context
from .._helpers.output_path import resolve_output_path
from .._helpers.renamed_keyword import accepts_old_keyword
from ..models import NumericEvaluationResult
from ..models.models import EvaluationResult, WorkloadExecution
from .attachment_utils import (
    download_attachment_as_string,
    extract_attachment_id,
    is_job_attachment_uri,
)
from .base_legacy_evaluator import (
    BaseLegacyEvaluator,
    LegacyEvaluationCriteria,
    LegacyEvaluatorConfig,
    track_evaluation_metrics,
)
from .legacy_evaluator_utils import (
    serialize_object,
)

# "toolCall" is what uipath-langchain sets on A2A and conversational agent tools.
_EVIDENCE_KINDS = ("RETRIEVER", "TOOL", "TOOL_CALL", "toolCall")


def _is_blank(value: Any) -> bool:
    """Whether the output says nothing. False and 0 are answers."""
    if isinstance(value, dict):
        return all(map(_is_blank, value.values()))
    if isinstance(value, list):
        return all(map(_is_blank, value))
    return value is None or (isinstance(value, str) and not value.strip())


def _no_output() -> NumericEvaluationResult:
    return NumericEvaluationResult(
        score=0.0,
        details="No workload output provided for faithfulness evaluation.",
    )


class LegacyFaithfulnessEvaluatorConfig(LegacyEvaluatorConfig):
    """Configuration for legacy faithfulness evaluators."""

    name: str = "LegacyFaithfulnessEvaluator"
    model: str = ""


class LegacyFaithfulnessEvaluator(
    BaseLegacyEvaluator[LegacyFaithfulnessEvaluatorConfig]
):
    """Legacy evaluator that assesses faithfulness using an LLM.

    This evaluator extracts claims from workload output using a 3-stage pipeline
    (selection, disambiguation, decomposition) and evaluates whether each claim
    is grounded in the available context sources extracted from workload traces.
    The final score is the percentage of claims that are grounded.
    """

    model: str = Field(default="same-as-agent")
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

    def _resolve_target_output(self, output: Any) -> Any:
        key = self.target_output_key
        if isinstance(output, dict) and key in output:
            # Line by line wraps each line under the whole key, dots included.
            output = output[key]
        elif key and key != "*":
            try:
                output = resolve_output_path(output, key)
            except (KeyError, IndexError, TypeError) as error:
                raise ValueError(
                    f"Faithfulness target output key '{key}' is missing from the output"
                ) from error
        if is_job_attachment_uri(output):
            return download_attachment_as_string(extract_attachment_id(output))
        return output

    @accepts_old_keyword
    def _get_actual_output(self, workload_execution: WorkloadExecution) -> Any:
        return self._resolve_target_output(workload_execution.workload_output)

    @track_evaluation_metrics
    async def _evaluate_line_by_line(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        actual = self._get_actual_output(workload_execution)
        if _is_blank(actual):
            return _no_output()
        # The base class resolves the output again, which would download a file twice.
        resolved = workload_execution.model_copy(
            update={"workload_output": {self.target_output_key: actual}}
        )
        # Extra expected lines would each score 0, and the expected answer is not graded.
        return await super()._evaluate_line_by_line(
            resolved,
            evaluation_criteria.model_copy(update={"expected_output": ""}),
        )

    @track_evaluation_metrics
    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate faithfulness of workload output against available context.

        Args:
            workload_execution: The execution details containing workload_trace with spans
            evaluation_criteria: Legacy evaluation criteria containing expected_output

        Returns:
            NumericEvaluationResult with normalized score (0-100) and detailed justification
        """
        # Lazily initialize the LLM on first evaluation call
        if self.llm is None:
            self._initialize_llm()

        # Faithfulness grades the generated claims against retrieved context.
        actual = self._get_actual_output(workload_execution)
        if _is_blank(actual):
            return _no_output()

        # Extract context sources from traces
        context_sources = self._extract_context_sources(
            workload_execution.workload_trace
        )
        if not _is_blank(workload_execution.agent_input):
            context_sources.append(
                {
                    "content": self._serialize_content(workload_execution.agent_input),
                    "source": "Agent Input",
                }
            )

        if not context_sources:
            return NumericEvaluationResult(
                score=0.0,
                details="No context sources found in the workload execution trace.",
            )

        # Stage 1: Extract verifiable claims from workload output
        claims = await self._extract_claims(self._serialize_content(actual))

        if not claims:
            return NumericEvaluationResult(
                score=100.0,
                details="No verifiable claims found in workload output.",
            )

        # Stage 2: Evaluate each claim against context sources
        claim_evaluations = await self._evaluate_claims_against_context(
            claims, context_sources
        )

        # Calculate score
        grounded_claims = [c for c in claim_evaluations if c["is_grounded"]]
        score = (
            (len(grounded_claims) / len(claim_evaluations)) * 100
            if claim_evaluations
            else 0.0
        )
        score = max(0, min(100, score))

        # Build justification
        justification = self._format_justification(score, claim_evaluations)

        return NumericEvaluationResult(
            score=score,
            details=justification,
        )

    def _extract_context_sources(
        self, workload_trace: list[Any]
    ) -> list[dict[str, str]]:
        """Extract context sources from workload execution trace.

        Looks for tool call outputs and context grounding spans that provide context.

        Returns:
            List of context source dicts with 'content' and 'source' keys
        """
        context_sources = []

        for span in workload_trace:
            if not hasattr(span, "attributes") or span.attributes is None:
                continue

            attrs = span.attributes

            # LLM and AGENT spans hold the answer being judged, so they are not evidence.
            tool_name = attrs.get("openinference.span.kind")
            if tool_name not in _EVIDENCE_KINDS:
                continue

            output_value = attrs.get("output.value")
            if not output_value:
                continue

            try:
                output_data = (
                    json.loads(output_value)
                    if isinstance(output_value, str)
                    else output_value
                )
            except ValueError:
                output_data = output_value

            # For RETRIEVER spans, extract individual documents
            if tool_name == "RETRIEVER" and isinstance(output_data, dict):
                for doc in output_data.get("documents") or []:
                    context_sources.append(
                        {
                            "content": self._serialize_content(doc),
                            "source": "Context Grounding",
                        }
                    )
            else:
                context_sources.append(
                    {
                        "content": self._serialize_content(output_data),
                        "source": tool_name,
                    }
                )

        return context_sources

    def _serialize_content(self, content: Any) -> str:
        """Serialize content to string format."""
        return serialize_object(content, sort_keys=False)

    async def _extract_claims(self, workload_output: str) -> list[dict[str, str]]:
        """Extract verifiable claims from workload output using 3-stage pipeline.

        Stages:
        1. Selection: Filter to verifiable sentences
        2. Disambiguation: Resolve internal ambiguities
        3. Decomposition: Extract standalone claims

        Returns:
            List of claim dicts with 'text' and 'original_sentence' keys
        """
        # Stage 1: Selection
        verifiable_sentences = await self._select_verifiable_sentences(workload_output)
        if not verifiable_sentences:
            return []

        # Stage 2: Disambiguation
        disambiguated_sentences = await self._disambiguate_sentences(
            verifiable_sentences, workload_output
        )
        if not disambiguated_sentences:
            return []

        # Stage 3: Decomposition
        claims = await self._decompose_to_claims(
            disambiguated_sentences, workload_output
        )
        return claims

    async def _select_verifiable_sentences(self, workload_output: str) -> list[str]:
        """Stage 1: Filter workload output to verifiable sentences."""
        prompt = f"""You are an expert evaluator identifying verifiable claims.

TASK: Identify sentences in the agent output that contain verifiable, factual claims.
Filter out subjective opinions, instructions, questions, and meta-commentary.

OUTPUT FORMAT: Return a JSON object with a "sentences" field containing an array of strings.
Each string should be a complete sentence from the original output.

<workload_output>
{workload_output}
</workload_output>

Identify and return only the verifiable sentences."""

        response_obj = await self._get_structured_llm_response(
            prompt,
            schema_name="claim_selection",
            schema={
                "type": "object",
                "properties": {
                    "sentences": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of verifiable sentences from agent output",
                    }
                },
                "required": ["sentences"],
            },
        )

        return response_obj.get("sentences", [])

    async def _disambiguate_sentences(
        self, sentences: list[str], full_output: str
    ) -> list[dict[str, str]]:
        """Stage 2: Resolve ambiguities in sentences."""
        if not sentences:
            return []

        sentences_text = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(sentences))

        prompt = f"""You are an expert at disambiguating claims.

TASK: For each sentence, resolve any internal ambiguities using the full agent output as context.
Replace pronouns, references, and implicit information with explicit, standalone versions.

<full_agent_output>
{full_output}
</full_agent_output>

<sentences_to_disambiguate>
{sentences_text}
</sentences_to_disambiguate>

OUTPUT FORMAT: Return a JSON object with a "disambiguated" field containing an array of objects.
Each object must have:
- "original": the original sentence
- "disambiguated": the disambiguated version"""

        response_obj = await self._get_structured_llm_response(
            prompt,
            schema_name="claim_disambiguation",
            schema={
                "type": "object",
                "properties": {
                    "disambiguated": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "original": {"type": "string"},
                                "disambiguated": {"type": "string"},
                            },
                            "required": ["original", "disambiguated"],
                        },
                        "description": "List of disambiguated sentences",
                    }
                },
                "required": ["disambiguated"],
            },
        )

        return response_obj.get("disambiguated", [])

    async def _decompose_to_claims(
        self, disambiguated: list[dict[str, str]], full_output: str
    ) -> list[dict[str, str]]:
        """Stage 3: Decompose sentences into standalone verifiable claims."""
        if not disambiguated:
            return []

        sentences_text = "\n".join(
            f"{i + 1}. {item.get('disambiguated', '')}"
            for i, item in enumerate(disambiguated)
        )

        prompt = f"""You are an expert at claim decomposition.

TASK: Break down each sentence into standalone, atomic claims that can be independently verified.
Each claim should be self-contained and not depend on other claims for context.

<sentences>
{sentences_text}
</sentences>

<full_context>
{full_output}
</full_context>

OUTPUT FORMAT: Return a JSON object with a "claims" field containing an array of objects.
Each object must have:
- "claim": the standalone claim
- "original_sentence": which sentence it came from (number)"""

        response_obj = await self._get_structured_llm_response(
            prompt,
            schema_name="claim_decomposition",
            schema={
                "type": "object",
                "properties": {
                    "claims": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "claim": {"type": "string"},
                                "original_sentence": {"type": "string"},
                            },
                            "required": ["claim", "original_sentence"],
                        },
                        "description": "List of decomposed claims",
                    }
                },
                "required": ["claims"],
            },
        )

        claims_data = response_obj.get("claims", [])
        return [
            {
                "text": c.get("claim", ""),
                "original_sentence": c.get("original_sentence", ""),
            }
            for c in claims_data
            if c.get("claim", "").strip()
        ]

    async def _evaluate_claims_against_context(
        self,
        claims: list[dict[str, str]],
        context_sources: list[dict[str, str]],
    ) -> list[dict[str, Any]]:
        """Evaluate each claim against context sources.

        Returns:
            List of claim evaluations with grounding status and source attribution
        """
        claim_evaluations = []

        for claim in claims:
            claim_text = claim.get("text", "")
            if not claim_text.strip():
                continue

            supporting_sources = []
            contradicting_sources = []

            # Evaluate claim against each context source
            for source in context_sources:
                source_content = source.get("content", "")
                source_name = source.get("source", "Unknown")

                stance = await self._evaluate_claim_stance(claim_text, source_content)

                if stance == "SUPPORTS":
                    supporting_sources.append(source_name)
                elif stance == "CONTRADICTS":
                    contradicting_sources.append(source_name)

            # A claim is grounded if it has supporting sources and no contradicting ones
            is_grounded = (
                len(supporting_sources) > 0 and len(contradicting_sources) == 0
            )

            claim_evaluations.append(
                {
                    "claim": claim_text,
                    "original_sentence": claim.get("original_sentence", ""),
                    "is_grounded": is_grounded,
                    "supporting_sources": supporting_sources,
                    "contradicting_sources": contradicting_sources,
                }
            )

        return claim_evaluations

    async def _evaluate_claim_stance(self, claim: str, context: str) -> str:
        """Evaluate whether a context source supports, contradicts, or is irrelevant to a claim.

        Returns:
            One of: "SUPPORTS", "CONTRADICTS", "IRRELEVANT"
        """
        prompt = f"""You are an expert evaluator assessing the relationship between claims and sources.

TASK: Determine if the source supports, contradicts, or is irrelevant to the claim.

DEFINITION:
- SUPPORTS: The source provides evidence that makes the claim more likely to be true
- CONTRADICTS: The source provides evidence that makes the claim false or less likely
- IRRELEVANT: The source does not address the claim at all

<claim>
{claim}
</claim>

<source>
{context}
</source>

OUTPUT FORMAT: Return a JSON object with a "stance" field.
The stance must be exactly one of: "SUPPORTS", "CONTRADICTS", or "IRRELEVANT"."""

        response_obj = await self._get_structured_llm_response(
            prompt,
            schema_name="claim_stance_evaluation",
            schema={
                "type": "object",
                "properties": {
                    "stance": {
                        "type": "string",
                        "enum": ["SUPPORTS", "CONTRADICTS", "IRRELEVANT"],
                        "description": "Stance of the source relative to the claim",
                    }
                },
                "required": ["stance"],
            },
        )

        stance = response_obj.get("stance", "IRRELEVANT").upper()
        if stance not in ["SUPPORTS", "CONTRADICTS", "IRRELEVANT"]:
            stance = "IRRELEVANT"

        return stance

    def _format_justification(
        self, score: float, claim_evaluations: list[dict[str, Any]]
    ) -> str:
        """Format detailed justification with claim breakdown."""
        grounded_claims = [c for c in claim_evaluations if c["is_grounded"]]
        ungrounded_claims = [c for c in claim_evaluations if not c["is_grounded"]]

        justification = (
            f"Overall Faithfulness: {score:.1f}/100 "
            f"({len(grounded_claims)}/{len(claim_evaluations)} claims grounded).\n"
        )

        if claim_evaluations:
            justification += "---\n"

            if grounded_claims:
                justification += "\n✓ GROUNDED CLAIMS:\n\n"
                for i, eval_item in enumerate(grounded_claims, 1):
                    justification += f'{i}. "{eval_item["claim"]}"\n'
                    if eval_item["supporting_sources"]:
                        sources_str = ", ".join(eval_item["supporting_sources"])
                        justification += f"   Supporting Sources: {sources_str}\n"
                    justification += "\n"

            if ungrounded_claims:
                justification += "\n✗ UNGROUNDED CLAIMS:\n\n"
                for i, eval_item in enumerate(ungrounded_claims, 1):
                    justification += f'{i}. "{eval_item["claim"]}"\n'
                    if eval_item["contradicting_sources"]:
                        sources_str = ", ".join(eval_item["contradicting_sources"])
                        justification += f"   Contradicting Sources: {sources_str}\n"
                    if (
                        not eval_item["supporting_sources"]
                        and not eval_item["contradicting_sources"]
                    ):
                        justification += "   No supporting sources found in context.\n"
                    justification += "\n"

        return justification.rstrip()

    async def _get_structured_llm_response(
        self,
        evaluation_prompt: str,
        schema_name: str,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        """Get structured LLM response using function calling."""
        from uipath.platform.chat.llm_gateway import (
            RequiredToolChoice,
            ToolDefinition,
            ToolFunctionDefinition,
            ToolParametersDefinition,
        )

        model = self.model

        # Create a dynamic tool definition based on the schema
        tool = ToolDefinition(
            type="function",
            function=ToolFunctionDefinition(
                name=schema_name,
                description=f"Submit the structured response for {schema_name}",
                parameters=ToolParametersDefinition(
                    type=schema.get("type", "object"),
                    properties=schema.get("properties", {}),
                    required=schema.get("required", []),
                ),
            ),
        )

        tool_choice = RequiredToolChoice()

        # Prepare the request with function calling
        request_data = {
            "model": model,
            "messages": [
                {"role": "system", "content": "Faithfulness Evaluation"},
                {"role": "user", "content": evaluation_prompt},
            ],
            "tools": [tool],
            "tool_choice": tool_choice,
        }

        assert self.llm, "LLM should be initialized before calling this method."
        response = await self.llm.chat_completions(**request_data)

        # Extract from tool call
        if (
            response.choices
            and response.choices[0].message.tool_calls
            and len(response.choices[0].message.tool_calls) > 0
        ):
            tool_call = response.choices[0].message.tool_calls[0]
            return tool_call.arguments

        # Fallback to empty dict if no tool calls
        return {}
