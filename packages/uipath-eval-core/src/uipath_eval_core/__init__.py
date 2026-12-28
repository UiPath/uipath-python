"""Convert caller-resolved retrieval evidence to SDK trace attributes."""

import csv
import io
import json


def retrieval_attributes(
    content: str, *, query_column: str, document_column: str
) -> list[dict[str, str]]:
    """Map a single item's resolved BatchTransform CSV to ordered retrievals.

    Each record supplies one retrieved document. Only consecutive records
    with the same query belong to one retrieval. No URL or file resolution.
    """
    reader = csv.reader(
        io.StringIO(content.removeprefix("\ufeff"), newline=""), strict=True
    )
    columns = next(reader, [])
    if (
        query_column == document_column
        or not all(name.strip() for name in columns)
        or len(set(columns)) != len(columns)
        or not {query_column, document_column}.issubset(columns)
    ):
        raise ValueError("Expected distinct, unambiguous query and document columns")
    query_index = columns.index(query_column)
    doc_index = columns.index(document_column)
    groups: list[tuple[str, list[str]]] = []
    for row in reader:
        if len(row) != len(columns):
            raise ValueError(f"Invalid column count at line {reader.line_num}")
        query, document = row[query_index], row[doc_index]
        if not query.strip() or not document.strip():
            raise ValueError(f"Missing evidence at line {reader.line_num}")
        if not groups or groups[-1][0] != query:
            groups.append((query, []))
        groups[-1][1].append(document)
    if not groups:
        raise ValueError("No retrieval evidence")
    return [
        {
            "openinference.span.kind": "RETRIEVER",
            "input.value": query,
            "output.value": json.dumps({"documents": documents}, ensure_ascii=False),
        }
        for query, documents in groups
    ]
