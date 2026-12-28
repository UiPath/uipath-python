"""Retrievals recorded in a workload trace, shared by the grounding evaluators."""

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any


def _parsed(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


def _documents(output: Any) -> list[Any]:
    output = _parsed(output)
    items = output.get("documents") if isinstance(output, dict) else None
    return items if isinstance(items, list) else []


def _is_native(attributes: Mapping[str, Any]) -> bool:
    return attributes.get("type") == "contextGroundingTool"


def retrieval(attributes: Mapping[str, Any]) -> tuple[str, list[Any]] | None:
    """Return the query and chunks of a retrieval span, or None for other spans."""
    if _is_native(attributes):
        query = attributes.get("query")
        # The C# runtime writes a results list, the Python one documents in output.
        results = _parsed(attributes.get("results"))
        chunks = (
            results
            if isinstance(results, list)
            else _documents(attributes.get("output"))
        )
    elif attributes.get("openinference.span.kind") == "RETRIEVER":
        query = attributes.get("input.value")
        chunks = _documents(attributes.get("output.value"))
    else:
        return None
    return (str(query or ""), chunks) if chunks else None


def _content_key(attributes: Mapping[str, Any]) -> tuple[str, tuple[str, ...]] | None:
    call = retrieval(attributes)
    if call is None:
        return None
    query, chunks = call
    return query, tuple(
        str(chunk.get("page_content", chunk) if isinstance(chunk, dict) else chunk)
        for chunk in chunks
    )


def distinct_retrievals(
    spans: Iterable[Mapping[str, Any]],
) -> list[tuple[str, list[Any]]]:
    """Return each retrieval once; an agent run can record a LangChain and a native span."""
    keyed = [(attributes, _content_key(attributes)) for attributes in spans]
    recorded = Counter(key for span, key in keyed if key and not _is_native(span))
    calls = []
    for attributes, key in keyed:
        if key and _is_native(attributes) and recorded[key]:
            recorded[key] -= 1
            continue
        call = retrieval(attributes)
        if call:
            calls.append(call)
    return calls
