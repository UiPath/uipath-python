"""A search whose documents were not stored can't be scored, and must not look like a 0."""

import json
import logging
from collections.abc import Sequence
from typing import Any
from unittest.mock import AsyncMock

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.models import ErrorEvaluationResult, EvaluationResult
from uipath.eval.models.models import WorkloadExecution

SEARCH = {"type": "contextGroundingTool", "query": "INV-42"}
SEMANTIC = {**SEARCH, "retrieval_mode": "SemanticSearch"}
OUTER_CALL = {"type": "toolCall", "toolName": "Invoices", "result": None}
DOCUMENTS = json.dumps({"documents": [{"page_content": "The total is 120 USD."}]})
RETRIEVER = {"openinference.span.kind": "RETRIEVER", "input.value": "INV-42"}


async def score(
    kind: int,
    *spans: dict[str, Any],
    lines: bool = False,
    claims: Sequence[dict[str, str]] = (),
) -> tuple[EvaluationResult, bool]:
    """The result, and whether the judge was asked."""
    evaluator: Any = EvaluatorFactory.create_evaluator(
        {
            "id": "grounded",
            "name": "Grounded",
            "description": "",
            "category": 1,
            "type": kind,
            "model": "fixture-model",
            "targetOutputKey": "answer" if lines else "*",
            "lineByLineEvaluation": lines,
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
        }
    )
    evaluator.llm = AsyncMock()
    judge = AsyncMock(return_value=[90] if kind == 8 else list(claims))
    name = "_evaluate_context_grounding" if kind == 8 else "_extract_claims"
    object.__setattr__(evaluator, name, judge)
    result = await evaluator.validate_and_evaluate_criteria(
        WorkloadExecution(
            agent_input={},
            workload_output={"answer": "The total is 120 USD.\nIt is due today."},
            workload_trace=[ReadableSpan(name="s", attributes=span) for span in spans],
            expected_agent_behavior="",
        ),
        LegacyEvaluationCriteria(expected_output={}, expected_agent_behavior=""),
    )
    return result, judge.await_count > 0


@pytest.mark.parametrize("kind", [8, 9])
@pytest.mark.parametrize("lines", [False, True])
@pytest.mark.parametrize(
    "span",
    [
        SEMANTIC,
        SEARCH,
        {**SEMANTIC, "output": ""},
        {**SEMANTIC, "output": '{"documents": [{"page_cont'},
        {**SEARCH, "retrieval_mode": "DeepRag"},
        RETRIEVER,
    ],
)
async def test_search_without_stored_documents_is_an_error(
    kind: int, lines: bool, span: dict[str, Any]
) -> None:
    result, judged = await score(kind, OUTER_CALL, span, lines=lines)
    assert isinstance(result, ErrorEvaluationResult) and result.error_info
    assert result.error_info.code == "Python.RETRIEVED_CONTENT_MISSING"
    assert not judged


@pytest.mark.parametrize("kind", [8, 9])
@pytest.mark.parametrize(
    "spans",
    [
        pytest.param([], id="no tool called"),
        pytest.param([OUTER_CALL], id="tool returned null"),
        pytest.param([{**SEMANTIC, "output": '{"documents": []}'}], id="found none"),
        pytest.param([{**SEMANTIC, "results": "[]"}], id="found none in C#"),
    ],
)
async def test_nothing_to_read_still_scores_zero(
    kind: int, spans: list[dict[str, Any]]
) -> None:
    claim = {"text": "The total is 120 USD.", "original_sentence": "1"}
    result, judged = await score(kind, *spans, claims=[claim])
    assert not isinstance(result, ErrorEvaluationResult)
    # Faithfulness asks for the claims first, an answer without any scores 100.
    assert result.score == 0 and judged == (kind == 9)


@pytest.mark.parametrize("kind", [8, 9])
async def test_documents_on_the_other_span_of_the_same_search_are_enough(
    kind: int,
) -> None:
    result, judged = await score(kind, {**RETRIEVER, "output.value": DOCUMENTS}, SEARCH)
    assert not isinstance(result, ErrorEvaluationResult) and judged


@pytest.mark.parametrize("kind", [8, 9])
async def test_one_missing_search_among_others_is_an_error(kind: int) -> None:
    other = {**SEMANTIC, "query": "due date", "output": DOCUMENTS}
    result, _ = await score(kind, other, SEMANTIC)
    assert isinstance(result, ErrorEvaluationResult)


@pytest.mark.parametrize("kind", [8, 9])
async def test_the_error_and_the_logs_hold_no_customer_text(
    kind: int, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Direct, because CLI tests replace the root handlers.
    logger = logging.getLogger("uipath.eval.evaluators.base_legacy_evaluator")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    missing = {**SEMANTIC, "query": "salary of Jane Doe", "output": "cut off docu"}
    other = {**SEMANTIC, "query": "due date", "output": DOCUMENTS}
    result, _ = await score(kind, other, missing)
    assert isinstance(result, ErrorEvaluationResult)
    assert "Evaluator raised an exception" in caplog.text
    written = result.model_dump_json() + caplog.text
    for text in ("Jane Doe", "cut off docu", "due date", "120 USD", "due today"):
        assert text not in written


@pytest.mark.parametrize("lines", [False, True])
@pytest.mark.parametrize("query", [None, "", " "])
async def test_documents_without_a_query_cannot_be_ranked(
    query: str | None, lines: bool
) -> None:
    span = {**SEMANTIC, "query": query, "output": DOCUMENTS}
    result, judged = await score(8, span, lines=lines)
    assert isinstance(result, ErrorEvaluationResult) and result.error_info
    assert result.error_info.code == "Python.RETRIEVAL_QUERY_MISSING"
    assert not judged


ANSWER = {
    "text": "The total is 120 USD [1].",
    "citations": [
        {"ordinal": 1, "pageNumber": 1, "source": "a.pdf", "reference": "120"}
    ],
}


@pytest.mark.parametrize(
    "span",
    [
        {**SEARCH, "retrieval_mode": "DeepRag", "output": ANSWER},
        {**SEARCH, "retrieval_mode": "DeepRag", "output": json.dumps(ANSWER)},
        {**SEARCH, "retrieval_mode": "BatchTransform", "output": {"id": "1"}},
        {**SEARCH, "retrieval_mode": "DeepRag", "result": json.dumps(ANSWER)},
        {**SEMANTIC, "output": {"result": {"ID": "1", "FullName": "out.csv"}}},
        {**SEMANTIC, "result": {"id": "1", "fileName": "out.csv"}},
    ],
)
async def test_an_answer_or_a_file_has_no_documents_to_rank(
    span: dict[str, Any],
) -> None:
    result, judged = await score(8, OUTER_CALL, span)
    assert isinstance(result, ErrorEvaluationResult) and result.error_info
    assert result.error_info.code == "Python.NO_DOCUMENTS_TO_RANK"
    assert not judged
    searched = {**SEMANTIC, "query": "due date", "output": DOCUMENTS}
    result, _ = await score(8, span, searched)
    assert not isinstance(result, ErrorEvaluationResult) and result.score == 90
