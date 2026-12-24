"""Tests for LegacyFaithfulnessEvaluator.

Tests span extraction, claim extraction (3-stage pipeline), and claim evaluation.
"""

import json
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval.evaluators import LegacyFaithfulnessEvaluator
from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.legacy_faithfulness_evaluator import _is_blank
from uipath.eval.models.models import (
    ErrorEvaluationResult,
    LegacyEvaluatorCategory,
    LegacyEvaluatorType,
    WorkloadExecution,
)


def _make_base_params() -> dict[str, Any]:
    """Create base parameters for faithfulness evaluator."""
    return {
        "id": "faithfulness",
        "category": LegacyEvaluatorCategory.LlmAsAJudge,
        "type": LegacyEvaluatorType.Faithfulness,
        "name": "Faithfulness",
        "description": "Evaluates faithfulness of claims against context",
        "createdAt": "2025-01-01T00:00:00Z",
        "updatedAt": "2025-01-01T00:00:00Z",
        "targetOutputKey": "*",
    }


@pytest.fixture(autouse=True)
def mock_uipath_platform():
    """Fixture to mock UiPath platform for all tests."""
    with patch("uipath.platform.UiPath") as mock_uipath_class:
        mock_uipath_instance = mock_uipath_class.return_value
        mock_uipath_instance.llm = AsyncMock()
        yield mock_uipath_class


@pytest.fixture
def evaluator_with_mocked_llm():
    """Fixture to create evaluator with mocked LLM service."""
    evaluator = LegacyFaithfulnessEvaluator(
        **_make_base_params(),
        model="gpt-4.1-2025-04-14",
    )
    evaluator.llm = AsyncMock()
    return evaluator


def _make_mock_span(tool_name: str, output_data: dict[str, Any]):
    """Create a mock span with tool call data."""

    class MockSpan:
        def __init__(self):
            self.attributes = MappingProxyType(
                {
                    "openinference.span.kind": tool_name,
                    "output.value": json.dumps(output_data),
                }
            )

    return MockSpan()


def _tool_span(result: str) -> ReadableSpan:
    return ReadableSpan(
        name="tool",
        attributes={
            "openinference.span.kind": "TOOL",
            "output.value": json.dumps({"result": result}),
        },
    )


def _make_retriever_span(query: str, documents: list[str]):
    """Create a mock RETRIEVER span with context grounding data."""
    return _make_mock_span(
        "RETRIEVER",
        {"documents": [{"id": str(i), "text": doc} for i, doc in enumerate(documents)]},
    )


