"""`uipath eval` counts the evaluators that raise, and can fail the build on them."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from uipath._cli import cli

MESSAGE = "1 of 2 evaluator scores failed with an error"


def _project(expected_output: dict[str, str]) -> None:
    Path("main.py").write_text("def main(input: dict) -> dict:\n    return input\n")
    Path("uipath.json").write_text('{"functions": {"main": "main.py:main"}}')
    for folder in ("eval-sets", "evaluators"):
        Path("evaluations", folder).mkdir(parents=True)
    Path("evaluations/evaluators/exact.json").write_text(
        json.dumps(
            {
                "version": "1.0",
                "id": "exact",
                "evaluatorTypeId": "uipath-exact-match",
                "evaluatorConfig": {"name": "Exact", "targetOutputKey": "result"},
            }
        )
    )
    rows = [{"result": "ok"}, expected_output]
    Path("evaluations/eval-sets/set.json").write_text(
        json.dumps(
            {
                "version": "1.0",
                "id": "set",
                "name": "set",
                "evaluatorRefs": ["exact"],
                "evaluations": [
                    {
                        "id": f"row-{i}",
                        "name": f"row-{i}",
                        "inputs": {"result": "ok"},
                        "evaluationCriterias": {"exact": {"expectedOutput": row}},
                    }
                    for i, row in enumerate(rows)
                ],
            }
        )
    )


@pytest.mark.parametrize(
    ("expected_output", "flags", "exit_code", "error_count"),
    [
        ({"other": "ok"}, [], 0, 1),
        ({"other": "ok"}, ["--fail-on-evaluator-error"], 1, 1),
        # A low score is not an error.
        ({"result": "no"}, ["--fail-on-evaluator-error"], 0, 0),
    ],
)
def test_the_exit_code_and_the_count(
    expected_output: dict[str, str],
    flags: list[str],
    exit_code: int,
    error_count: int,
) -> None:
    runner = CliRunner()
    with runner.isolated_filesystem():
        _project(expected_output)
        result = runner.invoke(
            cli, ["eval", "--no-report", "--output-file", "out.json", *flags]
        )
        output = json.loads(Path("out.json").read_text())

    assert result.exit_code == exit_code, result.output
    assert output["evaluatorErrorCount"] == error_count
    assert (MESSAGE in result.output) == bool(error_count)
    assert "Traceback" not in result.output.split(MESSAGE)[-1]
