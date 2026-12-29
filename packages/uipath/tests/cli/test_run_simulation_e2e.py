"""``uipath run --simulation`` on real projects; only the HTTP calls are faked."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pytest_httpx import HTTPXMock

from uipath._cli import cli

BASE_URL = "https://example.com/org/tenant"
SIMULATE_URL = f"{BASE_URL}/agentsruntime_/api/execution/simulations/simulate-component"
START_JOBS_URL = (
    f"{BASE_URL}/orchestrator_/odata/Jobs/UiPath.Server.Configuration.OData.StartJobs"
)
SAMPLE = Path(__file__).parents[2] / "samples" / "simulate-component-agent"

CALLER = """
from uipath.eval.mocks import get_child_simulation, mockable
from uipath.platform import UiPath


@mockable(name="Sum_Agent", passes_child_simulations=True)
async def sum_agent(a: int, b: int) -> str:
    job = await UiPath().processes.invoke_async(
        "SumAgent", {"a": a, "b": b}, simulation=get_child_simulation("Sum_Agent")
    )
    return job.key


async def main() -> dict[str, str]:
    return {"job": await sum_agent(1, 2)}
"""


@pytest.fixture(autouse=True)
def project_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIPATH_URL", BASE_URL)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "test")
    monkeypatch.setenv("UIPATH_TRACING_ENABLED", "false")
    monkeypatch.chdir(tmp_path)


def _run(runner: CliRunner, inputs: str, simulation: str) -> dict[str, Any]:
    result = runner.invoke(
        cli,
        [
            "run",
            "main",
            inputs,
            "--simulation",
            simulation,
            "--output-file",
            "out.json",
        ],
    )
    assert result.exit_code == 0, result.output
    return json.loads(Path("out.json").read_text(encoding="utf-8"))


def test_every_tool_of_the_sample_is_simulated(
    runner: CliRunner, httpx_mock: HTTPXMock, tmp_path: Path
) -> None:
    for name in ("main.py", "uipath.json"):
        shutil.copy(SAMPLE / name, tmp_path)
    current = {
        "city": "London",
        "temperature": -3.5,
        "condition": "snow",
        "humidity": 90,
    }
    day = {"date": "2026-01-01", "high": 1.0, "low": -4.0, "condition": "snow"}
    for output in (current, [day]):
        httpx_mock.add_response(
            method="POST",
            url=SIMULATE_URL,
            json={"status": 1, "simulatedOutput": output},
        )

    report = _run(
        runner,
        (SAMPLE / "input.json").read_text(encoding="utf-8"),
        (SAMPLE / "simulation.json").read_text(encoding="utf-8"),
    )

    assert report["current"] == current
    assert report["forecast"] == [day]
    assert "Alerts: high humidity, freezing temperatures." in report["summary"]
    weather, forecast = (json.loads(r.content) for r in httpx_mock.get_requests())
    assert weather["componentId"] == "get_current_weather"
    assert weather["input"] == {"city": "London"}
    assert "humidity" in weather["outputSchema"]["properties"]
    assert forecast["componentId"] == "get_forecast"
    assert forecast["input"] == {"city": "London", "days": 3}


def test_a_called_agent_is_started_with_its_own_simulations(
    runner: CliRunner, httpx_mock: HTTPXMock, tmp_path: Path
) -> None:
    (tmp_path / "main.py").write_text(CALLER, encoding="utf-8")
    (tmp_path / "uipath.json").write_text(
        json.dumps({"functions": {"main": "main.py:main"}}), encoding="utf-8"
    )
    child = {"componentId": "AddNumbers", "simulationStrategy": 1, "mockValue": 70}
    httpx_mock.add_response(
        method="POST",
        url=START_JOBS_URL,
        json={"value": [{"Key": "job-key", "State": "Pending", "Id": 1}]},
    )

    output = _run(
        runner,
        "{}",
        json.dumps(
            {"components": [{"componentId": "Sum Agent", "childSimulations": [child]}]}
        ),
    )

    assert output == {"job": "job-key"}
    (request,) = httpx_mock.get_requests()
    start_info = json.loads(request.content)["startInfo"]
    assert json.loads(start_info["InputArguments"]) == {"a": 1, "b": 2}
    properties = json.loads(start_info["FpsProperties"])
    assert json.loads(properties["simulations"]) == {
        "enabled": True,
        "components": [child],
    }
