"""`uipath add evaluator` wrote `type(None)` as the justification type from 2.1.109 to 2.17.24."""

import json
from pathlib import Path
from typing import Any

import pytest

from uipath.eval.evaluators.base_evaluator import BaseEvaluator
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.evaluators.registration import register_evaluator
from uipath.eval.models import WorkloadExecution

OLD_TEMPLATE_EVALUATOR = """
from uipath.eval.evaluators import BaseEvaluator, BaseEvaluationCriteria, BaseEvaluatorConfig
from uipath.eval.models import EvaluationResult, NumericEvaluationResult


class PriceCheckCriteria(BaseEvaluationCriteria):
    limit: float


class PriceCheckConfig(BaseEvaluatorConfig[PriceCheckCriteria]):
    name: str = "PriceCheckEvaluator"


class PriceCheckEvaluator(BaseEvaluator[PriceCheckCriteria, PriceCheckConfig, type(None)]):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "PriceCheckEvaluator"

    async def evaluate(self, agent_execution, evaluation_criteria) -> EvaluationResult:
        total = agent_execution.workload_output["total"]
        return NumericEvaluationResult(
            score=float(total <= evaluation_criteria.limit),
            details=self.validate_justification(None),
        )
"""


@pytest.fixture(params=["type(None)", "None"])
def evaluators_dir(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "evaluations" / "evaluators"
    (folder / "custom").mkdir(parents=True)
    (folder / "custom" / "price_check.py").write_text(
        OLD_TEMPLATE_EVALUATOR.replace("type(None)", request.param)
    )
    return folder


def _create(evaluators_dir: Path) -> BaseEvaluator[Any, Any, Any]:
    config = {
        "version": "1.0",
        "id": "PriceCheckEvaluator",
        "evaluatorSchema": "file://price_check.py:PriceCheckEvaluator",
        "evaluatorConfig": {"name": "PriceCheckEvaluator"},
    }
    evaluator = EvaluatorFactory.create_evaluator(config, evaluators_dir)
    assert isinstance(evaluator, BaseEvaluator)
    return evaluator


async def test_scores_an_evaluator_from_the_old_template(evaluators_dir: Path) -> None:
    execution = WorkloadExecution(
        agent_input={}, workload_output={"total": 3}, workload_trace=[]
    )

    result = await _create(evaluators_dir).validate_and_evaluate_criteria(
        execution, {"limit": 5}
    )

    assert (result.score, result.details) == (1.0, None)


def test_drops_a_justification_the_evaluator_has_no_type_for(
    evaluators_dir: Path,
) -> None:
    assert _create(evaluators_dir).validate_justification("too expensive") is None


def test_registers_an_evaluator_from_the_old_template(evaluators_dir: Path) -> None:
    register_evaluator("price_check.py")

    types = evaluators_dir / "custom" / "types" / "price-check-evaluator-types.json"
    assert json.loads(types.read_text())["justificationSchema"] == {"type": "null"}
