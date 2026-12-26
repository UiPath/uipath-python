import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from uipath._cli.cli_add import create_evaluator
from uipath.eval.constants import EVALS_FOLDER
from uipath.eval.evaluators.registration import register_evaluator


def test_register_scaffolded_evaluator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    create_evaluator("my-check")
    modules_before = set(sys.modules)
    register_evaluator("my_check.py")

    evaluators_dir = tmp_path / EVALS_FOLDER / "evaluators"
    spec = json.loads((evaluators_dir / "my-check-evaluator.json").read_text())
    assert spec["id"] == "MyCheckEvaluator"
    assert spec["evaluatorSchema"] == "file://my_check.py:MyCheckEvaluator"
    assert spec["evaluatorConfig"]["name"] == "MyCheckEvaluator"

    types_file = evaluators_dir / "custom" / "types" / "my-check-evaluator-types.json"
    assert "justificationSchema" in json.loads(types_file.read_text())

    new_modules = set(sys.modules) - modules_before
    assert not [name for name in new_modules if name.startswith("_custom_evaluator_")]


EVALUATOR_WITH_NESTED_CRITERIA = """{future_import}
from uipath.eval.evaluators import (
    BaseEvaluationCriteria,
    BaseEvaluator,
    BaseEvaluatorConfig,
    BaseEvaluatorJustification,
)
from uipath.eval.models import AgentExecution, EvaluationResult


{limits_before}


class Criteria(BaseEvaluationCriteria):
    limits: {limits_annotation} = None


class Config(BaseEvaluatorConfig[Criteria]):
    name: str = "NestedEvaluator"


class NestedEvaluator(BaseEvaluator[Criteria, Config, BaseEvaluatorJustification]):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "NestedEvaluator"

    async def evaluate(
        self, agent_execution: AgentExecution, evaluation_criteria: Criteria
    ) -> EvaluationResult:
        raise NotImplementedError


{limits_after}
"""

LIMITS_CLASS = """class Limits(BaseEvaluationCriteria):
    maximum: int = 1"""


def _write_nested_evaluator(tmp_path: Path, **fields: str) -> None:
    custom_dir = tmp_path / EVALS_FOLDER / "evaluators" / "custom"
    custom_dir.mkdir(parents=True)
    (custom_dir / "nested.py").write_text(
        EVALUATOR_WITH_NESTED_CRITERIA.format(**fields)
    )


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(
            {
                "future_import": "from __future__ import annotations",
                "limits_before": LIMITS_CLASS,
                "limits_annotation": "Limits | None",
                "limits_after": "",
            },
            id="postponed-annotations",
        ),
        pytest.param(
            {
                "future_import": "",
                "limits_before": "",
                "limits_annotation": '"Limits | None"',
                "limits_after": LIMITS_CLASS,
            },
            id="forward-reference",
        ),
    ],
)
def test_register_evaluator_with_nested_criteria(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: dict[str, str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_nested_evaluator(tmp_path, **fields)
    modules_before = set(sys.modules)

    register_evaluator("nested.py")

    types_file = tmp_path / EVALS_FOLDER / "evaluators" / "custom" / "types"
    types = json.loads((types_file / "nested-evaluator-types.json").read_text())
    assert "limits" in json.dumps(types["evaluationCriteriaSchema"])
    new_modules = set(sys.modules) - modules_before
    assert not [name for name in new_modules if name.startswith("_custom_evaluator_")]


def test_register_evaluator_keeps_existing_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    existing = ModuleType("custom_evaluator")
    monkeypatch.setitem(sys.modules, "custom_evaluator", existing)

    create_evaluator("my-check")
    register_evaluator("my_check.py")

    assert sys.modules["custom_evaluator"] is existing
