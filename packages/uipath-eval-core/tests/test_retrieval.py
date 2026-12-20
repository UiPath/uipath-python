import csv
import json

import pytest

from uipath_eval_core import retrieval_attributes


def convert(data: str) -> list[dict[str, str]]:
    return retrieval_attributes(data, query_column="q", document_column="d")


def test_order_and_quoting() -> None:
    spans = convert('\ufeffd,q,unused\r\n"a,b",A,x\r\n"ñ\ny",A,y\r\n0,B,z\r\n3,A,w')
    assert [s["input.value"] for s in spans] == ["A", "B", "A"]
    assert json.loads(spans[0]["output.value"]) == {"documents": ["a,b", "ñ\ny"]}


@pytest.mark.parametrize(
    "data",
    ["", "q,d", "q,q,d\na,b,c", "q,d\na", "q,d\na,b,c", "q,d\na, ", 'q,d\na,"b'],
)
def test_reject_invalid_evidence(data: str) -> None:
    with pytest.raises((ValueError, csv.Error)):
        convert(data)
