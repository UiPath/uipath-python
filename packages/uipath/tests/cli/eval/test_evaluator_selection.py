"""Run-scoped evaluator selection must not change the persisted evaluation set."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from click.testing import CliRunner

from uipath._cli.cli_eval import eval as eval_command
from uipath._cli.middlewares import MiddlewareResult
from uipath.eval.helpers import EvalHelpers


@pytest.fixture
def mixed_set(tmp_path: Path) -> Path:
    sets = tmp_path / "evaluations" / "eval-sets"
    evaluators = sets.parent / "evaluators"
    sets.mkdir(parents=True)
    evaluators.mkdir()
    for evaluator_id in ("output", "other"):
        (evaluators / f"{evaluator_id}.json").write_text(
            json.dumps(
                {
                    "version": "1.0",
                    "id": evaluator_id,
                    "evaluatorTypeId": "uipath-exact-match",
                    "evaluatorConfig": {
                        "name": evaluator_id,
                        "targetOutputKey": "*",
                        "defaultEvaluationCriteria": {"expectedOutput": {"ok": True}},
                    },
                }
            )
        )
    path = sets / "mixed.json"
    path.write_text(
        json.dumps(
            {
                "version": "1.0",
                "id": "mixed",
                "name": "Mixed evaluators",
                "evaluatorRefs": ["output", "other"],
                "evaluations": [],
            }
        )
    )
    return path


async def test_manual_load_keeps_all_saved_evaluators(mixed_set: Path) -> None:
    loaded, path = EvalHelpers.load_eval_set(str(mixed_set))
    evaluators = await EvalHelpers.load_evaluators(path, loaded)
    assert {e.id for e in evaluators} == {"output", "other"}


@pytest.mark.parametrize("weighted", [False, True])
async def test_selection_limits_real_loader_and_preserves_file(
    mixed_set: Path, weighted: bool
) -> None:
    if weighted:
        data = json.loads(mixed_set.read_text())
        data["evaluatorConfigs"] = [
            {"ref": "output", "weight": 3},
            {"ref": "other", "weight": 7},
        ]
        mixed_set.write_text(json.dumps(data))
    before = mixed_set.read_bytes()
    loaded, path = EvalHelpers.load_eval_set(str(mixed_set), evaluator_ids=["output"])
    evaluators = await EvalHelpers.load_evaluators(path, loaded)
    assert [e.id for e in evaluators] == ["output"]
    assert loaded.evaluator_refs == ["output"]
    if weighted:
        assert [(e.ref, e.weight) for e in loaded.evaluator_configs] == [("output", 3)]
    assert mixed_set.read_bytes() == before
    manual, path = EvalHelpers.load_eval_set(str(mixed_set))
    assert {e.id for e in await EvalHelpers.load_evaluators(path, manual)} == {
        "output",
        "other",
    }


async def test_excluded_invalid_evaluator_is_not_instantiated(mixed_set: Path) -> None:
    (mixed_set.parent.parent / "evaluators" / "other.json").write_text(
        json.dumps({"id": "other", "version": "1.0", "evaluatorTypeId": "invalid"})
    )
    loaded, path = EvalHelpers.load_eval_set(str(mixed_set), evaluator_ids=["output"])
    assert [e.id for e in await EvalHelpers.load_evaluators(path, loaded)] == ["output"]
    manual, path = EvalHelpers.load_eval_set(str(mixed_set))
    with pytest.raises(ValueError, match="Failed to create evaluator"):
        await EvalHelpers.load_evaluators(path, manual)


@pytest.mark.parametrize("selection", [[], ["missing"], [""], [1], "output", {}])
def test_invalid_selection_fails_without_rewriting_set(
    mixed_set: Path, selection: Any
) -> None:
    before = mixed_set.read_bytes()
    with pytest.raises(ValueError, match="evaluator"):
        EvalHelpers.load_eval_set(str(mixed_set), evaluator_ids=selection)
    assert mixed_set.read_bytes() == before


def test_configs_take_precedence_over_stale_refs(mixed_set: Path) -> None:
    data = json.loads(mixed_set.read_text())
    data["evaluatorConfigs"] = [{"ref": "output", "weight": 3}]
    mixed_set.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Unknown evaluator"):
        EvalHelpers.load_eval_set(str(mixed_set), evaluator_ids=["other"])


def test_cli_exposes_run_scoped_selector() -> None:
    result = CliRunner().invoke(eval_command, ["--help"])
    assert result.exit_code == 0
    assert "--evaluator-ids" in result.output


def test_cli_selection_reaches_real_loader(
    mixed_set: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(mixed_set.parent.parent.parent)
    monkeypatch.delenv("UIPATH_PROJECT_ID", raising=False)
    Path("uipath.json").write_text(json.dumps({"functions": {"agent": "main.py:main"}}))
    runtime = Mock()
    runtime.get_schema = AsyncMock(
        return_value=Mock(metadata=None, input_schema=None, output_schema=None)
    )
    runtime.dispose = AsyncMock()
    factory = Mock()
    factory.discover_entrypoints.return_value = ["agent"]
    factory.get_settings = AsyncMock(return_value=None)
    factory.new_runtime = AsyncMock(return_value=runtime)
    factory.dispose = AsyncMock()
    before = mixed_set.read_bytes()
    with (
        patch(
            "uipath._cli.cli_eval.Middlewares.next",
            return_value=MiddlewareResult(
                should_continue=True,
                error_message=None,
                should_include_stacktrace=False,
            ),
        ),
        patch(
            "uipath._cli.cli_eval.UiPathRuntimeFactoryRegistry.get",
            return_value=factory,
        ),
        patch("uipath._cli.cli_eval.setup_reporting_prereq", return_value=False),
        patch(
            "uipath._cli.cli_eval.evaluate", new=AsyncMock(return_value=None)
        ) as evaluate,
    ):
        result = CliRunner().invoke(
            eval_command,
            ["agent", str(mixed_set), "--evaluator-ids", '["output"]'],
        )
    assert result.exit_code == 0, result.output
    evaluate.assert_awaited_once()
    assert evaluate.await_args is not None
    context = evaluate.await_args.args[2]
    assert [e.id for e in context.evaluators] == ["output"]
    assert mixed_set.read_bytes() == before


async def test_legacy_set_selection_survives_migration(mixed_set: Path) -> None:
    data = json.loads(mixed_set.read_text())
    del data["version"]
    data.update(
        fileName="mixed.json",
        createdAt="2026-01-01T00:00:00Z",
        updatedAt="2026-01-01T00:00:00Z",
    )
    mixed_set.write_text(json.dumps(data))
    before = mixed_set.read_bytes()
    loaded, path = EvalHelpers.load_eval_set(str(mixed_set), evaluator_ids=["output"])
    assert [e.id for e in await EvalHelpers.load_evaluators(path, loaded)] == ["output"]
    assert mixed_set.read_bytes() == before
