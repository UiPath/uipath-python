"""The job's access token: asked from the job's host on each call, the environment's otherwise."""

import asyncio
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any

import anyio
import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPath, UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import (
    _job_access_token,
    _token_renewal,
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
START_TOKEN = "start-token"
URL = "https://cloud.uipath.com/org/tenant"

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


@dataclass
class FakeHost:
    """A job's host: answers each token request with ``answer(scopes)`` and records the scopes."""

    answer: Callable[[str | None], Any] = lambda scopes: "host-token"
    requests: list[str | None] = field(default_factory=list)

    def request(self, scopes: str | None) -> "Future[Any]":
        self.requests.append(scopes)
        future: Future[Any] = Future()
        try:
            future.set_result(self.answer(scopes))
        except Exception as e:
            future.set_exception(e)
        return future


def _raise(error: Exception) -> Callable[[str | None], Any]:
    def answer(scopes: str | None) -> Any:
        raise error

    return answer


@pytest.fixture(autouse=True)
def no_job(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start with no host, no renewal and no token; undo any host a test installs."""
    monkeypatch.setattr(_job_access_token, "_source", None)
    monkeypatch.setattr(_token_renewal, "_running", 0)
    for name in (
        ENV_JOB_KEY,
        ENV_UIPATH_ACCESS_TOKEN,
        ENV_UNATTENDED_USER_ACCESS_TOKEN,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def job_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as job ``JOB_KEY``, started with ``START_TOKEN`` in UIPATH_ACCESS_TOKEN."""
    monkeypatch.setenv(ENV_JOB_KEY, JOB_KEY)
    monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, START_TOKEN)


@pytest.fixture
def host(job_env: None) -> FakeHost:
    host = FakeHost()
    install_job_access_token(JOB_KEY, host.request)
    return host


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


class TestGetAccessTokenFromTheHost:
    def test_each_call_asks_the_host_with_its_scopes(
        self, ask: Ask, host: FakeHost
    ) -> None:
        host.answer = lambda scopes: f"token for {scopes}"

        tokens = [ask(), ask(None), ask("OR.Jobs OR.Assets"), ask(""), ask("  ")]

        assert tokens == [
            "token for None",
            "token for None",
            "token for OR.Jobs OR.Assets",
            "token for None",
            "token for None",
        ]
        assert host.requests == [None, None, "OR.Jobs OR.Assets", None, None]

    def test_non_string_scopes_raise_type_error_without_asking(
        self, ask: Ask, host: FakeHost
    ) -> None:
        with pytest.raises(TypeError):
            ask(["OR.Jobs"])

        assert host.requests == []

    @pytest.mark.parametrize("type_name", HOST_CANNOT_ISSUE)
    def test_a_host_that_cannot_issue_tokens_falls_back_to_the_environment(
        self, ask: Ask, host: FakeHost, type_name: str
    ) -> None:
        host.answer = _raise(HostError(type_name))

        assert ask() == START_TOKEN
        assert host.requests == [None]

    def test_a_host_that_cannot_issue_tokens_is_not_asked_again(
        self, ask: Ask, host: FakeHost
    ) -> None:
        host.answer = _raise(HostError("UiPath.Ipc.MethodNotFoundException"))

        assert [ask(), ask("OR.Assets")] == [START_TOKEN, START_TOKEN]
        assert host.requests == [None]

    def test_the_async_twin_asks_the_host_under_trio(self, host: FakeHost) -> None:
        assert (
            anyio.run(get_access_token_async, "OR.Jobs", backend="trio") == "host-token"
        )
        assert host.requests == ["OR.Jobs"]

    def test_a_host_that_cannot_issue_tokens_and_no_token_raises_secret_missing(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host.answer = _raise(HostError("System.NotSupportedException"))
        monkeypatch.delenv(ENV_UIPATH_ACCESS_TOKEN)

        with pytest.raises(SecretMissingError):
            ask()

    @pytest.mark.parametrize(
        "error",
        [HostError("System.UnauthorizedAccessException"), ConnectionError("gone")],
    )
    def test_any_other_host_error_propagates(
        self, ask: Ask, host: FakeHost, error: Exception
    ) -> None:
        host.answer = _raise(error)

        with pytest.raises(type(error)) as raised:
            ask()

        assert raised.value is error

    @pytest.mark.parametrize("answer", ["", None, 42])
    def test_an_answer_without_a_token_raises_runtime_error(
        self, ask: Ask, host: FakeHost, answer: object
    ) -> None:
        host.answer = lambda scopes: answer

        with pytest.raises(RuntimeError):
            ask()

    def test_a_host_that_does_not_answer_in_time_raises_timeout_and_the_request_is_cancelled(
        self, ask: Ask, job_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.01)
        pending: Future[Any] = Future()
        install_job_access_token(JOB_KEY, lambda scopes: pending)

        with pytest.raises(TimeoutError):
            ask()

        assert pending.cancelled()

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


class TestFollowJobAccessToken:
    def test_the_starting_token_is_exchanged_for_the_hosts_token(
        self, follow: Follow, host: FakeHost
    ) -> None:
        assert follow(START_TOKEN) == "host-token"
        assert host.requests == [None]

    def test_each_call_asks_the_host_again(
        self, follow: Follow, host: FakeHost
    ) -> None:
        host.answer = lambda scopes: f"host-token-{len(host.requests)}"

        assert [follow(START_TOKEN), follow(START_TOKEN)] == [
            "host-token-1",
            "host-token-2",
        ]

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
        assert follow(START_TOKEN) == "host-token"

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
        assert host.requests == [None]

    def test_a_host_that_does_not_answer_in_time_keeps_the_token(
        self, follow: Follow, job_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.01)
        pending: Future[Any] = Future()
        install_job_access_token(JOB_KEY, lambda scopes: pending)

        assert follow(START_TOKEN) == START_TOKEN
        assert pending.cancelled()

    def test_after_a_host_timeout_the_token_is_kept_without_asking_for_30_seconds(
        self, follow: Follow, job_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.01)
        now = [1000.0]
        monkeypatch.setattr(time, "monotonic", lambda: now[0])
        requests: list[str | None] = []

        def request(scopes: str | None) -> "Future[Any]":
            requests.append(scopes)
            return Future()

        install_job_access_token(JOB_KEY, request)

        assert follow(START_TOKEN) == START_TOKEN
        now[0] += 29.0
        assert follow(START_TOKEN) == START_TOKEN
        assert len(requests) == 1
        now[0] += 1.0
        assert follow(START_TOKEN) == START_TOKEN
        assert len(requests) == 2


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
    def test_each_request_sends_the_hosts_current_token(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        service = BaseService(config=job_config, execution_context=execution_context)

        host.answer = lambda scopes: "first"
        service.request("GET", "/endpoint")
        host.answer = lambda scopes: "second"
        service.request("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer first", "Bearer second"]
        assert job_config.secret == START_TOKEN

    @pytest.mark.anyio
    async def test_each_async_request_sends_the_hosts_current_token(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        service = BaseService(config=job_config, execution_context=execution_context)

        host.answer = lambda scopes: "first"
        await service.request_async("GET", "/endpoint")
        host.answer = lambda scopes: "second"
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer first", "Bearer second"]
        assert job_config.secret == START_TOKEN

    @pytest.mark.anyio
    async def test_a_failed_request_sends_the_starting_token(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        service = BaseService(config=job_config, execution_context=execution_context)
        host.answer = _raise(HostError("System.UnauthorizedAccessException"))

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"] * 2

    @pytest.mark.anyio
    async def test_a_client_kept_from_an_earlier_run_of_the_job_sends_the_hosts_token(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        job_config.secret = "earlier-run-token"
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer host-token"] * 2
        assert host.requests == [None, None]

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
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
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
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        job_config.secret_from_environment = False
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"] * 2
        assert host.requests == []

    @pytest.mark.anyio
    async def test_while_an_older_release_renews_the_environment_it_is_reread_and_the_host_is_not_asked(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from uipath.platform.common._token_renewal import (
            set_token_renewal_running,
            token_renewal_running,
        )

        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        set_token_renewal_running(True)
        try:
            service = BaseService(
                config=job_config, execution_context=execution_context
            )
            monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "renewed")

            service.request("GET", "/endpoint")
            await service.request_async("GET", "/endpoint")
        finally:
            set_token_renewal_running(False)

        assert _sent_auth(httpx_mock) == ["Bearer renewed"] * 2
        assert host.requests == []
        assert token_renewal_running() is False


class TestUiPathFactory:
    def test_a_client_built_from_the_jobs_environment_sends_the_hosts_token(
        self, httpx_mock: HTTPXMock, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_BASE_URL, URL)
        httpx_mock.add_response(url=f"{URL}/endpoint", json={})
        sdk = UiPath()

        sdk.api_client.request("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == ["Bearer host-token"]
        assert host.requests == [None], "building the client asks the host nothing"

    def test_a_client_given_an_explicit_secret_never_asks(
        self, httpx_mock: HTTPXMock, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_BASE_URL, URL)
        httpx_mock.add_response(url=f"{URL}/endpoint", json={})
        sdk = UiPath(secret=START_TOKEN)

        sdk.api_client.request("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"]
        assert host.requests == []
