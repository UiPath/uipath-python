import pytest

from uipath_eval_core.precision import context_precision, relevancies, retrieval


def test_call_weighting() -> None:
    assert context_precision([[120, 40], [10.5]]) == 45.25
    assert context_precision([[120], [50, 50, 50]]) == 75
    assert context_precision([]) == 0


@pytest.mark.parametrize("value", [None, "90", True, float("nan"), float("inf")])
def test_invalid_model_score(value: object) -> None:
    with pytest.raises(ValueError):
        relevancies([{"relevancy_score": value}])


def test_missing_evidence() -> None:
    assert (
        retrieval(
            {
                "type": "contextGroundingTool",
                "query": "q",
                "results": {"id": "attachment"},
            }
        )
        is None
    )
    assert (
        retrieval(
            {
                "openinference.span.kind": "RETRIEVER",
                "output.value": '{"documents":[1]}',
            }
        )
        is None
    )
