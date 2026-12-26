"""Legacy Agent Builder definitions must select the corresponding trace judge."""

import pytest

from uipath.eval.evaluators import (
    LegacyContextPrecisionEvaluator,
    LegacyFaithfulnessEvaluator,
)
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory


@pytest.mark.parametrize(
    ("kind", "judge"),
    [(8, LegacyContextPrecisionEvaluator), (9, LegacyFaithfulnessEvaluator)],
)
def test_grounding_dispatch(kind: int, judge: type) -> None:
    data = {
        "id": "grounded",
        "name": "Grounded",
        "description": "",
        "category": 1,
        "type": kind,
        "model": "same-as-agent",
        "targetOutputKey": "*",
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-01T00:00:00Z",
    }
    evaluator = EvaluatorFactory.create_evaluator(data, agent_model="fixture-model")
    assert type(evaluator) is judge
    assert isinstance(
        evaluator, (LegacyContextPrecisionEvaluator, LegacyFaithfulnessEvaluator)
    )
    assert evaluator.model == "fixture-model"
    assert data["model"] == "same-as-agent"
