"""The job's access token: asked from the job's host on every call; the environment's without a host."""

import asyncio
import logging
import os
import sys
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPath, UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import (
    _job_access_token,
    get_access_token,
    get_access_token_async,
    get_host_access_token,
    get_host_access_token_async,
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


@dataclass
class FakeHost:
    """A job's host: answers its n-th token request with ``host-token-n``, or with ``answer(scopes)`` when set; leaves requests pending when ``silent``; sends nothing when ``refuse``; runs ``on_request`` once, at the next request."""

    answer: Callable[[str | None], Any] | None = None
    silent: bool = False
    refuse: bool = False
    on_request: Callable[[], None] | None = None
    requests: list[str | None] = field(default_factory=list)
    pending: list["Future[Any]"] = field(default_factory=list)

    def request(self, scopes: str | None) -> "Future[Any]":
        on_request, self.on_request = self.on_request, None
        if on_request:
            on_request()
        if self.refuse:
            raise RuntimeError("refused on the IPC thread")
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
def no_job(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start with no host and no token; undo any host a test installs."""
    monkeypatch.setattr(_job_access_token, "_source", None)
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
    """The host of job ``JOB_KEY``, installed."""
    host = FakeHost()
    install_job_access_token(host.request)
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


AskHost = Callable[..., str | None]


@pytest.fixture(params=["sync", "async"])
def ask_host(request: pytest.FixtureRequest) -> AskHost:
    """get_host_access_token, or its async twin run to completion."""
    if request.param == "sync":
        return get_host_access_token

    def ask_host_async(*args: Any) -> str | None:
        return asyncio.run(get_host_access_token_async(*args))

    return ask_host_async


Follow = Callable[[str], str | None]


@pytest.fixture(params=["sync", "async"])
def follow(request: pytest.FixtureRequest) -> Follow:
    """follow_job_access_token, or its async twin run to completion."""
    if request.param == "sync":
        return follow_job_access_token

    def follow_async(token: str) -> str | None:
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
    def test_a_host_error_raises_as_it_is(
        self, ask: Ask, host: FakeHost, error: Exception
    ) -> None:
        host.answer = _raise(error)

        with pytest.raises(type(error)) as raised:
            ask()

        assert raised.value is error

    def test_answers_log_nothing(
        self, ask: Ask, host: FakeHost, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG, logger=_job_access_token.__name__)

        ask()
        ask()

        assert caplog.records == []

    @pytest.mark.parametrize("answer", ["", None, 42])
    def test_an_answer_without_a_token_raises_runtime_error(
        self, ask: Ask, host: FakeHost, answer: object
    ) -> None:
        host.answer = lambda scopes: answer

        with pytest.raises(RuntimeError, match="no token"):
            ask()


@pytest.mark.usefixtures("short_timeout")
class TestAHostThatDoesNotAnswerInTime:
    @pytest.mark.parametrize("scopes", [None, "OR.Jobs"])
    def test_the_call_raises_timeout_and_its_request_is_cancelled(
        self, ask: Ask, job_env: None, scopes: str | None
    ) -> None:
        host = FakeHost(silent=True)
        install_job_access_token(host.request)

        with pytest.raises(TimeoutError):
            ask(scopes)

        assert host.pending[0].cancelled()

    def test_the_next_call_without_scopes_before_any_answer_raises_at_once(
        self, ask: Ask, job_env: None
    ) -> None:
        host = FakeHost(silent=True)
        install_job_access_token(host.request)
        with pytest.raises(TimeoutError):
            ask()

        with pytest.raises(RuntimeError, match="raise for up to"):
            ask()

        assert host.requests == [None]


def _fail_once(ask: Ask, host: FakeHost) -> None:
    host.answer = _raise(HostError("System.UnauthorizedAccessException"))
    with pytest.raises(HostError):
        ask()
    host.answer = None


@dataclass
class FakeClock:
    """Stands in for the ``time`` module the getter reads ``monotonic()`` from; runs ``on_read`` once, at the next read."""

    now: float = 1000.0
    on_read: Callable[[], None] | None = None

    def monotonic(self) -> float:
        on_read, self.on_read = self.on_read, None
        if on_read:
            on_read()
        return self.now


def _wait_for_pending(host: FakeHost, count: int) -> None:
    deadline = time.monotonic() + 5
    while len(host.pending) < count:
        assert time.monotonic() < deadline
        time.sleep(0.001)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(_job_access_token, "time", clock)
    return clock


WARNING = (
    "WARNING",
    "Could not get the job's current access token (HostError: "
    "System.UnauthorizedAccessException); for 30 seconds, calls without scopes get the "
    "host's last answer to such a call, or raise without one, then the next one asks "
    "the host again.",
)


class TestAPauseAfterAFailedRequest:
    @pytest.mark.parametrize(
        ("answer", "error"),
        [
            (_raise(HostError("System.UnauthorizedAccessException")), HostError),
            (lambda scopes: "", RuntimeError),
        ],
    )
    def test_calls_without_scopes_before_any_answer_raise_at_once_without_asking(
        self,
        ask: Ask,
        host: FakeHost,
        clock: FakeClock,
        answer: Callable[[str | None], Any],
        error: type[Exception],
    ) -> None:
        host.answer = answer
        with pytest.raises(error):
            ask()
        host.answer = None

        with pytest.raises(RuntimeError, match=r"raise for up to 30 s\.$"):
            ask()
        clock.now += 29.5
        with pytest.raises(RuntimeError, match=r"raise for up to 1 s\.$"):
            ask("")

        assert host.requests == [None]

    def test_calls_without_scopes_get_the_hosts_last_answer_without_asking(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        assert ask() == "host-token-1"
        _fail_once(ask, host)

        assert ask() == "host-token-1"
        clock.now += 29.5
        assert ask("") == "host-token-1"
        assert host.requests == [None, None]

    def test_the_answer_they_get_is_the_newest(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        assert ask() == "host-token-1"
        _fail_once(ask, host)
        clock.now += 30
        assert ask() == "host-token-3"
        _fail_once(ask, host)

        assert ask() == "host-token-3"
        assert host.requests == [None] * 4

    def test_a_refused_request_does_not_start_one(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        host.refuse = True
        with pytest.raises(RuntimeError, match="IPC thread"):
            ask()
        host.refuse = False

        assert ask() == "host-token-1"

    def test_a_request_refused_as_it_ends_leaves_the_next_call_to_ask(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        _fail_once(ask, host)
        clock.now += 30
        host.refuse = True
        with pytest.raises(RuntimeError, match="IPC thread"):
            ask()
        host.refuse = False

        assert ask() == "host-token-2"
        assert host.requests == [None, None]

    def test_a_failure_landing_while_a_refused_call_holds_the_turn_keeps_its_pause(
        self, host: FakeHost, clock: FakeClock
    ) -> None:
        host.silent = True
        with ThreadPoolExecutor(max_workers=1) as pool:
            failing = pool.submit(get_access_token)
            _wait_for_pending(host, 1)
            host.silent = False
            _fail_once(get_access_token, host)
            clock.now += 30

            def fail_the_other_call() -> None:
                host.pending[0].set_exception(
                    HostError("System.UnauthorizedAccessException")
                )
                with pytest.raises(HostError):
                    failing.result(timeout=5)

            host.on_request = fail_the_other_call
            host.refuse = True
            with pytest.raises(RuntimeError, match="IPC thread"):
                get_access_token()
        host.refuse = False

        with pytest.raises(RuntimeError, match=r"raise for up to 30 s\.$"):
            get_access_token()
        assert host.requests == [None, None]

    def test_a_refused_request_with_scopes_leaves_it_as_it_is(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        _fail_once(ask, host)
        host.refuse = True
        with pytest.raises(RuntimeError, match="IPC thread"):
            ask("OR.Jobs")
        host.refuse = False

        with pytest.raises(RuntimeError, match="raise for up to"):
            ask()
        assert host.requests == [None]

    def test_calls_with_scopes_still_ask_and_leave_it_as_it_is(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        _fail_once(ask, host)

        assert ask("OR.Jobs") == "host-token-2"
        with pytest.raises(RuntimeError, match="raise for up to"):
            ask()
        assert host.requests == [None, "OR.Jobs"]

    def test_a_failed_request_with_scopes_does_not_pause(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        host.answer = _raise(HostError("System.UnauthorizedAccessException"))
        with pytest.raises(HostError):
            ask("OR.Jobs")
        host.answer = None

        assert ask() == "host-token-2"

    def test_once_it_is_over_one_call_asks_and_an_answer_ends_it(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        _fail_once(ask, host)
        clock.now += 30

        assert [ask(), ask()] == ["host-token-2", "host-token-3"]
        assert host.requests == [None] * 3

    def test_a_failure_after_it_pauses_again_from_that_failure(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        _fail_once(ask, host)
        clock.now += 31

        def time_out_after_45_s(scopes: str | None) -> str:
            clock.now += 45
            raise TimeoutError

        host.answer = time_out_after_45_s
        with pytest.raises(TimeoutError):
            ask()

        with pytest.raises(RuntimeError, match=r"raise for up to 30 s\.$"):
            ask()
        assert host.requests == [None, None]

    def test_while_one_call_asks_before_any_answer_the_others_raise_at_once(
        self, host: FakeHost, clock: FakeClock
    ) -> None:
        _fail_once(get_access_token, host)
        clock.now += 30
        host.silent = True
        with ThreadPoolExecutor(max_workers=1) as pool:
            asking = pool.submit(get_access_token)
            deadline = time.monotonic() + 5
            while len(host.requests) < 2 and not asking.done():
                assert time.monotonic() < deadline
                time.sleep(0.001)
            clock.now += 31

            with pytest.raises(RuntimeError, match="raise for up to"):
                get_access_token()

            host.pending[0].set_result("host-token-2")
            assert asking.result(timeout=5) == "host-token-2"
        assert host.requests == [None, None]

    def test_while_one_call_asks_the_others_get_the_last_answer(
        self, host: FakeHost, clock: FakeClock
    ) -> None:
        assert get_access_token() == "host-token-1"
        _fail_once(get_access_token, host)
        clock.now += 30
        host.silent = True
        with ThreadPoolExecutor(max_workers=1) as pool:
            asking = pool.submit(get_access_token)
            _wait_for_pending(host, 1)
            clock.now += 31

            assert get_access_token() == "host-token-1"

            host.pending[0].set_result("host-token-3")
            assert asking.result(timeout=5) == "host-token-3"
        assert host.requests == [None] * 3

    def test_calls_racing_to_end_it_send_one_request(
        self, host: FakeHost, clock: FakeClock
    ) -> None:
        _fail_once(get_access_token, host)
        clock.now += 30
        host.silent = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            racing: list[Future[str]] = []

            def let_another_call_race() -> None:
                racing.append(pool.submit(get_access_token))
                wait(racing, timeout=0.2)

            clock.on_read = let_another_call_race
            asking = pool.submit(get_access_token)
            _wait_for_pending(host, 1)

            with pytest.raises(RuntimeError, match="raise for up to"):
                racing[0].result(timeout=5)
            host.pending[0].set_result("host-token-2")
            assert asking.result(timeout=5) == "host-token-2"
        assert host.requests == [None, None]

    def test_an_answer_racing_a_failure_into_it_leaves_no_pause(
        self, host: FakeHost, clock: FakeClock
    ) -> None:
        host.silent = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(get_access_token) for _ in range(2)]
            _wait_for_pending(host, 2)
            answered, failed = host.pending

            def let_the_answer_race() -> None:
                answered.set_result("host-token-a")
                wait(calls, timeout=0.2, return_when=FIRST_COMPLETED)

            clock.on_read = let_the_answer_race
            failed.set_exception(HostError("System.UnauthorizedAccessException"))
            wait(calls, timeout=5)
        host.silent = False

        assert get_access_token() == "host-token-3"
        assert host.requests == [None] * 3

    @pytest.mark.parametrize("settled_first", ["answer", "failure"])
    def test_an_answer_to_a_call_alongside_a_failed_one_leaves_no_pause(
        self, host: FakeHost, clock: FakeClock, settled_first: str
    ) -> None:
        host.silent = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(get_access_token) for _ in range(2)]
            _wait_for_pending(host, 2)
            answered, failed = host.pending
            settle = [
                lambda: answered.set_result("host-token-a"),
                lambda: failed.set_exception(
                    HostError("System.UnauthorizedAccessException")
                ),
            ]
            if settled_first == "failure":
                settle.reverse()
            settle[0]()
            wait(calls, timeout=5, return_when=FIRST_COMPLETED)
            settle[1]()
            wait(calls, timeout=5)
        host.silent = False

        assert get_access_token() == "host-token-3"
        assert host.requests == [None] * 3

    def test_an_answer_landing_while_a_failed_call_sends_leaves_no_pause(
        self, host: FakeHost, clock: FakeClock
    ) -> None:
        host.silent = True
        with ThreadPoolExecutor(max_workers=1) as pool:
            answered = pool.submit(get_access_token)
            _wait_for_pending(host, 1)
            host.silent = False

            def answer_the_other_then_fail(scopes: str | None) -> str:
                host.pending[0].set_result("host-token-a")
                assert answered.result(timeout=5) == "host-token-a"
                raise HostError("System.UnauthorizedAccessException")

            host.answer = answer_the_other_then_fail
            with pytest.raises(HostError):
                get_access_token()
        host.answer = None

        assert get_access_token() == "host-token-3"
        assert host.requests == [None] * 3

    def test_an_answer_with_scopes_alongside_a_failed_call_leaves_the_pause(
        self, host: FakeHost, clock: FakeClock
    ) -> None:
        host.silent = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            failing = pool.submit(get_access_token)
            _wait_for_pending(host, 1)
            scoped = pool.submit(get_access_token, "OR.Jobs")
            _wait_for_pending(host, 2)
            host.pending[1].set_result("host-token-2")
            assert scoped.result(timeout=5) == "host-token-2"
            host.pending[0].set_exception(
                HostError("System.UnauthorizedAccessException")
            )
            with pytest.raises(HostError):
                failing.result(timeout=5)
        host.silent = False

        with pytest.raises(RuntimeError, match="raise for up to"):
            get_access_token()
        assert host.requests == [None, "OR.Jobs"]

    def test_a_streak_logs_one_warning_and_its_end_one_info(
        self,
        ask: Ask,
        host: FakeHost,
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_job_access_token.__name__)
        _fail_once(ask, host)
        with pytest.raises(RuntimeError):
            ask()
        clock.now += 30
        _fail_once(ask, host)
        clock.now += 30

        ask()
        _fail_once(ask, host)

        assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
            WARNING,
            ("INFO", "The host answered the job's access token request again."),
            WARNING,
        ]


class TestAHostThatCannotIssueTokens:
    @pytest.mark.parametrize("type_name", HOST_CANNOT_ISSUE)
    def test_the_environments_token_answers(
        self, ask: Ask, host: FakeHost, type_name: str
    ) -> None:
        host.answer = _raise(HostError(type_name))

        assert ask() == START_TOKEN

    @pytest.mark.parametrize("first_scopes", [None, "OR.Jobs"])
    def test_it_is_not_asked_again_in_this_job(
        self, ask: Ask, host: FakeHost, first_scopes: str | None
    ) -> None:
        host.answer = _raise(HostError("UiPath.Ipc.MethodNotFoundException"))
        assert ask(first_scopes) == START_TOKEN

        host.answer = None

        assert [ask(), ask("OR.Jobs")] == [START_TOKEN] * 2
        assert host.requests == [first_scopes]

    def test_the_next_job_asks_its_host(self, ask: Ask, host: FakeHost) -> None:
        host.answer = _raise(HostError("UiPath.Ipc.MethodNotFoundException"))
        ask()
        next_host = FakeHost()

        install_job_access_token(next_host.request)

        assert ask() == "host-token-1"


class TestGetHostAccessToken:
    def test_without_a_host_it_returns_none(
        self, ask_host: AskHost, job_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UNATTENDED_USER_ACCESS_TOKEN, "unattended")

        assert ask_host() is None

    def test_without_a_host_or_a_token_in_the_environment_it_returns_none(
        self, ask_host: AskHost
    ) -> None:
        assert ask_host() is None

    def test_the_hosts_answer_is_returned_when_the_environment_holds_it_too(
        self, ask_host: AskHost, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UNATTENDED_USER_ACCESS_TOKEN, "unattended")
        host.answer = lambda scopes: "unattended"

        assert ask_host() == "unattended"

    def test_a_host_that_cannot_issue_tokens_gives_none_for_the_rest_of_the_job(
        self, ask_host: AskHost, host: FakeHost
    ) -> None:
        host.answer = _raise(HostError("UiPath.Ipc.MethodNotFoundException"))

        assert [ask_host(), ask_host("OR.Jobs")] == [None, None]
        assert host.requests == [None]

    def test_a_failure_raises_and_pauses_as_it_does_for_get_access_token(
        self, ask_host: AskHost, host: FakeHost
    ) -> None:
        host.answer = _raise(HostError("System.UnauthorizedAccessException"))
        with pytest.raises(HostError):
            ask_host()

        with pytest.raises(RuntimeError, match="raise for up to"):
            get_access_token()

        assert host.requests == [None]

    def test_during_a_pause_it_returns_the_hosts_last_answer(
        self, ask_host: AskHost, host: FakeHost, clock: FakeClock
    ) -> None:
        assert ask_host() == "host-token-1"
        _fail_once(get_access_token, host)

        assert ask_host() == "host-token-1"
        assert host.requests == [None, None]


class TestWhichHostIsAsked:
    def test_a_host_of_another_job_is_not_asked(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_JOB_KEY, "job-b")
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "job-b-token")

        assert ask() == "job-b-token"
        assert host.requests == []

    def test_a_job_never_gets_the_last_answer_of_the_job_before(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert ask() == "host-token-1"
        monkeypatch.setenv(ENV_JOB_KEY, "job-b")
        next_host = FakeHost(
            answer=_raise(HostError("System.UnauthorizedAccessException"))
        )
        install_job_access_token(next_host.request)
        with pytest.raises(HostError):
            ask()

        with pytest.raises(RuntimeError, match="raise for up to"):
            ask()

    def test_the_host_of_a_job_without_a_key_in_the_environment_is_asked(
        self, ask: Ask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, START_TOKEN)
        host = FakeHost()
        install_job_access_token(host.request)

        assert ask() == "host-token-1"

    def test_an_uninstalled_host_is_not_asked(self, ask: Ask, job_env: None) -> None:
        host = FakeHost()
        uninstall = install_job_access_token(host.request)

        uninstall()

        assert ask() == START_TOKEN
        assert host.requests == []


class TestAForkedChild:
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

    def test_a_token_from_either_variable_is_exchanged(
        self, follow: Follow, job_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UNATTENDED_USER_ACCESS_TOKEN, "unattended")
        host = FakeHost()
        install_job_access_token(host.request)

        assert [follow(START_TOKEN), follow("unattended")] == [
            "host-token-1",
            "host-token-2",
        ]

    def test_an_answer_equal_to_the_starting_token_is_returned(
        self, follow: Follow, host: FakeHost
    ) -> None:
        host.answer = lambda scopes: START_TOKEN

        assert follow(START_TOKEN) == START_TOKEN

    def test_any_other_token_gets_none_without_asking(
        self, follow: Follow, host: FakeHost
    ) -> None:
        assert follow("someone-elses-token") is None
        assert host.requests == []

    def test_without_a_host_it_gives_none(self, follow: Follow, job_env: None) -> None:
        assert follow(START_TOKEN) is None

    @pytest.mark.parametrize(
        "error",
        [
            HostError("System.UnauthorizedAccessException"),
            HostError("UiPath.Ipc.MethodNotFoundException"),
        ],
    )
    def test_a_failed_request_or_a_host_that_cannot_issue_gives_none(
        self, follow: Follow, host: FakeHost, error: HostError
    ) -> None:
        host.answer = _raise(error)

        assert follow(START_TOKEN) is None

    def test_during_a_pause_it_gives_the_hosts_last_answer_without_asking(
        self, follow: Follow, host: FakeHost
    ) -> None:
        assert follow(START_TOKEN) == "host-token-1"
        _fail_once(get_access_token, host)

        assert follow(START_TOKEN) == "host-token-1"
        assert host.requests == [None, None]

    def test_during_a_pause_before_any_answer_it_gives_none_without_asking_or_logging(
        self, follow: Follow, host: FakeHost, caplog: pytest.LogCaptureFixture
    ) -> None:
        _fail_once(get_access_token, host)
        caplog.clear()

        assert follow(START_TOKEN) is None
        assert host.requests == [None]
        assert caplog.records == []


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
        assert host.requests == [None, None]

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
    async def test_a_client_kept_from_an_earlier_run_sends_the_environments_token_when_the_host_cannot_issue(
        self,
        httpx_mock: HTTPXMock,
        host: FakeHost,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={}, is_reusable=True)
        host.answer = _raise(HostError("UiPath.Ipc.MethodNotFoundException"))
        job_config.secret = "earlier-run-token"
        sync_service, async_service = (
            BaseService(
                config=job_config.model_copy(), execution_context=execution_context
            )
            for _ in range(2)
        )

        sync_service.request("GET", "/endpoint")
        await async_service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"] * 2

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
        install_job_access_token(other.request)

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
