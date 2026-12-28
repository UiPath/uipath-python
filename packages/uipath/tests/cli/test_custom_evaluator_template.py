"""The evaluator `uipath add evaluator` writes must register, load and score."""

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from uipath._cli import cli
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.models import (
    ErrorEvaluationResult,
    EvaluationResult,
    NumericEvaluationResult,
    WorkloadExecution,
)

# A template that still uses a renamed name fails here.
pytestmark = pytest.mark.filterwarnings("error:.*is deprecated:DeprecationWarning")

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


async def test_an_unfinished_template_says_so(evaluator_file: Path) -> None:
    result = await register_and_score(evaluator_file)

    assert isinstance(result, ErrorEvaluationResult)
    assert "not implemented" in str(result.details)
