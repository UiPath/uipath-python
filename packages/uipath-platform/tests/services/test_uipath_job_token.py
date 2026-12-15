"""A UiPath() built from a job's environment sends the job's token of each moment and keeps it as its secret."""

import base64
import json
from collections.abc import Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPath
from uipath.platform.common import _job_access_token
from uipath.platform.common._job_access_token import install_job_access_token

JOB_KEY = "job-a"
URL = "https://cloud.uipath.com/org/tenant"
NOW = 1_800_000_000.0


def _jwt(name: str, exp: float) -> str:
    """An unsigned JWT for ``name`` that expires at ``exp`` (epoch seconds)."""
    encoded = (
        base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
        for part in ({"alg": "none"}, {"sub": name, "exp": exp})
    )
    return ".".join([*encoded, "signature"])


START_TOKEN = _jwt("start", NOW + 3600)
HOST_TOKEN = _jwt("host", NOW + 7200)
INTO_THE_LAST_5_MINUTES = 3400


@dataclass
class _Clock:
    wall: float = NOW
    mono: float = 1000.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


@dataclass
class _Host:
    requests: list[str | None] = field(default_factory=list)

    def request(self, scopes: str | None) -> "Future[str]":
        self.requests.append(scopes)
        future: Future[str] = Future()
        future.set_result(HOST_TOKEN)
        return future


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(_job_access_token, "time", clock)
    return clock


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, clock: _Clock) -> Iterator[_Host]:
    """Run as job ``JOB_KEY`` at ``NOW``, started with ``START_TOKEN``; its host answers ``HOST_TOKEN``."""
    monkeypatch.setattr(_job_access_token, "_source", None)
    monkeypatch.setenv("UIPATH_URL", URL)
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", START_TOKEN)
    monkeypatch.delenv("UNATTENDED_USER_ACCESS_TOKEN", raising=False)
    host = _Host()
    uninstall = install_job_access_token(JOB_KEY, host.request)
    yield host
    uninstall()


def _sent_auth(httpx_mock: HTTPXMock) -> list[str]:
    return [request.headers["Authorization"] for request in httpx_mock.get_requests()]


def test_a_request_in_the_last_5_minutes_sends_the_hosts_token_and_keeps_it(
    httpx_mock: HTTPXMock, host: _Host, clock: _Clock
) -> None:
    httpx_mock.add_response(url=f"{URL}/endpoint", json={}, is_reusable=True)
    sdk = UiPath()

    sdk.api_client.request("GET", "/endpoint")
    assert sdk._config.secret == START_TOKEN
    clock.advance(INTO_THE_LAST_5_MINUTES)
    sdk.api_client.request("GET", "/endpoint")

    assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}", f"Bearer {HOST_TOKEN}"]
    assert sdk._config.secret == HOST_TOKEN
    assert host.requests == [None]


async def test_an_async_request_in_the_last_5_minutes_sends_the_hosts_token_and_keeps_it(
    httpx_mock: HTTPXMock, host: _Host, clock: _Clock
) -> None:
    httpx_mock.add_response(url=f"{URL}/endpoint", json={}, is_reusable=True)
    sdk = UiPath()

    await sdk.api_client.request_async("GET", "/endpoint")
    assert sdk._config.secret == START_TOKEN
    clock.advance(INTO_THE_LAST_5_MINUTES)
    await sdk.api_client.request_async("GET", "/endpoint")

    assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}", f"Bearer {HOST_TOKEN}"]
    assert sdk._config.secret == HOST_TOKEN
    assert host.requests == [None]


def test_an_explicit_secret_is_sent_and_kept_as_is(
    httpx_mock: HTTPXMock, host: _Host, clock: _Clock
) -> None:
    httpx_mock.add_response(url=f"{URL}/endpoint", json={}, is_reusable=True)
    sdk = UiPath(secret=START_TOKEN)

    clock.advance(INTO_THE_LAST_5_MINUTES)
    sdk.api_client.request("GET", "/endpoint")

    assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"]
    assert sdk._config.secret == START_TOKEN
    assert host.requests == []
