"""The job's access token: asked from the job's host on every call; the environment's without a host."""

import asyncio
import logging
import os
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any

import anyio
import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPath, UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import (
    _job_access_token,
    get_access_token,
    get_access_token_async,
)
from uipath.platform.common._base_service import BaseService
from uipath.platform.common._job_access_token import (
    follow_job_access_token,
    follow_job_access_token_async,
    install_job_access_token,
)
from uipath.platform.constants import (
    ENV_BASE_URL,
    ENV_JOB_KEY,
    ENV_UIPATH_ACCESS_TOKEN,
    ENV_UNATTENDED_USER_ACCESS_TOKEN,
)
from uipath.platform.errors import SecretMissingError

JOB_KEY = "job-a"
URL = "https://cloud.uipath.com/org/tenant"
START_TOKEN = "start-token"

HOST_CANNOT_ISSUE = [
    "UiPath.Ipc.MethodNotFoundException",
    "UiPath.Ipc.EndpointNotFoundException",
    "System.NotSupportedException",
]


class HostError(Exception):
    """An error the host answered with, named by its .NET type."""

    def __init__(self, type_name: str) -> None:
        super().__init__(type_name)
        self.type_name = type_name


_hosts: list["FakeHost"] = []


@dataclass
class FakeHost:
    """A job's host: answers its n-th token request with ``host-token-n``, or with ``answer(scopes)`` when set; leaves requests pending when ``silent``."""

    answer: Callable[[str | None], Any] | None = None
    silent: bool = False
    requests: list[str | None] = field(default_factory=list)
    pending: list["Future[Any]"] = field(default_factory=list)

    def __post_init__(self) -> None:
        _hosts.append(self)

    def request(self, scopes: str | None) -> "Future[Any]":
        self.requests.append(scopes)
        future: Future[Any] = Future()
        if self.silent:
            self.pending.append(future)
            return future
        try:
            n = len(self.requests)
            future.set_result(self.answer(scopes) if self.answer else f"host-token-{n}")
        except Exception as e:
            future.set_exception(e)
        return future


def _raise(error: Exception) -> Callable[[str | None], Any]:
    def answer(scopes: str | None) -> Any:
        raise error

    return answer


@pytest.fixture(autouse=True)
def no_job(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start with no host and no token; undo any host a test installs."""
    monkeypatch.setattr(_job_access_token, "_source", None)
    for name in (
        ENV_JOB_KEY,
        ENV_UIPATH_ACCESS_TOKEN,
        ENV_UNATTENDED_USER_ACCESS_TOKEN,
    ):
        monkeypatch.delenv(name, raising=False)
    yield
    for host in _hosts:
        for future in host.pending:
            future.cancel()
    _hosts.clear()


@pytest.fixture
def job_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as job ``JOB_KEY``, started with ``START_TOKEN`` in UIPATH_ACCESS_TOKEN."""
    monkeypatch.setenv(ENV_JOB_KEY, JOB_KEY)
    monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, START_TOKEN)


@pytest.fixture
def host(job_env: None) -> FakeHost:
    """The host of job ``JOB_KEY``, installed."""
    host = FakeHost()
    install_job_access_token(JOB_KEY, host.request)
    return host


@pytest.fixture
def short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.01)


Ask = Callable[..., str]


@pytest.fixture(params=["sync", "async"])
def ask(request: pytest.FixtureRequest) -> Ask:
    """get_access_token, or its async twin run to completion."""
    if request.param == "sync":
        return get_access_token

    def ask_async(*args: Any) -> str:
        return asyncio.run(get_access_token_async(*args))

    return ask_async


Follow = Callable[[str], str]


@pytest.fixture(params=["sync", "async"])
def follow(request: pytest.FixtureRequest) -> Follow:
    """follow_job_access_token, or its async twin run to completion."""
    if request.param == "sync":
        return follow_job_access_token

    def follow_async(token: str) -> str:
        return asyncio.run(follow_job_access_token_async(token))

    return follow_async


