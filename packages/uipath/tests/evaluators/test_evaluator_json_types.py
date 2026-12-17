"""Keep the committed evaluators_types/*.json in step with the evaluator models."""

import json
from pathlib import Path

from uipath.eval.evaluators_types import generate_types
from uipath.eval.evaluators_types.generate_types import generate_evaluator_json_types

TYPES_DIR = Path(generate_types.__file__).parent
REGENERATE = "run `python -m uipath.eval.evaluators_types.generate_types` and commit"


def test_committed_json_types_match_the_models() -> None:
    generated = generate_evaluator_json_types()
    on_disk = {path.stem: path for path in TYPES_DIR.glob("*.json")}

    assert sorted(on_disk) == sorted(generated), REGENERATE
    for name, json_type in generated.items():
        committed = json.loads(on_disk[name].read_text())
        # Round-trip so tuples and other Python types compare as JSON.
        assert committed == json.loads(json.dumps(json_type)), (
            f"{name}.json is stale: {REGENERATE}"
        )
