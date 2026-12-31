"""Evidence in the spans an agent job stores, which have no OpenInference kind."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from uipath.eval.evaluators._retrievals import distinct_retrievals, retrieval
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory

TEXT = "Invoice INV-42 was issued by Contoso. Its total is 120 USD."
DOCUMENT = {"metadata": {"source": "invoice.txt"}, "page_content": TEXT}
# The trace store returns output as an object; a run in process has it as JSON text.
OUTPUTS = [{"documents": [DOCUMENT]}, json.dumps({"documents": [DOCUMENT]})]


def native(output: Any = OUTPUTS[0], query: str = "INV-42") -> dict[str, Any]:
    return {
        "type": "contextGroundingTool",
        "retrieval_mode": "SemanticSearch",
        "query": query,
        "output": output,
        "output.value": output,
    }


def tool_call(**values: Any) -> dict[str, Any]:
    return {
        "type": "toolCall",
        "toolName": "Invoices",
        "toolType": "Integration",
        "tool.name": "Invoices",
        "result": None,
        **values,
    }


def langchain(query: str = "INV-42") -> dict[str, Any]:
    document = {"id": None, **DOCUMENT, "type": "Document"}
    return {
        "openinference.span.kind": "RETRIEVER",
        "input.value": query,
        "output.value": json.dumps({"documents": [document]}),
    }


def evaluator(kind: int) -> Any:
    return EvaluatorFactory.create_evaluator(
        {
            "id": "grounded",
            "name": "Grounded",
            "description": "",
            "category": 1,
            "type": kind,
            "model": "fixture-model",
            "targetOutputKey": "*",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
        }
    )


def groundings(*spans: dict[str, Any]) -> list[dict[str, Any]]:
    trace = [SimpleNamespace(attributes=span) for span in spans]
    return evaluator(8)._extract_context_groundings(trace)


def sources(*spans: dict[str, Any]) -> list[dict[str, str]]:
    trace = [SimpleNamespace(attributes=span) for span in spans]
    return evaluator(9)._extract_context_sources(trace)


@pytest.mark.parametrize("output", OUTPUTS)
def test_both_evaluators_read_the_same_search(output: Any) -> None:
    spans = tool_call(), native(output)
    [grounding] = groundings(*spans)
    [source] = sources(*spans)
    assert grounding["query"] == "INV-42"
    assert TEXT in grounding["chunks"][0] and TEXT in source["content"]
    assert source["source"] == "Context Grounding"


def test_one_search_recorded_twice_counts_once() -> None:
    for spans in ([langchain(), native()], [native(), langchain()]):
        assert len(groundings(*spans)) == len(sources(*spans)) == 1
    assert len(groundings(langchain(), native(), langchain(), native())) == 2
    assert len(groundings(langchain(), native(query="due date"))) == 2


@pytest.mark.parametrize(
    ("values", "content"),
    [
        ({"output": {"price": 31}}, '{"price":31}'),
        ({"output": '{"price": 31}'}, '{"price":31}'),
        ({"result": "31", "output": "ignored"}, "31"),
        ({"result": 0}, "0"),
        ({}, None),
    ],
)
def test_tool_result_is_evidence(values: Any, content: str | None) -> None:
    found = [s["content"].replace(" ", "") for s in sources(tool_call(**values))]
    assert found == ([] if content is None else [content])


@pytest.mark.parametrize("tool_type", ["Context", "ContextGrounding", 3])
def test_a_source_is_named_after_its_tool_call(tool_type: Any) -> None:
    search = {"toolName": "KB", "tool.name": "KB", "toolType": tool_type}
    framework = {
        "openinference.span.kind": "TOOL",
        "tool.name": "add",
        "output.value": "7",
    }
    found = sources(
        tool_call(**search, result=["a", "b"]),
        tool_call(**search),
        tool_call(**search, result=["c"]),
        tool_call(result=["d", "e"]),
        framework,
    )
    assert [(source["source"], source["content"]) for source in found] == [
        ("KB [1]", "a"),
        ("KB [1]", "b"),
        ("KB [3]", "c"),
        ("Invoices [1]", '["d","e"]'),
        ("add", "7"),
    ]


def test_documents_without_a_query_are_still_evidence() -> None:
    [source] = sources({**native(), "query": None})
    assert TEXT in source["content"]


def test_results_list_and_file_descriptor() -> None:
    listed = {"type": "contextGroundingTool", "query": "q", "results": '["a", "b"]'}
    assert retrieval(listed) == ("q", ["a", "b"])
    file = {"type": "contextGroundingTool", "query": "q", "results": '{"id": "1"}'}
    assert distinct_retrievals([file, {**file, "results": "not json"}, {}]) == []


def test_the_judged_answer_is_not_evidence() -> None:
    answer = {"output": {"answer": "120 USD"}, "output.value": {"answer": "120 USD"}}
    spans = [
        {"type": kind, **answer} for kind in ("agentRun", "agentOutput", "llmCall")
    ]
    assert sources(*spans) == groundings(*spans) == []


@pytest.mark.parametrize("as_text", [False, True])
def test_a_deep_rag_answer_is_evidence(as_text: bool) -> None:
    citation = {"ordinal": 1, "pageNumber": 2, "source": "a.pdf", "reference": "p. 2"}
    answer = {"text": TEXT, "citations": [citation]}
    span = native(json.dumps(answer) if as_text else answer)
    [source] = sources(tool_call(), {**span, "retrieval_mode": "DeepRag"})
    assert TEXT in source["content"] and "a.pdf" in source["content"]
    assert groundings(span) == []


def test_an_answer_stored_after_a_resume_is_evidence_once() -> None:
    answer = {"text": TEXT, "citations": []}
    span = {"type": "contextGroundingTool", "query": "INV-42", "result": answer}
    [source] = sources(tool_call(result=answer), span)
    assert TEXT in source["content"]


def test_llama_index_documents_are_read_once_and_in_order() -> None:
    # The shape openinference-instrumentation-llama-index 4.7 writes.
    texts = [TEXT, *(f"Note {number}" for number in range(1, 12))]
    span: dict[str, Any] = {
        "openinference.span.kind": "RETRIEVER",
        "input.value": "INV-42",
        "output.value": json.dumps([{"node": {"text": text}} for text in texts]),
    }
    for number, text in reversed(list(enumerate(texts))):
        span[f"retrieval.documents.{number}.document.content"] = text
        span[f"retrieval.documents.{number}.document.id"] = str(number)
        span[f"retrieval.documents.{number}.document.score"] = 0.5
    assert groundings(span) == [{"query": "INV-42", "chunks": texts}]
    assert [source["content"] for source in sources(span)] == texts