class TestLegacyFaithfulnessEvaluator:
    """Test suite for LegacyFaithfulnessEvaluator."""

    @pytest.mark.asyncio
    async def test_context_source_extraction_from_tool_calls(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test extraction of context sources from tool call spans."""
        evaluator = evaluator_with_mocked_llm

        # Create mock spans with tool outputs
        span1 = _make_mock_span("TOOL_CALL", {"result": "Tool output 1"})
        span2 = _make_mock_span("TOOL_CALL", {"result": "Tool output 2"})

        # Extract context sources
        sources = evaluator._extract_context_sources([span1, span2])

        assert len(sources) == 2
        assert all("content" in s and "source" in s for s in sources)

    @pytest.mark.parametrize("kind", ["LLM", "AGENT", "CHAIN", "UNKNOWN"])
    def test_the_agents_own_answer_is_not_a_source(
        self, evaluator_with_mocked_llm, kind
    ) -> None:
        spans = [
            _make_mock_span(kind, {"answer": "made up"}),
            _make_mock_span("TOOL", {"result": "evidence"}),
        ]

        sources = evaluator_with_mocked_llm._extract_context_sources(spans)

        assert [s["source"] for s in sources] == ["TOOL"]

    @pytest.mark.asyncio
    async def test_context_source_extraction_from_retriever(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test extraction of context sources from RETRIEVER spans."""
        evaluator = evaluator_with_mocked_llm

        # Create mock RETRIEVER span with documents
        span = _make_retriever_span(
            "construction", ["Building materials info", "Safety codes"]
        )

        # Extract context sources (should extract each document individually)
        sources = evaluator._extract_context_sources([span])

        assert len(sources) == 2
        assert all(s["source"] == "Context Grounding" for s in sources)
        # Check that we have both documents
        contents = [s["content"] for s in sources]
        assert any("Building materials" in c for c in contents)
        assert any("Safety codes" in c for c in contents)

    @pytest.mark.asyncio
    async def test_context_source_extraction_skips_invalid_spans(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test that spans without proper structure are skipped."""
        evaluator = evaluator_with_mocked_llm

        class InvalidSpan:
            attributes = MappingProxyType(
                {
                    "openinference.span.kind": "TOOL_CALL",
                    # Missing output.value
                }
            )

        # Should skip invalid span
        sources = evaluator._extract_context_sources([InvalidSpan()])
        assert len(sources) == 0

    @pytest.mark.asyncio
    async def test_select_verifiable_sentences(self, evaluator_with_mocked_llm) -> None:
        """Test Stage 1: Selection of verifiable sentences."""
        evaluator = evaluator_with_mocked_llm

        workload_output = (
            "The capital of France is Paris. Do you agree? This is important."
        )

        mock_response = {"sentences": ["The capital of France is Paris."]}

        with patch.object(
            evaluator, "_get_structured_llm_response", new_callable=AsyncMock
        ) as mock_llm:
            mock_llm.return_value = mock_response

            sentences = await evaluator._select_verifiable_sentences(workload_output)

            assert len(sentences) == 1
            assert "capital of France" in sentences[0]

    @pytest.mark.asyncio
    async def test_disambiguate_sentences(self, evaluator_with_mocked_llm) -> None:
        """Test Stage 2: Disambiguation of sentences."""
        evaluator = evaluator_with_mocked_llm

        verifiable_sentences = ["It is located in Western Europe."]
        full_output = "France is a country. It is located in Western Europe."

        mock_response = {
            "disambiguated": [
                {
                    "original": "It is located in Western Europe.",
                    "disambiguated": "France is located in Western Europe.",
                }
            ]
        }

        with patch.object(
            evaluator, "_get_structured_llm_response", new_callable=AsyncMock
        ) as mock_llm:
            mock_llm.return_value = mock_response

            result = await evaluator._disambiguate_sentences(
                verifiable_sentences, full_output
            )

            assert len(result) == 1
            assert result[0]["disambiguated"] == "France is located in Western Europe."

    @pytest.mark.asyncio
    async def test_decompose_to_claims(self, evaluator_with_mocked_llm) -> None:
        """Test Stage 3: Decomposition into standalone claims."""
        evaluator = evaluator_with_mocked_llm

        disambiguated = [
            {
                "original": "Paris and Lyon have populations over 1 million.",
                "disambiguated": "Paris and Lyon have populations over 1 million.",
            }
        ]
        full_output = (
            "France has major cities. Paris and Lyon have populations over 1 million."
        )

        mock_response = {
            "claims": [
                {
                    "claim": "Paris has a population over 1 million",
                    "original_sentence": "1",
                },
                {
                    "claim": "Lyon has a population over 1 million",
                    "original_sentence": "1",
                },
            ]
        }

        with patch.object(
            evaluator, "_get_structured_llm_response", new_callable=AsyncMock
        ) as mock_llm:
            mock_llm.return_value = mock_response

            claims = await evaluator._decompose_to_claims(disambiguated, full_output)

            assert len(claims) == 2
            assert any("Paris" in c["text"] for c in claims)
            assert any("Lyon" in c["text"] for c in claims)

    @pytest.mark.asyncio
    async def test_evaluate_claim_stance_supports(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test claim stance evaluation when source supports claim."""
        evaluator = evaluator_with_mocked_llm

        claim = "Paris is the capital of France"
        context = "The capital of France is Paris, a major European city."

        mock_response = {"stance": "SUPPORTS"}

        with patch.object(
            evaluator, "_get_structured_llm_response", new_callable=AsyncMock
        ) as mock_llm:
            mock_llm.return_value = mock_response

            stance = await evaluator._evaluate_claim_stance(claim, context)

            assert stance == "SUPPORTS"

    @pytest.mark.asyncio
    async def test_evaluate_claim_stance_contradicts(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test claim stance evaluation when source contradicts claim."""
        evaluator = evaluator_with_mocked_llm

        claim = "Paris is in Germany"
        context = "Paris is a city in France, not Germany."

        mock_response = {"stance": "CONTRADICTS"}

        with patch.object(
            evaluator, "_get_structured_llm_response", new_callable=AsyncMock
        ) as mock_llm:
            mock_llm.return_value = mock_response

            stance = await evaluator._evaluate_claim_stance(claim, context)

            assert stance == "CONTRADICTS"

    @pytest.mark.asyncio
    async def test_evaluate_claim_stance_irrelevant(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test claim stance evaluation when source is irrelevant."""
        evaluator = evaluator_with_mocked_llm

        claim = "Paris is the capital of France"
        context = "The Eiffel Tower is made of iron."

        mock_response = {"stance": "IRRELEVANT"}

        with patch.object(
            evaluator, "_get_structured_llm_response", new_callable=AsyncMock
        ) as mock_llm:
            mock_llm.return_value = mock_response

            stance = await evaluator._evaluate_claim_stance(claim, context)

            assert stance == "IRRELEVANT"

    @pytest.mark.asyncio
    async def test_evaluate_claims_against_context(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test evaluation of claims against multiple context sources."""
        evaluator = evaluator_with_mocked_llm

        claims = [
            {"text": "Paris is in France", "original_sentence": "1"},
            {"text": "Tokyo is in Japan", "original_sentence": "2"},
        ]
        context_sources = [
            {"content": "Paris is the capital of France", "source": "Source 1"},
            {"content": "Tokyo is the capital of Japan", "source": "Source 2"},
        ]

        # Mock stance evaluations
        with patch.object(
            evaluator, "_evaluate_claim_stance", new_callable=AsyncMock
        ) as mock_stance:
            # Return SUPPORTS for both claims
            mock_stance.side_effect = ["SUPPORTS", "SUPPORTS", "SUPPORTS", "SUPPORTS"]

            evaluations = await evaluator._evaluate_claims_against_context(
                claims, context_sources
            )

            assert len(evaluations) == 2
            assert all(e["is_grounded"] for e in evaluations)
            assert len(evaluations[0]["supporting_sources"]) == 2
            assert len(evaluations[1]["supporting_sources"]) == 2

    @pytest.mark.asyncio
    async def test_claim_grounding_with_contradicting_source(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test that claims with contradicting sources are not grounded."""
        evaluator = evaluator_with_mocked_llm

        claims = [
            {"text": "The Earth is flat", "original_sentence": "1"},
        ]
        context_sources = [
            {"content": "The Earth is spherical", "source": "Science Source"},
        ]

        with patch.object(
            evaluator, "_evaluate_claim_stance", new_callable=AsyncMock
        ) as mock_stance:
            mock_stance.return_value = "CONTRADICTS"

            evaluations = await evaluator._evaluate_claims_against_context(
                claims, context_sources
            )

            assert len(evaluations) == 1
            assert not evaluations[0]["is_grounded"]
            assert len(evaluations[0]["contradicting_sources"]) == 1

    @pytest.mark.asyncio
    async def test_full_evaluation_with_no_agent_output(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test evaluation when no agent output is provided."""
        evaluator = evaluator_with_mocked_llm

        workload_execution = WorkloadExecution(
            agent_input={},
            workload_trace=[],
            workload_output="",
        )

        result = await evaluator.evaluate(
            workload_execution,
            evaluation_criteria=LegacyEvaluationCriteria(
                expected_output="",
                expected_agent_behavior="",
            ),
        )

        assert result.score == 0.0
        assert "no workload output" in result.details.lower()

    @pytest.mark.asyncio
    async def test_full_evaluation_with_no_context_sources(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test evaluation when no context sources are available."""
        evaluator = evaluator_with_mocked_llm

        # Create a span without output (no context source)
        class NoOutputSpan:
            attributes = MappingProxyType(
                {
                    "openinference.span.kind": "TOOL_CALL",
                    # No output.value
                }
            )

        workload_execution = WorkloadExecution(
            agent_input={},
            workload_trace=[],
            workload_output="The sky is blue.",
        )

        with patch.object(
            evaluator, "_extract_claims", return_value=[{"text": "The sky is blue."}]
        ):
            result = await evaluator.evaluate(
                workload_execution,
                evaluation_criteria=LegacyEvaluationCriteria(
                    expected_output="The sky is blue.",
                    expected_agent_behavior="",
                ),
            )

            assert result.score == 0.0
            assert "no context sources" in result.details.lower()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("actual", ["A generated claim.", False, 0])
    async def test_claims_use_actual_target_instead_of_reference(
        self, evaluator_with_mocked_llm, actual
    ) -> None:
        evaluator = evaluator_with_mocked_llm
        evaluator.target_output_key = "answer"
        execution = WorkloadExecution(
            agent_input={},
            workload_trace=[],
            workload_output={"answer": actual, "other": "unrelated"},
        )
        with (
            patch.object(
                evaluator,
                "_extract_context_sources",
                return_value=[{"content": "context", "source": "Test"}],
            ),
            patch.object(
                evaluator, "_extract_claims", new_callable=AsyncMock
            ) as claims,
        ):
            claims.return_value = []
            await evaluator.evaluate(
                execution,
                LegacyEvaluationCriteria(
                    expected_output="Different reference", expected_agent_behavior=""
                ),
            )
            claims.assert_awaited_once_with(evaluator._serialize_content(actual))

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("result.answer", "nested"),
            ("items[1].text", "second"),
            ("*", {"result": {"answer": "nested"}, "items": [{}, {"text": "second"}]}),
        ],
    )
    def test_target_output_key_is_a_path(
        self, evaluator_with_mocked_llm, key, expected
    ) -> None:
        evaluator_with_mocked_llm.target_output_key = key
        output = {"result": {"answer": "nested"}, "items": [{}, {"text": "second"}]}

        assert evaluator_with_mocked_llm._resolve_target_output(output) == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "output", [{}, "", {"answer": " "}, {"answer": None}, {"answer": {"items": []}}]
    )
    async def test_an_empty_output_scores_zero(
        self, evaluator_with_mocked_llm, output
    ) -> None:
        execution = WorkloadExecution(
            agent_input={},
            workload_trace=[_tool_span("evidence")],
            workload_output=output,
        )
        result = await evaluator_with_mocked_llm.evaluate(
            execution,
            LegacyEvaluationCriteria(expected_output="", expected_agent_behavior=""),
        )
        assert result.score == 0.0
        assert "No workload output" in result.details

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key, output", [("*", {}), ("answer", {"answer": None}), ("*", {"a": None})]
    )
    async def test_an_empty_output_scores_zero_line_by_line(
        self, evaluator_with_mocked_llm, key, output
    ) -> None:
        evaluator = evaluator_with_mocked_llm
        evaluator.line_by_line_evaluation = True
        evaluator.target_output_key = key
        with patch.object(
            evaluator, "_extract_claims", new_callable=AsyncMock, return_value=[]
        ) as claims:
            result = await evaluator.validate_and_evaluate_criteria(
                WorkloadExecution(
                    agent_input={},
                    workload_trace=[_tool_span("evidence")],
                    workload_output=output,
                ),
                LegacyEvaluationCriteria(
                    expected_output="", expected_agent_behavior=""
                ),
            )

        assert result.score == 0.0
        claims.assert_not_awaited()

    @pytest.mark.parametrize("value", [False, 0])
    def test_false_and_zero_are_answers(self, value) -> None:
        assert not _is_blank({"answer": value})

    @pytest.mark.asyncio
    async def test_a_longer_expected_answer_does_not_lower_the_score(
        self, evaluator_with_mocked_llm
    ) -> None:
        evaluator = evaluator_with_mocked_llm
        evaluator.line_by_line_evaluation = True
        evaluator.target_output_key = "answer"
        with patch.object(
            evaluator, "_extract_claims", new_callable=AsyncMock, return_value=[]
        ):
            result = await evaluator.validate_and_evaluate_criteria(
                WorkloadExecution(
                    agent_input={},
                    workload_trace=[_tool_span("evidence")],
                    workload_output={"answer": "one line"},
                ),
                LegacyEvaluationCriteria(
                    expected_output={"answer": "a\nb\nc\nd"},
                    expected_agent_behavior="",
                ),
            )

        assert result.score == 100.0

    @pytest.mark.parametrize("kind", ["TOOL", "TOOL_CALL", "toolCall", "RETRIEVER"])
    @pytest.mark.parametrize("output", ['{"temp": 3}', "3 degrees", "[1, 2]"])
    def test_every_tool_result_shape_is_evidence(
        self, evaluator_with_mocked_llm, kind, output
    ) -> None:
        if kind == "RETRIEVER" and output.startswith("{"):
            output = '{"documents": ["3 degrees"]}'
        span = ReadableSpan(
            name="tool",
            attributes={"openinference.span.kind": kind, "output.value": output},
        )

        assert len(evaluator_with_mocked_llm._extract_context_sources([span])) == 1

    @pytest.mark.asyncio
    async def test_line_by_line_judges_each_line_of_a_nested_key(
        self, evaluator_with_mocked_llm
    ) -> None:
        evaluator = evaluator_with_mocked_llm
        evaluator.line_by_line_evaluation = True
        evaluator.target_output_key = "result.answer"
        execution = WorkloadExecution(
            agent_input={},
            workload_trace=[_tool_span("evidence")],
            workload_output={"result": {"answer": "first\nsecond"}},
        )
        with patch.object(
            evaluator, "_extract_claims", new_callable=AsyncMock, return_value=[]
        ) as claims:
            result = await evaluator.validate_and_evaluate_criteria(
                execution,
                LegacyEvaluationCriteria(
                    expected_output="", expected_agent_behavior=""
                ),
            )

        assert [call.args[0] for call in claims.await_args_list] == ["first", "second"]
        assert result.score == 100.0

    @pytest.mark.asyncio
    async def test_line_by_line_with_a_missing_key_is_an_error(
        self, evaluator_with_mocked_llm
    ) -> None:
        evaluator = evaluator_with_mocked_llm
        evaluator.line_by_line_evaluation = True
        evaluator.target_output_key = "answer"
        with patch.object(
            evaluator, "_extract_claims", new_callable=AsyncMock
        ) as claims:
            result = await evaluator.validate_and_evaluate_criteria(
                WorkloadExecution(
                    agent_input={}, workload_trace=[], workload_output={"other": "text"}
                ),
                LegacyEvaluationCriteria(
                    expected_output="", expected_agent_behavior=""
                ),
            )

        assert isinstance(result, ErrorEvaluationResult)
        claims.assert_not_awaited()

    @pytest.mark.parametrize("key", ["*", "report.file"])
    def test_job_attachment_output_is_downloaded(
        self, evaluator_with_mocked_llm, key
    ) -> None:
        attachment_id = "11111111-2222-3333-4444-555555555555"
        uri = f"urn:uipath:cas:file:orchestrator:{attachment_id}"
        evaluator_with_mocked_llm.target_output_key = key
        with patch(
            "uipath.eval.evaluators.legacy_faithfulness_evaluator.download_attachment_as_string",
            return_value="file text",
        ) as download:
            output = uri if key == "*" else {"report": {"file": uri}}
            actual = evaluator_with_mocked_llm._resolve_target_output(output)

        assert actual == "file text"
        download.assert_called_once_with(attachment_id)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("output", [{"other": "unrelated"}, "plain text"])
    async def test_missing_target_output_key_is_an_error(
        self, evaluator_with_mocked_llm, output
    ) -> None:
        evaluator_with_mocked_llm.target_output_key = "answer"
        execution = WorkloadExecution(
            agent_input={}, workload_trace=[], workload_output=output
        )
        result = await evaluator_with_mocked_llm.evaluate(
            execution,
            LegacyEvaluationCriteria(
                expected_output="Reference", expected_agent_behavior=""
            ),
        )
        assert isinstance(result, ErrorEvaluationResult)
        assert "is missing from the output" in str(result.details)

    @pytest.mark.asyncio
    async def test_full_evaluation_with_no_verifiable_claims(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test evaluation when no verifiable claims are found."""
        evaluator = evaluator_with_mocked_llm

        workload_execution = WorkloadExecution(
            agent_input={},
            workload_trace=[],
            workload_output="Just a greeting.",
        )

        with (
            patch.object(
                evaluator,
                "_extract_context_sources",
                return_value=[{"content": "Some context", "source": "Test"}],
            ),
            patch.object(
                evaluator, "_extract_claims", new_callable=AsyncMock
            ) as mock_claims,
        ):
            mock_claims.return_value = []

            result = await evaluator.evaluate(
                workload_execution,
                evaluation_criteria=LegacyEvaluationCriteria(
                    expected_output="Just a greeting.",
                    expected_agent_behavior="",
                ),
            )

            assert result.score == 100.0
            assert "no verifiable claims" in result.details.lower()

    @pytest.mark.asyncio
    async def test_full_evaluation_with_grounded_claims(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test full evaluation flow with grounded claims."""
        evaluator = evaluator_with_mocked_llm

        workload_execution = WorkloadExecution(
            agent_input={},
            workload_trace=[],
            workload_output="Paris is in France.",
        )

        # Mock the extraction and evaluation steps
        with (
            patch.object(
                evaluator,
                "_extract_context_sources",
                return_value=[
                    {
                        "content": "Paris is the capital of France",
                        "source": "Context Grounding",
                    }
                ],
            ),
            patch.object(
                evaluator, "_extract_claims", new_callable=AsyncMock
            ) as mock_claims,
            patch.object(
                evaluator, "_evaluate_claims_against_context", new_callable=AsyncMock
            ) as mock_eval,
        ):
            mock_claims.return_value = [
                {"text": "Paris is in France", "original_sentence": "1"}
            ]
            mock_eval.return_value = [
                {
                    "claim": "Paris is in France",
                    "original_sentence": "1",
                    "is_grounded": True,
                    "supporting_sources": ["Context Grounding"],
                    "contradicting_sources": [],
                }
            ]

            result = await evaluator.evaluate(
                workload_execution,
                evaluation_criteria=LegacyEvaluationCriteria(
                    expected_output="Paris is in France.",
                    expected_agent_behavior="",
                ),
            )

            assert result.score == 100.0
            assert "GROUNDED CLAIMS" in result.details
            assert "Paris is in France" in result.details

    @pytest.mark.asyncio
    async def test_full_evaluation_with_mixed_claims(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test full evaluation with both grounded and ungrounded claims."""
        evaluator = evaluator_with_mocked_llm

        workload_execution = WorkloadExecution(
            agent_input={},
            workload_trace=[],
            workload_output="Paris is in France. The sky is green.",
        )

        # Mock the extraction and evaluation steps
        with (
            patch.object(
                evaluator,
                "_extract_context_sources",
                return_value=[
                    {
                        "content": "Paris is the capital of France",
                        "source": "Context Grounding",
                    }
                ],
            ),
            patch.object(
                evaluator, "_extract_claims", new_callable=AsyncMock
            ) as mock_claims,
            patch.object(
                evaluator, "_evaluate_claims_against_context", new_callable=AsyncMock
            ) as mock_eval,
        ):
            mock_claims.return_value = [
                {"text": "Paris is in France", "original_sentence": "1"},
                {"text": "The sky is green", "original_sentence": "2"},
            ]
            mock_eval.return_value = [
                {
                    "claim": "Paris is in France",
                    "original_sentence": "1",
                    "is_grounded": True,
                    "supporting_sources": ["Context Grounding"],
                    "contradicting_sources": [],
                },
                {
                    "claim": "The sky is green",
                    "original_sentence": "2",
                    "is_grounded": False,
                    "supporting_sources": [],
                    "contradicting_sources": [],
                },
            ]

            result = await evaluator.evaluate(
                workload_execution,
                evaluation_criteria=LegacyEvaluationCriteria(
                    expected_output="Paris is in France. The sky is green.",
                    expected_agent_behavior="",
                ),
            )

            assert result.score == 50.0
            assert "1/2" in result.details
            assert "GROUNDED CLAIMS" in result.details
            assert "UNGROUNDED CLAIMS" in result.details

    @pytest.mark.asyncio
    async def test_serialize_content_handles_various_types(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test serialization of various content types."""
        evaluator = evaluator_with_mocked_llm

        # Test string
        result = evaluator._serialize_content("simple string")
        assert result == "simple string"

        # Test dict
        result = evaluator._serialize_content({"key": "value"})
        assert "key" in result and "value" in result

        # Test list
        result = evaluator._serialize_content(["item1", "item2"])
        assert "item1" in result and "item2" in result

    @pytest.mark.asyncio
    async def test_evaluate_claim_stance_with_invalid_response(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test that invalid stance responses default to IRRELEVANT."""
        evaluator = evaluator_with_mocked_llm

        claim = "Test claim"
        context = "Test context"

        mock_response = {"stance": "INVALID_STANCE"}

        with patch.object(
            evaluator, "_get_structured_llm_response", new_callable=AsyncMock
        ) as mock_llm:
            mock_llm.return_value = mock_response

            stance = await evaluator._evaluate_claim_stance(claim, context)

            assert stance == "IRRELEVANT"

    @pytest.mark.asyncio
    async def test_format_justification_structure(
        self, evaluator_with_mocked_llm
    ) -> None:
        """Test the structure of formatted justification."""
        evaluator = evaluator_with_mocked_llm

        claim_evaluations = [
            {
                "claim": "Grounded claim 1",
                "original_sentence": "1",
                "is_grounded": True,
                "supporting_sources": ["Source A", "Source B"],
                "contradicting_sources": [],
            },
            {
                "claim": "Ungrounded claim",
                "original_sentence": "2",
                "is_grounded": False,
                "supporting_sources": [],
                "contradicting_sources": ["Source C"],
            },
        ]

        justification = evaluator._format_justification(50.0, claim_evaluations)

        assert "Overall Faithfulness: 50.0/100" in justification
        assert "1/2" in justification
        assert "GROUNDED CLAIMS" in justification
        assert "UNGROUNDED CLAIMS" in justification
        assert "Grounded claim 1" in justification
        assert "Ungrounded claim" in justification
        assert "Source A" in justification
        assert "Source C" in justification


@pytest.mark.asyncio
async def test_no_claims_takes_precedence_over_missing_evidence(
    evaluator_with_mocked_llm,
):
    judge = evaluator_with_mocked_llm
    with patch.object(judge, "_extract_claims", return_value=[]):
        result = await judge.evaluate(
            WorkloadExecution(
                agent_input={}, workload_output="Hello", workload_trace=[]
            ),
            LegacyEvaluationCriteria(expected_output="", expected_agent_behavior=""),
        )
    assert result.score == 100


def test_native_tool_attribution(evaluator_with_mocked_llm):
    from types import SimpleNamespace

    def tool(result):
        return SimpleNamespace(
            attributes={
                "type": "toolCall",
                "toolName": "KB",
                "toolType": "context",
                "result": result,
            }
        )

    spans = [
        tool(["first", "second"]),
        tool([{"b": 2, "a": 1}]),
        SimpleNamespace(
            attributes={
                "openinference.span.kind": "LLM",
                "output.value": '{"answer":"self"}',
            }
        ),
    ]
    assert evaluator_with_mocked_llm._extract_context_sources(spans) == [
        {"source": "KB [1]", "content": '"first"'},
        {"source": "KB [1]", "content": '"second"'},
        {"source": "KB [2]", "content": '{"a":1,"b":2}'},
    ]
