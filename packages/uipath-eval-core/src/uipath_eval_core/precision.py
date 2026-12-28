"""ContextPrecisionAssertion semantics for pre-fetched workflow spans."""

import json
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any


def serialize_chunk(value: Any) -> str:
    """Render a chunk as compact JSON with top-level keys sorted."""
    if isinstance(value, dict):
        value = dict(sorted(value.items()))
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def documents(attributes: Mapping[str, Any]) -> list[Any]:
    """Read OpenInference retrievals. Attachment descriptors have no documents."""
    raw = attributes.get("output.value")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    items = raw.get("documents") if isinstance(raw, dict) else None
    return items if isinstance(items, list) else []


def _native_chunks(attributes: Mapping[str, Any]) -> list[Any]:
    # The C# runtime writes a results list, the Python one JSON text in output.
    results = attributes.get("results")
    if isinstance(results, str):
        try:
            results = json.loads(results)
        except ValueError:
            results = None
    if isinstance(results, list):
        return results
    return documents({"output.value": attributes.get("output")})


def _is_native(attributes: Mapping[str, Any]) -> bool:
    return attributes.get("type") == "contextGroundingTool"


def retrieval(attributes: Mapping[str, Any]) -> tuple[str, list[Any]] | None:
    """Return the query and chunks of a retrieval span, or None for other spans."""
    if _is_native(attributes):
        query = attributes.get("query")
        chunks = _native_chunks(attributes)
    elif attributes.get("openinference.span.kind") == "RETRIEVER":
        query = attributes.get("input.value")
        chunks = documents(attributes)
    else:
        return None
    if (
        not isinstance(query, str)
        or not query
        or not isinstance(chunks, list)
        or not chunks
    ):
        return None
    return query, chunks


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
) -> list[Mapping[str, Any]]:
    """Keep one span per retrieval; low-code runs record a LangChain and a native one."""
    keyed = [(attributes, _content_key(attributes)) for attributes in spans]
    recorded = Counter(key for span, key in keyed if key and not _is_native(span))
    kept = []
    for attributes, key in keyed:
        if key is None:
            continue
        if _is_native(attributes) and recorded[key]:
            recorded[key] -= 1
            continue
        kept.append(attributes)
    return kept


def relevancies(items: object) -> list[float]:
    """Collect the finite numeric scores; raise when the judge returned none."""
    scores = []
    if isinstance(items, list):
        for item in items:
            score = item.get("relevancy_score") if isinstance(item, dict) else None
            if (
                isinstance(score, (int, float))
                and not isinstance(score, bool)
                and math.isfinite(score)
            ):
                scores.append(float(score))
    if not scores:
        raise ValueError("No valid numeric relevancies in model response")
    return scores


def call_score(scores: Sequence[float]) -> float:
    """Average one retrieval call and clamp it to 0-100."""
    if not scores:
        raise ValueError("Cannot score an empty retrieval")
    return min(100.0, max(0.0, sum(scores) / len(scores)))


def context_precision(calls: Iterable[Sequence[float]]) -> float:
    """Bound each call mean first, then give each call equal weight."""
    means = [call_score(scores) for scores in calls]
    return sum(means) / len(means) if means else 0.0
