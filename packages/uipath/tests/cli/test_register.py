import json
import sys
from pathlib import Path

import pytest

from uipath._cli.cli_add import create_evaluator
from uipath.eval.constants import EVALS_FOLDER
from uipath.eval.evaluators.registration import register_evaluator


def test_register_scaffolded_evaluator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    create_evaluator("my-check")
    register_evaluator("my_check.py")

    evaluators_dir = tmp_path / EVALS_FOLDER / "evaluators"
    spec = json.loads((evaluators_dir / "my-check-evaluator.json").read_text())
    assert spec["id"] == "MyCheckEvaluator"
    assert spec["evaluatorSchema"] == "file://my_check.py:MyCheckEvaluator"
    assert spec["evaluatorConfig"]["name"] == "MyCheckEvaluator"

    types_file = evaluators_dir / "custom" / "types" / "my-check-evaluator-types.json"
    assert "justificationSchema" in json.loads(types_file.read_text())

    assert "custom_evaluator" not in sys.modules
