"""Run `uipath debug` once per scenario and save how each run ended."""

import json
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
RESULTS = ROOT / "__uipath" / "output.json"

LOW_CODE = ("low_code", "agent.json")
CODED = ("coded", "main")

OTHER_MODEL = "gpt-4.1-2025-04-14"
NEW_MEMORY = {
    "enabled": True,
    "searchMode": "semantic",
    "resultCount": 7,
    "threshold": 0.8,
}

# name: (project, overrides as JSON or raw text or None, more arguments)
SCENARIOS: dict[str, tuple[tuple[str, str], Any, list[str]]] = {
    "no_overrides": (LOW_CODE, None, []),
    "empty_object": (LOW_CODE, {}, []),
    "model": (LOW_CODE, {"model": OTHER_MODEL}, []),
    "temperature": (LOW_CODE, {"temperature": 0.7}, []),
    "temperature_zero": (LOW_CODE, {"temperature": 0}, []),
    "same_as_agent": (
        LOW_CODE,
        {
            "model": "same-as-agent",
            "temperature": "same-as-agent",
            "agentMemory": {
                "enabled": True,
                "searchMode": "same-as-agent",
                "resultCount": "same-as-agent",
                "threshold": "same-as-agent",
            },
        },
        [],
    ),
    "memory_off": (LOW_CODE, {"agentMemory": {"enabled": False}}, []),
    "memory_partial": (
        LOW_CODE,
        {"agentMemory": {"enabled": True, "resultCount": 5}},
        [],
    ),
    "everything_with_simulation": (
        LOW_CODE,
        {"model": OTHER_MODEL, "temperature": 0.7, "agentMemory": NEW_MEMORY},
        [
            "--simulation",
            '{"enabled": true, "instructions": "", "toolsToSimulate": [{"name": "t"}]}',
        ],
    ),
    "model_the_gateway_does_not_have": (LOW_CODE, {"model": "no-such-model"}, []),
    "invalid_json": (LOW_CODE, "{ not json }", []),
    "empty_value": (LOW_CODE, "", []),
    "unknown_key": (LOW_CODE, {"modelName": OTHER_MODEL}, []),
    "memory_without_enabled": (LOW_CODE, {"agentMemory": {"resultCount": 5}}, []),
    "memory_not_a_number": (
        LOW_CODE,
        {"agentMemory": {"enabled": True, "threshold": "high"}},
        [],
    ),
    "coded_no_overrides": (CODED, None, []),
    "coded_model": (CODED, {"model": OTHER_MODEL}, []),
    "coded_temperature": (CODED, {"temperature": 0}, []),
    "coded_memory_on": (CODED, {"agentMemory": {"enabled": True}}, []),
    "coded_memory_off": (CODED, {"agentMemory": {"enabled": False}}, []),
}


def run(project: tuple[str, str], overrides: Any, arguments: list[str]) -> dict:
    """Run one scenario in its own process, as the robot does."""
    folder, entrypoint = project
    output_file = ROOT / folder / "__uipath" / "output.json"
    output_file.unlink(missing_ok=True)

    command = ["uipath", "debug", entrypoint, '{"question": "Reply with the word ok."}']
    command += ["--attach", "none", *arguments]
    if overrides is not None:
        text = overrides if isinstance(overrides, str) else json.dumps(overrides)
        command += ["--overrides", text]
    process = subprocess.run(
        command,
        cwd=ROOT / folder,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=180,
    )
    return {
        "exitCode": process.returncode,
        "log": process.stdout,
        "result": json.loads(output_file.read_text()) if output_file.exists() else None,
    }


def main() -> None:
    results = {}
    for name, scenario in SCENARIOS.items():
        results[name] = run(*scenario)
        print(f"{name}: exit code {results[name]['exitCode']}", flush=True)
    RESULTS.parent.mkdir(exist_ok=True)
    RESULTS.write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
