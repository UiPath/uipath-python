"""The evaluator `uipath add evaluator` writes must register, load and score."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from uipath._cli import cli
from uipath.eval.evaluators import BaseEvaluatorJustification
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.evaluators.registration import load_evaluator_class
from uipath.eval.models import (
    ErrorEvaluationResult,
    EvaluationResult,
    NumericEvaluationResult,
    WorkloadExecution,
)

# A template that still uses a renamed name fails here.
pytestmark = pytest.mark.filterwarnings("error:.*is deprecated:FutureWarning")

UNFINISHED = 'raise NotImplementedError("evaluate method not implemented")'


@pytest.fixture
def evaluator_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["add", "evaluator", "my-check"])
    assert result.exit_code == 0, result.output
    return tmp_path / "evaluations" / "evaluators" / "custom" / "my_check.py"


async def register_and_score(evaluator_file: Path) -> EvaluationResult:
    result = CliRunner().invoke(cli, ["register", "evaluator", evaluator_file.name])
    assert result.exit_code == 0, result.output
    evaluators_dir = evaluator_file.parent.parent
    [spec] = evaluators_dir.glob("*.json")
    config: dict[str, Any] = json.loads(spec.read_text())
    evaluator = EvaluatorFactory.create_evaluator(config, evaluators_dir)
    execution = WorkloadExecution(
        agent_input={"item": "apple"}, workload_output={"total": 3}, workload_trace=[]
    )
    return await evaluator.validate_and_evaluate_criteria(execution, {})


async def test_the_template_scores_once_it_is_finished(evaluator_file: Path) -> None:
    source = evaluator_file.read_text()
    assert UNFINISHED in source
    evaluator_file.write_text(
        source.replace(UNFINISHED, "print(agent_input, trace)").replace(
            "score=0.0", 'score=float(output == {"total": 3})'
        )
    )

    result = await register_and_score(evaluator_file)

    assert isinstance(result, NumericEvaluationResult), result
    assert result.score == 1.0
    assert result.details == BaseEvaluatorJustification(
        expected="What you expected", actual={"total": 3}
    )


async def test_an_unfinished_template_says_so(evaluator_file: Path) -> None:
    result = await register_and_score(evaluator_file)

    assert isinstance(result, ErrorEvaluationResult)
    assert "not implemented" in str(result.details)


def test_a_loaded_evaluator_can_find_its_module(evaluator_file: Path) -> None:
    evaluator_class: Any = load_evaluator_class(evaluator_file, "MyCheckEvaluator")

    module = sys.modules[evaluator_class.__module__]
    assert module.MyCheckEvaluator is evaluator_class
