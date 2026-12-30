"""Legacy Faithfulness evaluator for assessing whether workload output claims are grounded in context."""

import asyncio
import json
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, Optional

from pydantic import Field
from uipath_evals.scoring.output_path import resolve_output_path

from uipath.platform import UiPath
from uipath.platform.chat import UiPathLlmChatService

from .._execution_context import eval_set_run_id_context
from .._helpers.renamed_keyword import accepts_old_keyword
from ..models import NumericEvaluationResult
from ..models.models import EvaluationResult, WorkloadExecution
from ._answer_statements import (
    SHORT_ANSWER_CHARS,
    STATEMENTS_SCHEMA,
    statements_prompt,
)
from ._judge_reply import (
    Reply,
    ask_for_reply,
    by_number,
    inside_tags,
    is_list_of,
    is_text,
    line_error_or,
)
from ._retrievals import (
    distinct_retrievals,
    require_retrieved_content,
    retrieval,
    stored_answer,
)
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
_TOOL_KINDS = ("TOOL", "TOOL_CALL", "toolCall")
# The toolType of a search, by name or by the number the C# runtime gives it.
_SEARCH_TYPES = ("context", "contextgrounding", "3")
# Judge calls at the same time for one row.
_PARALLEL_CALLS = 8
_STANCES = ("SUPPORTS", "CONTRADICTS", "IRRELEVANT")


