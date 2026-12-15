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


@pytest.mark.parametrize("access_token", [None, ""])
def test_service_commands_without_a_token_ask_to_authenticate(
    monkeypatch: pytest.MonkeyPatch, access_token: str | None
) -> None:
    monkeypatch.setenv("UIPATH_URL", "https://cloud.uipath.com/org/tenant")
    monkeypatch.delenv("UNATTENDED_USER_ACCESS_TOKEN", raising=False)
    if access_token is None:
        monkeypatch.delenv("UIPATH_ACCESS_TOKEN", raising=False)
    else:
        monkeypatch.setenv("UIPATH_ACCESS_TOKEN", access_token)

    with pytest.raises(click.ClickException, match="Authentication required"):
        ServiceCommandBase.get_client(_context())
