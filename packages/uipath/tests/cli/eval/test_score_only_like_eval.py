"""The scoring command hands an evaluator what `uipath eval` hands it."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from tests.cli.eval.test_score_only import _check, _score
from uipath._cli.cli_eval import eval as eval_command
from uipath._cli.middlewares import MiddlewareResult
from uipath.eval.scoring import ScoringResult
from uipath.platform.common._bindings import GenericResourceOverwrite

READS_AN_ASSET = (
    "from uipath.platform.common._bindings import resource_override\n"
    "@resource_override(resource_type='asset')\n"
    "def read(name, folder_path=None):\n"
    "    return f'{folder_path}/{name}'\n"
    "return NumericEvaluationResult(score=1, details=read('limit', folder_path='Shared'))"
)
SHOWS_THE_OUTPUT = (
    "return NumericEvaluationResult(\n"
    "    score=1, details=repr(workload_execution.workload_output)\n"
    ")"
)

WITH_DEFAULTS = """
from uipath.eval.evaluators import BaseEvaluationCriteria, BaseEvaluator, BaseEvaluatorConfig
from uipath.eval.evaluators.{module} import {base}
from uipath.eval.models import NumericEvaluationResult


class Criteria({base}):
    {field}: str


class Config(BaseEvaluatorConfig[Criteria]):
    name: str = "shows"


class Shows(BaseEvaluator[Criteria, Config, str]):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "Shows"

    async def evaluate(self, workload_execution, evaluation_criteria):
        return NumericEvaluationResult(score=1, details=evaluation_criteria.{field})
