import click
import httpx
import pytest
from pytest_httpx import HTTPXMock

from tests.conftest import HOST_TOKEN, START_TOKEN, FakeClock, FakeJobTokenHost
from uipath._cli._utils._context import CliContext
from uipath._cli._utils._service_base import ServiceCommandBase


def _context() -> click.Context:
    return click.Context(click.Command("assets"), obj=CliContext())


def test_service_commands_send_the_jobs_current_token(
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    job_token_host: FakeJobTokenHost,
    job_clock: FakeClock,
) -> None:
    monkeypatch.setenv("UIPATH_URL", "https://cloud.uipath.com/org/tenant")
    bearers: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        bearers.append(request.headers["Authorization"])
        return httpx.Response(200, json={})

    httpx_mock.add_callback(record, is_reusable=True)
    client = ServiceCommandBase.get_client(_context())

    client.api_client.request("GET", "/orchestrator_/odata/Assets")
    job_clock.advance(3400)
    client.api_client.request("GET", "/orchestrator_/odata/Assets")

    assert bearers == [f"Bearer {START_TOKEN}", f"Bearer {HOST_TOKEN}"]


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


@pytest.mark.parametrize("access_token", [None, ""])
def test_service_commands_without_uipath_access_token_ask_to_authenticate(
    monkeypatch: pytest.MonkeyPatch, access_token: str | None
) -> None:
    monkeypatch.setenv("UIPATH_URL", "https://cloud.uipath.com/org/tenant")
    monkeypatch.setenv("UNATTENDED_USER_ACCESS_TOKEN", "unattended-token")
    if access_token is None:
        monkeypatch.delenv("UIPATH_ACCESS_TOKEN", raising=False)
    else:
        monkeypatch.setenv("UIPATH_ACCESS_TOKEN", access_token)

    with pytest.raises(click.ClickException, match="Authentication required"):
        ServiceCommandBase.get_client(_context())
