import click
import pytest
from pytest_httpx import HTTPXMock

from tests.conftest import FakeJobTokenHost, host_token
from uipath._cli._utils._context import CliContext
from uipath._cli._utils._service_base import ServiceCommandBase


def _context() -> click.Context:
    return click.Context(click.Command("assets"), obj=CliContext())


def test_service_commands_send_the_jobs_current_token(
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    job_token_host: FakeJobTokenHost,
) -> None:
    monkeypatch.setenv("UIPATH_URL", "https://cloud.uipath.com/org/tenant")
    httpx_mock.add_response(json={}, is_reusable=True)
    client = ServiceCommandBase.get_client(_context())

    client.api_client.request("GET", "/orchestrator_/odata/Assets")
    client.api_client.request("GET", "/orchestrator_/odata/Assets")

    assert [r.headers["Authorization"] for r in httpx_mock.get_requests()] == [
        f"Bearer {host_token(1)}",
        f"Bearer {host_token(2)}",
    ]


def test_outside_a_job_service_commands_send_uipath_access_token_first(
    monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock
) -> None:
    monkeypatch.setenv("UIPATH_URL", "https://cloud.uipath.com/org/tenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "auth-token")
    monkeypatch.setenv("UNATTENDED_USER_ACCESS_TOKEN", "unattended-token")
    monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)
    httpx_mock.add_response(json={})
    client = ServiceCommandBase.get_client(_context())

    client.api_client.request("GET", "/orchestrator_/odata/Assets")

    assert httpx_mock.get_requests()[0].headers["Authorization"] == "Bearer auth-token"