def _evidence_output(attributes: Mapping[str, Any]) -> tuple[str, Any]:
    """The label and output of a tool span; LLM and AGENT spans hold the judged answer."""
    if answer := stored_answer(attributes):
        return "Context Grounding", answer
    kind = attributes.get("openinference.span.kind")
    if kind == "RETRIEVER" or kind in _TOOL_KINDS:
        output = attributes.get("output.value")
    elif attributes.get("type") == "toolCall":
        # Null for a search, whose documents are on the retrieval span.
        kind, output = "toolCall", attributes.get("result")
        if output is None:
            output = attributes.get("output")
    else:
        return "", None
    try:
        output = json.loads(output) if isinstance(output, str) else output
    except ValueError:
        pass
    # A structured retriever output is read as documents, not as one block.
    if kind == "RETRIEVER" and (isinstance(output, dict) or retrieval(attributes)):
        return kind, None
    return kind, output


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
        return line_error_or(
            await super()._evaluate_line_by_line(
                resolved,
                evaluation_criteria.model_copy(update={"expected_output": ""}),
            )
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

        require_retrieved_content(workload_execution.workload_trace)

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

        # Stage 1: Extract verifiable claims from workload output
        claims = await self._extract_claims(
            self._serialize_content(actual),
            self._serialize_content(workload_execution.agent_input),
        )

        if not claims:
            return NumericEvaluationResult(
                score=100.0,
                details="No verifiable claims found in workload output.",
            )

        if not context_sources:
            return NumericEvaluationResult(
                score=0.0,
                details="No context sources found in the workload execution trace.",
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
        """Extract the retrieved documents and tool results the answer can rely on."""
        spans = [getattr(span, "attributes", None) or {} for span in workload_trace]
        context_sources = [
            {"content": self._serialize_content(chunk), "source": "Context Grounding"}
            for _, chunks in distinct_retrievals(spans)
            for chunk in chunks
        ]
        chunks_read = {source["content"] for source in context_sources}
        calls: Counter[str] = Counter()
        for attrs in spans:
            source, output = _evidence_output(attrs)
            name = attrs.get("toolName") or attrs.get("tool.name")
            if name and attrs.get("type") == "toolCall":
                calls[name] += 1
                name = f"{name} [{calls[name]}]"
            if name and source != "Context Grounding":
                source = name
            if self._repeats(output, chunks_read):
                continue
            is_search = str(attrs.get("toolType")).lower() in _SEARCH_TYPES
            for item in output if is_search and isinstance(output, list) else [output]:
                if item not in (None, ""):
                    context_sources.append(
                        {"content": self._serialize_content(item), "source": source}
                    )
        # A search and the tool call around it can hold the same answer.
        return list({source["content"]: source for source in context_sources}.values())

    def _repeats(self, output: Any, chunks_read: set[str]) -> bool:
        """Whether a tool output holds only documents that were already read as chunks."""
        if not isinstance(output, dict) or list(output) != ["documents"]:
            return False
        documents = output["documents"]
        if not isinstance(documents, list) or not documents:
            return False
        return all(self._serialize_content(item) in chunks_read for item in documents)

    def _serialize_content(self, content: Any) -> str:
        """Serialize content to string format."""
        return serialize_object(content, sort_keys=False)

    async def _extract_claims(
        self, workload_output: str, question: str
    ) -> list[dict[str, str]]:
        """Extract verifiable claims from workload output using 3-stage pipeline.

        A short answer is restated as claims about the question instead.

        Stages:
        1. Selection: Filter to verifiable sentences
        2. Disambiguation: Resolve internal ambiguities
        3. Decomposition: Extract standalone claims

        Returns:
            List of claim dicts with 'text' and 'original_sentence' keys
        """
        if len(workload_output) <= SHORT_ANSWER_CHARS:
            return await self._state_answer(workload_output, question)

        # Stage 1: Selection
        verifiable_sentences = await self._select_verifiable_sentences(workload_output)
        if not verifiable_sentences:
            return []

        # Stage 2: Disambiguation
        disambiguated_sentences = await self._disambiguate_sentences(
            verifiable_sentences, workload_output
        )
        # Stage 3: Decomposition
        claims = await self._decompose_to_claims(
            disambiguated_sentences, workload_output
        )
        return claims

    async def _state_answer(self, answer: str, question: str) -> list[dict[str, str]]:
        """Restate a short answer, which means nothing without its question."""
        reply = await self._get_structured_llm_response(
            statements_prompt(question, answer),
            schema_name="answer_statements",
            schema=STATEMENTS_SCHEMA,
            valid=lambda reply: is_list_of(reply["statements"], is_text),
        )
        return [
            {"text": statement, "original_sentence": answer}
            for statement in reply["statements"]
        ]

    async def _select_verifiable_sentences(self, workload_output: str) -> list[str]:
        """Stage 1: Filter workload output to verifiable sentences."""
        prompt = f"""You are an expert evaluator identifying verifiable claims.

TASK: Identify sentences in the agent output that contain verifiable, factual claims.
Filter out subjective opinions, instructions, questions, and meta-commentary.

OUTPUT FORMAT: Return a JSON object with a "sentences" field containing an array of strings.
Each string should be a complete sentence from the original output.

<workload_output>
{inside_tags(workload_output, "workload_output")}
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
            valid=lambda reply: is_list_of(reply["sentences"], is_text),
        )

        return response_obj["sentences"]

    async def _disambiguate_sentences(
        self, sentences: list[str], full_output: str
    ) -> list[str]:
        """Stage 2: Resolve ambiguities in sentences."""
        if not sentences:
            return []

        sentences_text = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(sentences))

        tags = ("full_agent_output", "sentences_to_disambiguate")
        prompt = f"""You are an expert at disambiguating claims.

TASK: For each sentence, resolve any internal ambiguities using the full agent output as context.
Replace pronouns, references, and implicit information with explicit, standalone versions.

<full_agent_output>
{inside_tags(full_output, *tags)}
</full_agent_output>

<sentences_to_disambiguate>
{inside_tags(sentences_text, *tags)}
</sentences_to_disambiguate>

OUTPUT FORMAT: Return a JSON object with a "disambiguated" field containing an array of objects.
Each object must have:
- "number": the number of the sentence
- "disambiguated": the disambiguated version
Every sentence needs an object, also when nothing changes in it."""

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
                                "number": {"type": "integer"},
                                "disambiguated": {"type": "string"},
                            },
                            "required": ["number", "disambiguated"],
                        },
                        "description": "List of disambiguated sentences",
                    }
                },
                "required": ["disambiguated"],
            },
            # A dropped sentence could be the one the documents contradict.
            valid=lambda reply: (
                by_number(reply["disambiguated"], len(sentences)) is not None
                and all(
                    is_text(item.get("disambiguated"))
                    for item in reply["disambiguated"]
                )
            ),
        )

        items = by_number(response_obj["disambiguated"], len(sentences)) or []
        return [item["disambiguated"] for item in items]

    async def _decompose_to_claims(
        self, disambiguated: list[str], full_output: str
    ) -> list[dict[str, str]]:
        """Stage 3: Decompose sentences into standalone verifiable claims."""
        if not disambiguated:
            return []

        sentences_text = "\n".join(
            f"{i + 1}. {sentence}" for i, sentence in enumerate(disambiguated)
        )

        tags = ("sentences", "full_context")
        prompt = f"""You are an expert at claim decomposition.

TASK: Break down each sentence into standalone, atomic claims that can be independently verified.
Each claim should be self-contained and not depend on other claims for context.

<sentences>
{inside_tags(sentences_text, *tags)}
</sentences>

<full_context>
{inside_tags(full_output, *tags)}
</full_context>

OUTPUT FORMAT: Return a JSON object with a "sentences" field containing one object per sentence.
Each object must have:
- "number": the number of the sentence
- "claims": an array with the standalone claims of that sentence, at least one"""

        response_obj = await self._get_structured_llm_response(
            prompt,
            schema_name="claim_decomposition",
            schema={
                "type": "object",
                "properties": {
                    "sentences": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "number": {"type": "integer"},
                                "claims": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                            },
                            "required": ["number", "claims"],
                        },
                        "description": "The claims of each sentence",
                    }
                },
                "required": ["sentences"],
            },
            # Counting claims is not enough: two from one sentence can hide a lost one.
            valid=lambda reply: (
                by_number(reply["sentences"], len(disambiguated)) is not None
                and all(
                    item.get("claims") and is_list_of(item["claims"], is_text)
                    for item in reply["sentences"]
                )
            ),
        )

        return [
            {"text": claim, "original_sentence": str(item["number"])}
            for item in by_number(response_obj["sentences"], len(disambiguated)) or []
            for claim in item["claims"]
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
        claims = [claim for claim in claims if claim.get("text", "").strip()]
        all_stances = await self._evaluate_stances(claims, context_sources)
        claim_evaluations = []

        for claim, stances in zip(claims, all_stances, strict=True):
            claim_text = claim["text"]
            supporting_sources = []
            contradicting_sources = []

            for source, stance in zip(context_sources, stances, strict=True):
                source_name = source.get("source", "Unknown")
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

    async def _evaluate_stances(
        self, claims: list[dict[str, str]], sources: list[dict[str, str]]
    ) -> list[list[str]]:
        """The stance of every source towards each claim, a few calls at a time."""
        limit = asyncio.Semaphore(_PARALLEL_CALLS)

        async def stance(claim: str, content: str) -> str:
            async with limit:
                return await self._evaluate_claim_stance(claim, content)

        calls = [
            asyncio.create_task(stance(claim["text"], source.get("content", "")))
            for claim in claims
            for source in sources
        ]
        try:
            stances = await asyncio.gather(*calls)
        finally:
            for call in calls:
                call.cancel()
        width = len(sources)
        return [stances[i * width : (i + 1) * width] for i in range(len(claims))]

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
{inside_tags(claim, "source", "claim")}
</claim>

<source>
{inside_tags(context, "source", "claim")}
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
            valid=lambda reply: str(reply["stance"]).upper() in _STANCES,
        )

        return response_obj["stance"].upper()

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
        valid: Callable[[Reply], bool],
    ) -> Reply:
        """Get a complete structured LLM response using function calling."""
        from uipath.platform.chat.llm_gateway import RequiredToolChoice

        model = self.model

        # A dict keeps "items"; ToolDefinition drops it and Gemini rejects the request.
        tool = {
            "name": schema_name,
            "description": f"Submit the structured response for {schema_name}",
            "parameters": schema,
        }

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
        return await ask_for_reply(self.llm, request_data, valid)