class TestGetAccessTokenWithoutAHost:
    def test_the_unattended_token_wins_over_the_access_token(
        self, ask: Ask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UNATTENDED_USER_ACCESS_TOKEN, "unattended")
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "access")

        assert ask() == "unattended"

    def test_the_access_token_answers_when_the_unattended_one_is_blank(
        self, ask: Ask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UNATTENDED_USER_ACCESS_TOKEN, "")
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "access")

        assert ask("OR.Jobs") == "access"

    def test_no_token_in_the_environment_raises_secret_missing(self, ask: Ask) -> None:
        with pytest.raises(SecretMissingError):
            ask()

    def test_non_string_scopes_raise_type_error(
        self, ask: Ask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "access")

        with pytest.raises(TypeError):
            ask(["OR.Jobs"])


class TestAHost:
    def test_each_call_returns_the_answer_to_its_own_request(
        self, ask: Ask, host: FakeHost
    ) -> None:
        tokens = [ask(), ask("OR.Jobs OR.Assets"), ask(""), ask("  ")]

        assert tokens == [f"host-token-{n}" for n in (1, 2, 3, 4)]
        assert host.requests == [None, "OR.Jobs OR.Assets", None, None]

    @pytest.mark.parametrize(
        "error",
        [HostError("System.UnauthorizedAccessException"), ConnectionError("gone")],
    )
    def test_a_host_error_raises_and_the_next_call_asks_again(
        self, ask: Ask, host: FakeHost, error: Exception
    ) -> None:
        host.answer = _raise(error)

        with pytest.raises(type(error)) as raised:
            ask()

        assert raised.value is error
        host.answer = None
        assert ask() == "host-token-2"

    @pytest.mark.parametrize("answer", ["", None, 42])
    def test_an_answer_without_a_token_raises_runtime_error(
        self, ask: Ask, host: FakeHost, answer: object
    ) -> None:
        host.answer = lambda scopes: answer

        with pytest.raises(RuntimeError, match="no token"):
            ask()

    def test_non_string_scopes_raise_type_error_without_asking(
        self, ask: Ask, host: FakeHost
    ) -> None:
        with pytest.raises(TypeError):
            ask(["OR.Jobs"])

        assert host.requests == []

    @pytest.mark.parametrize("scopes", [None, "OR.Jobs"])
    def test_the_async_twin_asks_the_host_under_trio(
        self, host: FakeHost, scopes: str | None
    ) -> None:
        assert anyio.run(get_access_token_async, scopes, backend="trio") == (
            "host-token-1"
        )
        assert host.requests == [scopes]


@pytest.mark.usefixtures("short_timeout")
class TestAHostThatDoesNotAnswerInTime:
    @pytest.mark.parametrize("scopes", [None, "OR.Jobs"])
    def test_the_call_raises_timeout_and_its_request_is_cancelled(
        self, ask: Ask, job_env: None, scopes: str | None
    ) -> None:
        host = FakeHost(silent=True)
        install_job_access_token(JOB_KEY, host.request)

        with pytest.raises(TimeoutError):
            ask(scopes)

        assert host.pending[0].cancelled()


