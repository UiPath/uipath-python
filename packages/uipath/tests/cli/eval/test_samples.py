"""The eval files that ship with the samples still load."""

from pathlib import Path

import pytest

from uipath.eval.helpers import EvalHelpers
from uipath.eval.mocks._types import SimulationConfig

SAMPLES = Path(__file__).parents[3] / "samples"
EVAL_SETS = sorted(SAMPLES.glob("*/evaluations/eval-sets/*.json"))
SIMULATIONS = sorted(SAMPLES.glob("*/simulation.json"))


def _id(path: Path) -> str:
    return str(path.relative_to(SAMPLES))


def test_samples_are_found() -> None:
    assert EVAL_SETS and SIMULATIONS


@pytest.mark.parametrize("path", EVAL_SETS, ids=_id)
async def test_sample_eval_set_loads_with_its_evaluators(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # LLM judges read these when they are created; nothing is sent.
    monkeypatch.setenv("UIPATH_URL", "https://example.com/org/tenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "test")

    eval_set, _ = EvalHelpers.load_eval_set(str(path))
    evaluators = await EvalHelpers.load_evaluators(str(path), eval_set, "gpt-4o")

    assert eval_set.evaluations
    known = {evaluator.id for evaluator in evaluators}
    for item in eval_set.evaluations:
        assert set(item.evaluation_criterias) <= known, item.name


@pytest.mark.parametrize("path", SIMULATIONS, ids=_id)
def test_sample_simulation_is_valid(path: Path) -> None:
    config = SimulationConfig.model_validate_json(path.read_text(encoding="utf-8"))

    assert config.enabled
    assert config.components or config.tools_to_simulate
