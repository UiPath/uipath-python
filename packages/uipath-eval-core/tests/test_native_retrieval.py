"""Span shapes taken from a low-code agent run on the Python runtime."""

import json
from typing import Any

from uipath_eval_core.precision import distinct_retrievals, retrieval

TEXT = "Invoice INV-42 was issued by Contoso. Its total is 120 USD."
METADATA = {"source": "invoice.txt", "page_number": "1", "score": 0.8}


def native(query: str = "INV-42", text: str = TEXT) -> dict[str, Any]:
    document = {"metadata": METADATA, "page_content": text}
    return {
        "type": "contextGroundingTool",
        "retrieval_mode": "Semantic",
        "query": query,
        "output": json.dumps({"documents": [document]}),
    }


def langchain(query: str = "INV-42", text: str = TEXT) -> dict[str, Any]:
    document = {
        "id": None,
        "metadata": METADATA,
        "page_content": text,
        "type": "Document",
    }
    return {
        "openinference.span.kind": "RETRIEVER",
        "input.value": query,
        "output.value": json.dumps({"documents": [document]}),
    }


def test_documents_in_output_text() -> None:
    assert retrieval(native()) == (
        "INV-42",
        [{"metadata": METADATA, "page_content": TEXT}],
    )


def test_results_as_json_text() -> None:
    span = {"type": "contextGroundingTool", "query": "q", "results": '["a", "b"]'}
    assert retrieval(span) == ("q", ["a", "b"])


def test_batch_transform_file_is_not_evidence() -> None:
    file = {"id": "1", "fileName": "out.csv", "mimeType": "text/csv"}
    span = {
        "type": "contextGroundingTool",
        "query": "q",
        "results": json.dumps(file),
        "output": json.dumps({"result": {"ID": "1", "FullName": "out.csv"}}),
    }
    assert retrieval(span) is None
    assert retrieval({**span, "results": "not json"}) is None


def test_one_search_recorded_twice_counts_once() -> None:
    assert distinct_retrievals([langchain(), native()]) == [langchain()]
    assert distinct_retrievals([native(), langchain()]) == [langchain()]


def test_repeated_and_different_searches_all_count() -> None:
    twice = [langchain(), native(), langchain(), native()]
    assert distinct_retrievals(twice) == [langchain(), langchain()]
    simulated = native("due date", "Due on 1 March 2026.")
    assert distinct_retrievals([langchain(), native(), {}, simulated]) == [
        langchain(),
        simulated,
    ]