class TestAHostThatCannotIssueTokens:
    @pytest.mark.parametrize("type_name", HOST_CANNOT_ISSUE)
    def test_the_environments_token_answers(
        self, ask: Ask, host: FakeHost, type_name: str
    ) -> None:
        host.answer = _raise(HostError(type_name))

        assert [ask(), ask("OR.Jobs")] == [START_TOKEN] * 2
        assert host.requests == [None, "OR.Jobs"]

    def test_the_next_call_asks_it_again(self, ask: Ask, host: FakeHost) -> None:
        host.answer = _raise(HostError("UiPath.Ipc.MethodNotFoundException"))
        assert ask() == START_TOKEN

        host.answer = None

        assert ask() == "host-token-2"

    def test_with_no_token_in_the_environment_it_raises_secret_missing(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host.answer = _raise(HostError("System.NotSupportedException"))
        monkeypatch.delenv(ENV_UIPATH_ACCESS_TOKEN)

        with pytest.raises(SecretMissingError):
            ask()


class TestWhichHostIsAsked:
    def test_a_host_of_another_job_is_not_asked(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_JOB_KEY, "job-b")
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "job-b-token")

        assert ask() == "job-b-token"
        assert host.requests == []

    def test_outside_any_job_the_host_is_not_asked(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(ENV_JOB_KEY)

        assert ask() == START_TOKEN
        assert host.requests == []

    def test_an_uninstalled_host_is_not_asked(self, ask: Ask, job_env: None) -> None:
        host = FakeHost()
        uninstall = install_job_access_token(JOB_KEY, host.request)

        uninstall()

        assert ask() == START_TOKEN
        assert host.requests == []

    def test_a_stale_uninstall_leaves_a_newer_host_in_place(
        self, ask: Ask, job_env: None
    ) -> None:
        old, new = (
            FakeHost(answer=lambda scopes: "old"),
            FakeHost(answer=lambda scopes: "new"),
        )
        uninstall_old = install_job_access_token(JOB_KEY, old.request)
        install_job_access_token(JOB_KEY, new.request)

        uninstall_old()

        assert ask() == "new"
        assert old.requests == []


class TestAForkedChild:
    def test_forgets_the_host_and_answers_from_its_environment(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        held_by_another_thread = _job_access_token._source_lock
        monkeypatch.setattr(_job_access_token, "_source_lock", held_by_another_thread)
        held_by_another_thread.acquire()
        try:
            _job_access_token._forget_in_forked_child()

            assert ask() == START_TOKEN
            assert not _job_access_token._source_lock.locked()
        finally:
            held_by_another_thread.release()
        assert host.requests == []

    def test_a_real_fork_answers_from_its_environment(self, host: FakeHost) -> None:
        if sys.platform == "win32":
            pytest.skip("Windows has no fork")
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.write(write, get_access_token().encode())
            finally:
                os._exit(0)
        os.close(write)
        with os.fdopen(read, "rb") as from_child:
            answer = from_child.read().decode()
        os.waitpid(pid, 0)

        assert answer == START_TOKEN
        assert host.requests == []


class TestFollowJobAccessToken:
    def test_the_starting_token_is_exchanged_for_the_hosts_answer_on_each_call(
        self, follow: Follow, host: FakeHost
    ) -> None:
        assert [follow(START_TOKEN), follow(START_TOKEN)] == [
            "host-token-1",
            "host-token-2",
        ]
        assert host.requests == [None, None]

    def test_any_other_token_is_kept_without_asking(
        self, follow: Follow, host: FakeHost
    ) -> None:
        assert follow("someone-elses-token") == "someone-elses-token"
        assert host.requests == []

    def test_the_starting_token_is_the_one_in_the_environment_at_install(
        self, follow: Follow, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "set-later")

        assert follow("set-later") == "set-later"
        assert host.requests == []
        assert follow(START_TOKEN) == "host-token-1"

    def test_without_a_host_the_token_is_kept(
        self, follow: Follow, job_env: None
    ) -> None:
        assert follow(START_TOKEN) == START_TOKEN

    @pytest.mark.parametrize(
        "answer",
        [
            _raise(HostError("System.UnauthorizedAccessException")),
            _raise(ConnectionError("gone")),
            lambda scopes: "",
        ],
        ids=["host error", "connection error", "empty answer"],
    )
    def test_a_failed_request_keeps_the_token(
        self, follow: Follow, host: FakeHost, answer: Callable[[str | None], Any]
    ) -> None:
        host.answer = answer

        assert follow(START_TOKEN) == START_TOKEN

    @pytest.mark.usefixtures("short_timeout")
    def test_a_host_that_does_not_answer_in_time_keeps_the_token(
        self, follow: Follow, job_env: None
    ) -> None:
        host = FakeHost(silent=True)
        install_job_access_token(JOB_KEY, host.request)

        assert follow(START_TOKEN) == START_TOKEN
        assert host.pending[0].cancelled()

    def test_a_failure_is_logged_as_a_warning_without_the_token(
        self, follow: Follow, host: FakeHost, caplog: pytest.LogCaptureFixture
    ) -> None:
        host.answer = _raise(HostError("System.UnauthorizedAccessException"))
        caplog.set_level(logging.DEBUG, logger=_job_access_token.__name__)

        follow(START_TOKEN)

        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (
                logging.WARNING,
                "Could not get the job's current access token (HostError: "
                "System.UnauthorizedAccessException); sending the token it had.",
            )
        ]
        assert START_TOKEN not in caplog.text


@pytest.fixture
def url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/endpoint"


@pytest.fixture
def job_config(base_url: str, org: str, tenant: str) -> UiPathApiConfig:
    """A config UiPath() builds from the environment of job ``JOB_KEY``."""
    return UiPathApiConfig(
        base_url=f"{base_url}{org}{tenant}",
        secret=START_TOKEN,
        secret_from_environment=True,
        environment_job_key=JOB_KEY,
    )


def _sent_auth(httpx_mock: HTTPXMock) -> list[str]:
    return [request.headers["Authorization"] for request in httpx_mock.get_requests()]


class TestClientFromTheJobsEnvironment:
    @pytest.mark.anyio
    async def test_each_request_sends_the_hosts_answer(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={}, is_reusable=True)
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer host-token-1", "Bearer host-token-2"]
        assert host.requests == [None, None]

    @pytest.mark.anyio
    async def test_a_failed_request_sends_the_last_token_sent(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={}, is_reusable=True)
        service = BaseService(config=job_config, execution_context=execution_context)
        service.request("GET", "/endpoint")
        host.answer = _raise(HostError("System.UnauthorizedAccessException"))

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer host-token-1"] * 3

    @pytest.mark.anyio
    async def test_a_client_kept_from_an_earlier_run_of_the_job_sends_the_hosts_answer(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={}, is_reusable=True)
        job_config.secret = "earlier-run-token"
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer host-token-1", "Bearer host-token-2"]

    @pytest.mark.anyio
    async def test_a_client_built_for_another_job_never_asks(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        httpx_mock.add_response(url=url, json={}, is_reusable=True)
        service = BaseService(config=job_config, execution_context=execution_context)
        monkeypatch.setenv(ENV_JOB_KEY, "job-b")
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "job-b-token")
        other = FakeHost()
        install_job_access_token("job-b", other.request)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"] * 2
        assert other.requests == []

    @pytest.mark.anyio
    async def test_a_client_given_an_explicit_secret_never_asks(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={}, is_reusable=True)
        job_config.secret_from_environment = False
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"] * 2
        assert host.requests == []


class TestUiPathFactory:
    @pytest.mark.anyio
    async def test_a_client_from_the_jobs_environment_sends_the_hosts_answer_and_keeps_it(
        self, httpx_mock: HTTPXMock, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_BASE_URL, URL)
        httpx_mock.add_response(url=f"{URL}/endpoint", json={}, is_reusable=True)
        sdk = UiPath()
        assert host.requests == [], "building the client asks the host nothing"

        sdk.api_client.request("GET", "/endpoint")
        assert sdk._config.secret == "host-token-1"
        await sdk.api_client.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer host-token-1", "Bearer host-token-2"]
        assert sdk._config.secret == "host-token-2"

    def test_a_client_given_an_explicit_secret_never_asks(
        self, httpx_mock: HTTPXMock, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_BASE_URL, URL)
        httpx_mock.add_response(url=f"{URL}/endpoint", json={})
        sdk = UiPath(secret=START_TOKEN)

        sdk.api_client.request("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"]
        assert sdk._config.secret == START_TOKEN
        assert host.requests == []