"""
OUTPUT = ("output_evaluator", "OutputEvaluationCriteria", "expected_output")
BEHAVIOR = (
    "llm_judge_trajectory_evaluator",
    "TrajectoryEvaluationCriteria",
    "expected_agent_behavior",
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "main.py").write_text(
        "import json\n\n\ndef main(input: dict):\n    return json.loads(input['returns'])\n"
    )
    (tmp_path / "uipath.json").write_text('{"functions": {"main": "main.py:main"}}')
    return tmp_path


@pytest.fixture
def custom(project: Path) -> Path:
    return project / "evaluations" / "evaluators" / "custom"


def _run(*args: str) -> None:
    with patch(
        "uipath._cli.cli_eval.Middlewares.next",
        return_value=MiddlewareResult(
            should_continue=True,
            error_message=None,
            should_include_stacktrace=False,
        ),
    ):
        result = CliRunner().invoke(eval_command, [*args, "--output-file", "out.json"])
    assert result.exit_code == 0, result.output


def _details_in_both(
    project: Path,
    config: dict[str, Any],
    output: Any,
    criteria: dict[str, Any] | None = None,
    **values: Any,
) -> list[Any]:
    """What the evaluator says in `uipath eval`, then in the scoring command."""
    from uipath.functions import register_default_runtime_factory

    register_default_runtime_factory()
    shared = {"evaluationCriterias": {config["id"]: criteria or {"x": 1}}, **values}
    evaluators = project / "evaluations" / "evaluators"
    (evaluators / "one.json").write_text(
        json.dumps({**config, "evaluatorTypeId": "one"})
    )
    eval_sets = project / "evaluations" / "eval-sets"
    eval_sets.mkdir()
    row = {"id": "row", "name": "row", "inputs": {"returns": json.dumps(output)}}
    eval_set = {
        "version": "1.0",
        "id": "set",
        "name": "set",
        "evaluatorRefs": [config["id"]],
        "evaluations": [{**row, **shared}],
    }
    (eval_sets / "set.json").write_text(json.dumps(eval_set))
    request = {
        "evaluators": [config],
        "items": [{"evalItemId": "row", "output": output, **shared}],
    }
    (project / "request.json").write_text(json.dumps(request))

    _run("main", "evaluations/eval-sets/set.json", "--no-report")
    ran = json.loads((project / "out.json").read_text())
    _run("--score-request-file", "request.json")
    scored = json.loads((project / "out.json").read_text())
    return [
        ran["evaluationSetResults"][0]["evaluationRunResults"][0]["result"]["details"],
        scored["results"][0]["details"],
    ]


def test_an_evaluator_reads_the_projects_overridden_resource(
    project: Path, custom: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("UIPATH_PROJECT_ID", "project-123")
    monkeypatch.setenv("UIPATH_URL", "https://example.com/org/tenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "token")
    overwrites = {
        "asset.limit.Shared": GenericResourceOverwrite(
            resource_type="asset", name="limit-prod", folder_path="Prod"
        )
    }

    with (
        patch(
            "uipath._cli._utils._studio_project.StudioClient.get_resource_overwrites",
            new=AsyncMock(return_value=overwrites),
        ),
        patch("uipath._cli.cli_resources.regenerate_bindings") as regenerate,
    ):
        details = _details_in_both(project, _check(custom, "reads", READS_AN_ASSET), {})

    assert details == ["Prod/limit-prod", "Prod/limit-prod"]
    assert regenerate.call_count == 2


@pytest.mark.parametrize(
    "output", [[1, 2], [], 7, 0, 2.5, True, False, None, {}, {"a": 1}]
)
def test_any_json_output_reaches_the_evaluator_as_in_eval(
    project: Path, custom: Path, output: Any
):
    ran, scored = _details_in_both(
        project, _check(custom, "shows", SHOWS_THE_OUTPUT), output
    )

    assert scored == ran


def _shows(
    custom: Path, source: tuple[str, str, str], default: Any = None
) -> dict[str, Any]:
    module, base, field = source
    custom.mkdir(parents=True, exist_ok=True)
    (custom / "shows.py").write_text(
        WITH_DEFAULTS.format(module=module, base=base, field=field)
    )
    return {
        "version": "1.0",
        "id": "shows",
        "evaluatorSchema": "file://shows.py:Shows",
        "evaluatorConfig": {"name": "shows", "defaultEvaluationCriteria": default},
    }


async def _shown(
    project: Path,
    custom: Path,
    source: tuple[str, str, str],
    item: dict[str, Any],
    criteria: Any = None,
    default: Any = None,
) -> ScoringResult:
    config = _shows(custom, source, default)
    row: dict[str, Any] = {
        "evalItemId": "row",
        "output": {},
        "evaluationCriterias": {"shows": criteria},
        **item,
    }
    return (await _score(project, config, items=[row]))[("row", "shows")]


@pytest.mark.parametrize("behavior", [{}, {"expectedBehavior": ""}])
async def test_the_default_behavior_counts_when_the_row_has_none(
    project: Path, custom: Path, behavior: dict[str, Any]
):
    default = {"expectedAgentBehavior": "the default"}

    result = await _shown(project, custom, BEHAVIOR, behavior, default=default)

    assert (result.error, result.details) == (None, "the default")


@pytest.mark.parametrize("name", ["expected_agent_behavior", "expectedAgentBehavior"])
async def test_the_criterias_own_behavior_wins(project: Path, custom: Path, name: str):
    result = await _shown(
        project,
        custom,
        BEHAVIOR,
        {"expectedBehavior": "from the row"},
        {name: "its own"},
    )

    assert (result.error, result.details) == (None, "its own")


@pytest.mark.parametrize("name", ["expected_output", "expectedOutput"])
def test_the_criterias_own_expected_output_wins_in_both(
    project: Path, custom: Path, name: str
):
    details = _details_in_both(
        project,
        _shows(custom, OUTPUT),
        {},
        {name: "its own"},
        expectedOutput="from the row",
    )

    assert details == ["its own", "its own"]


@pytest.mark.parametrize(
    "source, item",
    [
        (OUTPUT, {"expectedOutput": "from the row"}),
        (BEHAVIOR, {"expectedBehavior": "from the row"}),
    ],
)
async def test_the_rows_value_fills_criteria_without_one(
    project: Path, custom: Path, source: tuple[str, str, str], item: dict[str, Any]
):
    result = await _shown(project, custom, source, item)

    assert (result.error, result.details) == (None, "from the row")


@pytest.mark.parametrize("field", ["expected_output", "expected_agent_behavior"])
async def test_a_custom_criteria_field_with_the_same_name_keeps_its_default(
    project: Path, custom: Path, field: str
):
    source = ("base_evaluator", "BaseEvaluationCriteria", field)
    item = {"expectedOutput": "from the row", "expectedBehavior": "from the row"}

    result = await _shown(project, custom, source, item, default={field: "the default"})

    assert (result.error, result.details) == (None, "the default")


@pytest.mark.parametrize("sent, seen", [("Be slow", "Be slow"), (None, "")])
async def test_the_simulation_instructions_reach_the_evaluator(
    project: Path, custom: Path, sent: str | None, seen: str
):
    config = _check(
        custom,
        "simulated",
        "return NumericEvaluationResult(\n"
        "    score=1, details=workload_execution.simulation_instructions\n"
        ")",
    )
    row: dict[str, Any] = {
        "evalItemId": "row",
        "output": {},
        "simulationInstructions": sent,
    }

    results = await _score(project, config, items=[row])

    assert results[("row", "simulated")].details == seen


async def test_a_low_code_judge_can_use_the_agents_model(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("UIPATH_URL", "https://example.com/org/tenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "token")
    config = {
        "id": "judge",
        "name": "Judge",
        "description": "",
        "category": 1,
        "type": 5,
        "prompt": "{{ExpectedOutput}} {{ActualOutput}}",
        "model": "same-as-agent",
        "targetOutputKey": "*",
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-01T00:00:00Z",
    }
    row = {"evalItemId": "row", "output": {"a": 1}, "expectedOutput": {"a": 1}}
    models: list[str] = []

    async def judge(self: Any, prompt: str) -> Any:
        from uipath.eval.models.models import LLMResponse

        models.append(self.model)
        return LLMResponse(score=80, justification="good")

    with patch(
        "uipath.eval.evaluators.legacy_llm_as_judge_evaluator.LegacyLlmAsAJudgeEvaluator._get_llm_response",
        new=judge,
    ):
        results = await _score(project, config, items=[row], agentModel="gpt-5")

    assert results[("row", "judge")].error is None
    assert models == ["gpt-5"]
