"""The tool simulator is told which tools ``uipath run`` and ``uipath debug`` called before."""

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pytest_httpx import HTTPXMock

from uipath._cli import cli

BASE_URL = "https://example.com/org/tenant"
SIMULATE_URL = f"{BASE_URL}/agentsruntime_/api/execution/simulations/simulate-component"

AGENT = """
import asyncio

from uipath.eval.mocks import mockable
from uipath.tracing import traced


@traced(name="find_customer")
def find_customer(email: str) -> str:
    return "customer-7"


@traced(name="get_order")
@mockable(name="get_order")
async def get_order(customer: str) -> str:
    raise AssertionError("the real tool was called")


@traced(name="refund")
@mockable(name="refund")
async def refund(order: str) -> str:
    raise AssertionError("the real tool was called")


async def main() -> dict[str, str]:
    customer = await asyncio.to_thread(find_customer, "a@example.com")
    order = await get_order(customer)
    return {"refund": await refund(order)}
"""

SIMULATION = json.dumps(
    {
        "components": [
            {"componentId": name, "simulationStrategy": 0}
            for name in ("get_order", "refund")
        ]
    }
)


@pytest.fixture(autouse=True)
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIPATH_URL", BASE_URL)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "test")
    monkeypatch.setenv("UIPATH_TRACING_ENABLED", "false")
    monkeypatch.delenv("UIPATH_PROJECT_ID", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "main.py").write_text(AGENT, encoding="utf-8")
    (tmp_path / "uipath.json").write_text(
        json.dumps({"functions": {"main": "main.py:main"}}), encoding="utf-8"
    )


def _histories(runner: CliRunner, httpx_mock: HTTPXMock, *args: str) -> dict[str, Any]:
    """Run the agent and return the history each simulated tool was sent."""
    for output in ("order-42", "refunded"):
        httpx_mock.add_response(
            method="POST",
            url=SIMULATE_URL,
            json={"status": 1, "simulatedOutput": output},
        )
    result = runner.invoke(cli, [*args, "--output-file", "out.json"])
    assert result.exit_code == 0, result.output
    assert json.loads(Path("out.json").read_text(encoding="utf-8")) == {
        "refund": "refunded"
    }
    requests = [json.loads(r.content) for r in httpx_mock.get_requests()]
    return {r["componentId"]: r.get("executionHistory") for r in requests}


def _assert_history(histories: dict[str, Any]) -> None:
    find_customer = (
        'Function: find_customer\nInput: {"email": "a@example.com"}\n'
        'Output: "customer-7"\n'
    )
    get_order = (
        'Function: get_order\nInput: {"customer": "customer-7"}\nOutput: "order-42"\n'
    )
    assert histories == {
        "get_order": find_customer,
        "refund": f"{find_customer}\n{get_order}",
    }


@pytest.mark.parametrize("job_id", [None, "6f1d2c1e-0000-0000-0000-000000000001"])
def test_run_sends_the_earlier_tool_calls(
    runner: CliRunner,
    httpx_mock: HTTPXMock,
    monkeypatch: pytest.MonkeyPatch,
    job_id: str | None,
) -> None:
    if job_id:
        monkeypatch.setenv("UIPATH_JOB_KEY", job_id)

    _assert_history(
        _histories(runner, httpx_mock, "run", "main", "{}", "--simulation", SIMULATION)
    )


@pytest.mark.parametrize("from_file", [False, True])
def test_debug_sends_the_earlier_tool_calls(
    runner: CliRunner, httpx_mock: HTTPXMock, from_file: bool
) -> None:
    args = ["debug", "main", "{}", "--attach", "none"]
    if from_file:
        Path("simulation.json").write_text(SIMULATION, encoding="utf-8")
    else:
        args += ["--simulation", SIMULATION]

    _assert_history(_histories(runner, httpx_mock, *args))
