"""Retrievals recorded in a workload trace, shared by the grounding evaluators."""

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from ..models.models import UiPathEvaluationError, UiPathEvaluationErrorCategory

# LlamaIndex writes each document's text to its own attribute.
_LISTED_DOCUMENT = re.compile(r"retrieval\.documents\.(\d+)\.document\.content")


def _parsed(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


def _documents(output: Any) -> list[Any] | None:
    output = _parsed(output)
    items = output.get("documents") if isinstance(output, dict) else None
    return items if isinstance(items, list) else None


def _listed_documents(attributes: Mapping[str, Any]) -> list[Any] | None:
    matches = {key: _LISTED_DOCUMENT.fullmatch(key) for key in attributes}
    found = {int(match[1]): attributes[key] for key, match in matches.items() if match}
    return [found[position] for position in sorted(found)] or None


def _is_native(attributes: Mapping[str, Any]) -> bool:
    return attributes.get("type") == "contextGroundingTool"


def _native_output(attributes: Mapping[str, Any]) -> Any:
    # A search that suspended the run stores its answer in result.
    output = attributes.get("output")
    return _parsed(attributes.get("result") if output in (None, "") else output)


def _search(attributes: Mapping[str, Any]) -> tuple[str, list[Any] | None] | None:
    """The query and chunks of a retrieval span; None chunks when it stored no list."""
    if _is_native(attributes):
        query = attributes.get("query")
        # The C# runtime writes a results list, the Python one documents in output.
        results = _parsed(attributes.get("results"))
        chunks = (
            results
            if isinstance(results, list)
            else _documents(_native_output(attributes))
        )
    elif attributes.get("openinference.span.kind") == "RETRIEVER":
        query = attributes.get("input.value")
        chunks = _documents(attributes.get("output.value"))
        if chunks is None:
            chunks = _listed_documents(attributes)
    else:
        return None
    return str(query or ""), chunks


def retrieval(attributes: Mapping[str, Any]) -> tuple[str, list[Any]] | None:
    """Return the query and chunks of a retrieval span, or None for other spans."""
    search = _search(attributes)
    return (search[0], search[1]) if search and search[1] else None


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


def stored_answer(attributes: Mapping[str, Any]) -> dict[str, Any] | None:
    """The text and citations a DeepRAG search stores in place of documents."""
    output = _native_output(attributes) if _is_native(attributes) else None
    if isinstance(output, dict) and str(output.get("text") or "").strip():
        return output
    return None


def _is_file(value: Any) -> bool:
    return isinstance(value, dict) and bool(value.get("ID") or value.get("id"))


def _returns_file(attributes: Mapping[str, Any]) -> bool:
    if not _is_native(attributes):
        return False
    # A batch transform can be stored with the mode of a semantic search.
    output = _native_output(attributes)
    inner = output.get("result") if isinstance(output, dict) else None
    mode = str(attributes.get("retrieval_mode") or "").lower()
    return mode == "batchtransform" or _is_file(output) or _is_file(inner)


def has_search_without_documents(trace: Iterable[Any]) -> bool:
    """Whether a search returned an answer or a file, which has no documents to rank."""
    spans = [getattr(span, "attributes", None) or {} for span in trace]
    return any(stored_answer(span) or _returns_file(span) for span in spans)


def _lacks_documents(attributes: Mapping[str, Any]) -> bool:
    if _is_native(attributes):
        return not (stored_answer(attributes) or _returns_file(attributes))
    # A retriever can also store plain text.
    return attributes.get("output.value") in (None, "")


def require_retrieved_content(trace: Iterable[Any]) -> None:
    """Raise when a search has no stored documents; a search that found none has an empty list."""
    spans = [getattr(span, "attributes", None) or {} for span in trace]
    searches = [(span, _search(span)) for span in spans]
    stored = {search[0] for _, search in searches if search and search[1] is not None}
    for span, search in searches:
        if (
            search
            and search[1] is None
            and search[0] not in stored
            and _lacks_documents(span)
        ):
            raise UiPathEvaluationError(
                code="RETRIEVED_CONTENT_MISSING",
                title="The retrieved content is missing from the trace",
                # Logged, so it must not quote the query.
                detail="A search in the trace has no stored documents, so it can't be scored.",
                category=UiPathEvaluationErrorCategory.SYSTEM,
            )
