"""ContextPrecisionAssertion semantics for pre-fetched workflow spans."""

import json
import math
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


def retrieval(attributes: Mapping[str, Any]) -> tuple[str, list[Any]] | None:
    """Return the query and chunks of a retrieval span, or None for other spans."""
    if attributes.get("type") == "contextGroundingTool":
        query = attributes.get("query")
        chunks = attributes.get("results")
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
