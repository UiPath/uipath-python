"""The job's access token: held while fresh, else asked from the job's host; the environment's without a host."""

import asyncio
import base64
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any

import anyio
import pytest
from anyio import to_thread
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
NOW = 1_800_000_000.0


def _jwt(name: str, exp: float | None) -> str:
    """An unsigned JWT for ``name`` that expires at ``exp`` (epoch seconds), or never says."""
    claims: dict[str, object] = {"sub": name}
    if exp is not None:
        claims["exp"] = exp
    encoded = (
        base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
        for part in ({"alg": "none"}, claims)
    )
    return ".".join([*encoded, "signature"])


# 200 seconds left: inside the 5-minute window, so a default call asks the host.
START_TOKEN = _jwt("start", NOW + 200)
FRESH_START_TOKEN = _jwt("start", NOW + 3600)
EXPIRED_START_TOKEN = _jwt("start", NOW - 10)
HOST_TOKEN = _jwt("host", NOW + 3600)
EXPIRED = "The job's access token expired and the host did not issue a new one."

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
    """A job's host: answers each token request with ``answer(scopes)``, or leaves it pending when ``silent``."""

    answer: Callable[[str | None], Any] = lambda scopes: HOST_TOKEN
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
            future.set_result(self.answer(scopes))
        except Exception as e:
            future.set_exception(e)
        return future

    def answer_pending(self) -> None:
        for scopes, future in zip(self.requests, self.pending, strict=True):
            future.set_result(self.answer(scopes))


def _raise(error: Exception) -> Callable[[str | None], Any]:
    def answer(scopes: str | None) -> Any:
        raise error

    return answer


def _wait_until(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.005)


def _carries(raised: object, error: Exception) -> bool:
    """``raised`` is ``error`` as one caller raises it: each caller raises its own copy."""
    return (
        isinstance(raised, BaseException)
        and type(raised) is type(error)
        and raised.args == error.args
    )


def _count_joins(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record each default-scope caller that joins a request to the host."""
    joined: list[Any] = []
    join = _job_access_token._join_default

    def counted(source: Any) -> Any:
        place = join(source)
        if isinstance(place, _job_access_token._Joined):
            joined.append(place)
        return place

    monkeypatch.setattr(_job_access_token, "_join_default", counted)
    return joined


def _in_thread(call: Callable[[], Any]) -> Callable[[], Any]:
    """Run ``call`` in a thread; the returned function joins it and returns or raises its outcome."""
    outcome: list[Any] = []

    def run() -> None:
        try:
            outcome.append(call())
        except BaseException as e:
            outcome.append(e)

    thread = threading.Thread(target=run)
    thread.start()

    def result() -> Any:
        thread.join(timeout=5)
        assert outcome, "the call did not return"
        if isinstance(outcome[0], BaseException):
            raise outcome[0]
        return outcome[0]

    return result


@dataclass
class FakeClock:
    """The wall and monotonic clocks the job's access token reads, moved by hand."""

    wall: float = NOW
    mono: float = 1000.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds

    def wait_settled(self, pending: Any, until: float) -> bool:
        """A caller's wait for a request, ended by its answer or by this clock reaching ``until``."""
        deadline = time.monotonic() + 5
        while not pending.settled.is_set():
            if self.mono >= until:
                return False
            assert time.monotonic() < deadline, "still waiting on the fake clock"
            time.sleep(0.001)
        return True


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(_job_access_token, "time", clock)
    monkeypatch.setattr(_job_access_token, "_wait_settled", clock.wait_settled)
    return clock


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


StartJob = Callable[..., FakeHost]


@pytest.fixture
def start_job(monkeypatch: pytest.MonkeyPatch) -> StartJob:
    """Run as job ``JOB_KEY`` started with ``start_token``, answered by ``host`` (a new one by default)."""

    def start(start_token: str = START_TOKEN, host: FakeHost | None = None) -> FakeHost:
        monkeypatch.setenv(ENV_JOB_KEY, JOB_KEY)
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, start_token)
        host = host or FakeHost()
        install_job_access_token(JOB_KEY, host.request)
        return host

    return start


@pytest.fixture
def job_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as job ``JOB_KEY``, started with ``START_TOKEN`` in UIPATH_ACCESS_TOKEN."""
    monkeypatch.setenv(ENV_JOB_KEY, JOB_KEY)
    monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, START_TOKEN)


@pytest.fixture
def host(start_job: StartJob) -> FakeHost:
    return start_job()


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

    def test_an_expired_token_is_returned_as_is(
        self, ask: Ask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, EXPIRED_START_TOKEN)

        assert ask() == EXPIRED_START_TOKEN

    def test_no_token_in_the_environment_raises_secret_missing(self, ask: Ask) -> None:
        with pytest.raises(SecretMissingError):
            ask()

    def test_non_string_scopes_raise_type_error(
        self, ask: Ask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_UIPATH_ACCESS_TOKEN, "access")

        with pytest.raises(TypeError):
            ask(["OR.Jobs"])


class TestTheHeldToken:
    """A call without scopes answers from the token the job holds while it is fresh."""

    def test_a_fresh_starting_token_is_returned_without_asking_the_host(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        host = start_job(FRESH_START_TOKEN)

        assert [ask(), ask(), ask(""), ask("  ")] == [FRESH_START_TOKEN] * 4
        assert host.requests == []

    def test_a_token_with_just_over_5_minutes_left_is_returned_without_asking_the_host(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        start = _jwt("start", NOW + 301)
        host = start_job(start)

        assert ask() == start
        assert host.requests == []

    def test_an_answer_that_is_not_fresh_is_held_after_the_starting_token_expires(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        answer = _jwt("host", NOW + 240)
        host = start_job(_jwt("start", NOW + 20), FakeHost(lambda scopes: answer))

        assert ask() == answer
        clock.advance(25)
        assert ask() == answer
        assert host.requests == [None]

    @pytest.mark.parametrize("seconds_left", [300, 200])
    def test_a_token_with_5_minutes_or_less_left_is_replaced_by_the_hosts_and_held(
        self, ask: Ask, start_job: StartJob, seconds_left: int
    ) -> None:
        host = start_job(_jwt("start", NOW + seconds_left))

        assert [ask(), ask()] == [HOST_TOKEN, HOST_TOKEN]
        assert host.requests == [None]

    def test_the_hosts_token_is_replaced_in_its_own_last_5_minutes(
        self, ask: Ask, host: FakeHost, clock: FakeClock
    ) -> None:
        assert ask() == HOST_TOKEN
        renewed = _jwt("renewed", NOW + 7200)
        host.answer = lambda scopes: renewed

        clock.advance(3299)
        assert ask() == HOST_TOKEN
        clock.advance(1)
        assert ask() == renewed
        assert host.requests == [None, None]

    def test_an_expired_starting_token_is_replaced_by_the_hosts(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        host = start_job(EXPIRED_START_TOKEN)

        assert ask() == HOST_TOKEN
        assert host.requests == [None]

    def test_an_answer_with_5_minutes_or_less_left_is_held_for_30_seconds_before_asking_again(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        short = _jwt("host", NOW + 250)
        host = start_job(START_TOKEN, FakeHost(lambda scopes: short))

        assert ask() == short
        clock.advance(29)
        assert ask() == short
        assert host.requests == [None]
        clock.advance(1)
        assert ask() == short
        assert host.requests == [None, None]

    def test_with_the_host_down_the_held_token_is_returned_until_it_expires(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        error = HostError("System.UnauthorizedAccessException")
        host = start_job(START_TOKEN, FakeHost(_raise(error)))

        assert ask() == START_TOKEN
        clock.advance(29)
        assert ask() == START_TOKEN
        assert host.requests == [None]
        clock.advance(1)
        assert ask() == START_TOKEN
        assert host.requests == [None, None]

    def test_a_held_token_that_expires_in_the_quiet_period_raises_chained_to_the_failure(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        error = HostError("System.UnauthorizedAccessException")
        start = _jwt("start", NOW + 20)
        host = start_job(start, FakeHost(_raise(error)))

        assert ask() == start
        clock.advance(25)
        with pytest.raises(RuntimeError, match="expired") as raised:
            ask()

        assert raised.value.__cause__ is error
        assert host.requests == [None]

    def test_an_answer_that_expires_before_the_held_token_leaves_it_held_for_30_seconds(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(lambda scopes: _jwt("host", NOW + 20)))

        assert ask() == START_TOKEN
        clock.advance(29)
        assert ask() == START_TOKEN
        assert host.requests == [None]
        clock.advance(1)
        assert ask() == START_TOKEN
        assert host.requests == [None, None]

    def test_an_answer_that_expires_with_the_held_token_replaces_it(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        same_expiry = _jwt("host", NOW + 200)
        start_job(START_TOKEN, FakeHost(lambda scopes: same_expiry))

        assert ask() == same_expiry

    def test_an_answer_is_returned_through_its_quiet_period_even_once_it_expired(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        short = _jwt("host", NOW + 20)
        host = start_job(EXPIRED_START_TOKEN, FakeHost(lambda scopes: short))

        assert ask() == short
        clock.advance(25)
        assert ask() == short
        assert host.requests == [None]
        clock.advance(5)
        assert ask() == short
        assert host.requests == [None, None]

    def test_once_the_host_answers_after_a_failure_its_quiet_period_returns_the_held_token(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        error = HostError("System.UnauthorizedAccessException")
        host = start_job(START_TOKEN, FakeHost(_raise(error)))
        assert ask() == START_TOKEN
        clock.advance(30)
        answer = _jwt("host", NOW + 250)
        host.answer = lambda scopes: answer
        assert ask() == answer

        clock.wall += 300
        assert ask() == answer
        assert host.requests == [None, None]

    def test_an_expired_token_with_the_host_down_raises_the_hosts_error_until_the_host_is_back(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        error = HostError("System.UnauthorizedAccessException")
        host = start_job(EXPIRED_START_TOKEN, FakeHost(_raise(error)))

        with pytest.raises(HostError) as first:
            ask()
        with pytest.raises(RuntimeError, match="expired") as quiet:
            ask()
        assert _carries(first.value, error)
        assert quiet.value.__cause__ is error
        assert host.requests == [None]

        clock.advance(30)
        host.answer = lambda scopes: HOST_TOKEN
        assert ask() == HOST_TOKEN
        assert host.requests == [None, None]

    def test_a_starting_token_without_exp_is_replaced_by_the_hosts(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        host = start_job("opaque-start-token")

        assert [ask(), ask()] == [HOST_TOKEN, HOST_TOKEN]
        assert host.requests == [None]

    def test_a_starting_token_without_exp_is_returned_while_the_host_fails(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        host = start_job(
            "opaque-start-token", FakeHost(_raise(ConnectionError("gone")))
        )

        assert [ask(), ask()] == ["opaque-start-token"] * 2
        assert host.requests == [None]
        clock.advance(30)
        assert ask() == "opaque-start-token"
        assert host.requests == [None, None]

    def test_an_answer_without_exp_is_returned_and_the_next_call_asks_again(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(lambda scopes: "opaque-host-token"))

        assert [ask(), ask()] == ["opaque-host-token"] * 2
        assert host.requests == [None, None]

    @pytest.mark.parametrize(
        "error",
        [HostError("System.UnauthorizedAccessException"), ConnectionError("gone")],
    )
    def test_any_other_host_error_propagates_once_the_token_expired(
        self, ask: Ask, start_job: StartJob, error: Exception
    ) -> None:
        start_job(EXPIRED_START_TOKEN, FakeHost(_raise(error)))

        with pytest.raises(type(error)) as raised:
            ask()

        assert _carries(raised.value, error)

    @pytest.mark.parametrize("answer", ["", None, 42])
    def test_an_answer_without_a_token_raises_runtime_error(
        self, ask: Ask, start_job: StartJob, answer: object
    ) -> None:
        start_job(EXPIRED_START_TOKEN, FakeHost(lambda scopes: answer))

        with pytest.raises(RuntimeError, match="no token"):
            ask()

    def test_the_async_twin_answers_a_fresh_token_on_the_event_loop(
        self, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        start_job(FRESH_START_TOKEN)

        def no_thread(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("went to a worker thread")

        monkeypatch.setattr(to_thread, "run_sync", no_thread)

        assert asyncio.run(get_access_token_async()) == FRESH_START_TOKEN

    def test_the_async_twin_asks_the_host_under_trio(self, host: FakeHost) -> None:
        assert anyio.run(get_access_token_async, backend="trio") == HOST_TOKEN
        assert host.requests == [None]


class TestTheTwoClocks:
    """The token's ``exp`` is read against the wall clock; the waits and the quiet period run on the monotonic one."""

    def test_moving_only_the_wall_clock_into_the_last_5_minutes_asks_the_host(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        host = start_job(FRESH_START_TOKEN)

        clock.wall += 3300
        assert ask() == HOST_TOKEN
        assert host.requests == [None]

    def test_moving_only_the_monotonic_clock_keeps_a_fresh_token_fresh(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        host = start_job(FRESH_START_TOKEN)

        clock.mono += 10_000
        assert ask() == FRESH_START_TOKEN
        assert host.requests == []

    def test_the_quiet_period_after_a_failure_ends_only_on_the_monotonic_clock(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        error = HostError("System.UnauthorizedAccessException")
        host = start_job(START_TOKEN, FakeHost(_raise(error)))
        assert ask() == START_TOKEN

        clock.wall += 3600
        with pytest.raises(RuntimeError) as raised:
            ask()
        assert str(raised.value) == EXPIRED
        assert raised.value.__cause__ is error
        assert host.requests == [None]
        clock.mono += 30
        with pytest.raises(HostError):
            ask()
        assert host.requests == [None, None]


class TestASlowHost:
    """While the held token has not expired, callers wait for the host at most 2 seconds after the request was sent."""

    def test_an_answer_just_before_2_seconds_is_returned(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)

        result = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(1.999)
        host.pending[0].set_result(HOST_TOKEN)

        assert result() == HOST_TOKEN

    def test_at_2_seconds_the_held_token_is_returned_and_a_later_answer_is_held(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)

        result = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(2)
        assert result() == START_TOKEN
        assert not host.pending[0].done()

        host.pending[0].set_result(HOST_TOKEN)
        assert ask() == HOST_TOKEN
        assert host.requests == [None]

    def test_a_caller_that_joins_after_2_seconds_gets_the_held_token_at_once(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)
        first = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(2)
        assert first() == START_TOKEN

        assert ask() == START_TOKEN
        assert host.requests == [None]
        assert not host.pending[0].done()

    def test_the_2_seconds_count_from_when_the_request_was_sent(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)
        first = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(1.5)
        second = _in_thread(ask)
        _wait_until(lambda: len(joined) == 2)

        clock.advance(0.5)

        assert [first(), second()] == [START_TOKEN] * 2
        assert host.requests == [None]

    def test_a_held_token_without_exp_is_returned_at_2_seconds(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        start_job("opaque-start-token", FakeHost(silent=True))
        joined = _count_joins(monkeypatch)

        result = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(2)

        assert result() == "opaque-start-token"

    def test_with_the_held_token_expired_the_caller_waits_past_2_seconds(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        host = start_job(EXPIRED_START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)

        result = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(29)
        host.pending[0].set_result(HOST_TOKEN)

        assert result() == HOST_TOKEN

    def test_a_failure_after_the_callers_left_starts_the_quiet_period(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)
        result = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(2)
        assert result() == START_TOKEN

        host.pending[0].set_exception(HostError("System.UnauthorizedAccessException"))
        clock.advance(29)
        assert ask() == START_TOKEN
        assert host.requests == [None]
        host.silent = False
        clock.advance(1)
        assert ask() == HOST_TOKEN
        assert host.requests == [None, None]

    def test_a_request_nobody_waits_on_is_cancelled_at_its_deadline(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.3)
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)
        result = _in_thread(ask)
        _wait_until(lambda: joined)
        clock.advance(2)
        assert result() == START_TOKEN

        _wait_until(lambda: host.pending[0].cancelled())
        assert ask() == START_TOKEN
        assert host.requests == [None]

    def test_waiting_async_callers_leave_the_shared_thread_pool_free(
        self, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)

        async def scenario() -> list[str]:
            tasks = [asyncio.create_task(get_access_token_async()) for _ in range(50)]
            await asyncio.to_thread(_wait_until, lambda: len(joined) == 50)
            assert to_thread.current_default_thread_limiter().total_tokens < 50
            free = await asyncio.wait_for(to_thread.run_sync(lambda: "free"), 5)
            host.pending[0].set_result(HOST_TOKEN)
            return [free, *await asyncio.gather(*tasks)]

        assert asyncio.run(scenario()) == ["free", *[HOST_TOKEN] * 50]
        assert host.requests == [None]


class TestScopedCalls:
    def test_each_scoped_call_asks_the_host_and_leaves_the_held_token(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        host = start_job(
            FRESH_START_TOKEN, FakeHost(lambda scopes: f"token for {scopes}")
        )

        tokens = [ask("OR.Jobs OR.Assets"), ask("OR.Jobs OR.Assets"), ask()]

        assert tokens == [
            "token for OR.Jobs OR.Assets",
            "token for OR.Jobs OR.Assets",
            FRESH_START_TOKEN,
        ]
        assert host.requests == ["OR.Jobs OR.Assets", "OR.Jobs OR.Assets"]

    def test_a_scoped_call_asks_the_host_during_the_quiet_period(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(_raise(ConnectionError("gone"))))
        assert ask() == START_TOKEN

        host.answer = lambda scopes: "scoped-token"

        assert ask("OR.Jobs") == "scoped-token"
        assert host.requests == [None, "OR.Jobs"]

    def test_a_failed_scoped_call_raises_and_starts_no_quiet_period(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        error = ConnectionError("gone")
        host = start_job(START_TOKEN, FakeHost(_raise(error)))

        with pytest.raises(ConnectionError) as raised:
            ask("OR.Jobs")

        assert raised.value is error
        host.answer = lambda scopes: HOST_TOKEN
        assert ask() == HOST_TOKEN
        assert host.requests == ["OR.Jobs", None]

    def test_non_string_scopes_raise_type_error_without_asking(
        self, ask: Ask, host: FakeHost
    ) -> None:
        with pytest.raises(TypeError):
            ask(["OR.Jobs"])

        assert host.requests == []

    def test_the_async_twin_asks_the_host_under_trio(self, host: FakeHost) -> None:
        assert (
            anyio.run(get_access_token_async, "OR.Jobs", backend="trio") == HOST_TOKEN
        )
        assert host.requests == ["OR.Jobs"]


class TestAHostThatCannotIssueTokens:
    @pytest.mark.parametrize("type_name", HOST_CANNOT_ISSUE)
    def test_the_environments_token_answers_without_an_expiry_check(
        self, ask: Ask, start_job: StartJob, type_name: str
    ) -> None:
        host = start_job(EXPIRED_START_TOKEN, FakeHost(_raise(HostError(type_name))))

        assert ask() == EXPIRED_START_TOKEN
        assert host.requests == [None]

    def test_it_is_not_asked_again_with_or_without_scopes(
        self, ask: Ask, host: FakeHost
    ) -> None:
        host.answer = _raise(HostError("UiPath.Ipc.MethodNotFoundException"))

        assert [ask(), ask("OR.Assets"), ask()] == [START_TOKEN] * 3
        assert host.requests == [None]

    def test_a_scoped_call_that_learns_it_drops_the_host_too(
        self, ask: Ask, host: FakeHost
    ) -> None:
        host.answer = _raise(HostError("System.NotSupportedException"))

        assert [ask("OR.Jobs"), ask()] == [START_TOKEN] * 2
        assert host.requests == ["OR.Jobs"]

    def test_with_no_token_in_the_environment_it_raises_secret_missing(
        self, ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host.answer = _raise(HostError("System.NotSupportedException"))
        monkeypatch.delenv(ENV_UIPATH_ACCESS_TOKEN)

        with pytest.raises(SecretMissingError):
            ask()

    @pytest.mark.parametrize("dropping_scopes", [None, "OR.Jobs"])
    @pytest.mark.parametrize("late_scopes", [None, "OR.Assets"])
    def test_a_call_already_under_way_when_it_is_dropped_does_not_ask_it(
        self,
        start_job: StartJob,
        monkeypatch: pytest.MonkeyPatch,
        dropping_scopes: str | None,
        late_scopes: str | None,
    ) -> None:
        cannot_issue = HostError("UiPath.Ipc.MethodNotFoundException")
        host = start_job(START_TOKEN, FakeHost(_raise(cannot_issue)))
        run_sync = to_thread.run_sync

        async def drop_the_host_first(*args: Any, **kwargs: Any) -> Any:
            assert get_access_token(dropping_scopes) == START_TOKEN
            return await run_sync(*args, **kwargs)

        monkeypatch.setattr(to_thread, "run_sync", drop_the_host_first)

        assert asyncio.run(get_access_token_async(late_scopes)) == START_TOKEN
        assert host.requests == [dropping_scopes]


class TestAHostThatDoesNotAnswerInTime:
    @pytest.fixture(autouse=True)
    def short_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.01)

    def test_an_expired_token_raises_timeout_and_the_request_is_cancelled(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        host = start_job(EXPIRED_START_TOKEN, FakeHost(silent=True))

        with pytest.raises(TimeoutError):
            ask()

        _wait_until(lambda: host.pending[0].cancelled())

    def test_the_held_token_is_returned_and_the_host_asked_again_after_30_seconds(
        self, ask: Ask, start_job: StartJob, clock: FakeClock
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))

        assert ask() == START_TOKEN
        clock.advance(29)
        assert ask() == START_TOKEN
        assert host.requests == [None]
        _wait_until(lambda: host.pending[0].cancelled())
        clock.advance(1)
        assert ask() == START_TOKEN
        assert host.requests == [None, None]

    def test_a_scoped_call_raises_timeout(self, ask: Ask, start_job: StartJob) -> None:
        host = start_job(FRESH_START_TOKEN, FakeHost(silent=True))

        with pytest.raises(TimeoutError):
            ask("OR.Jobs")

        assert host.pending[0].cancelled()


def _three_threads_and_three_tasks(
    monkeypatch: pytest.MonkeyPatch, settle: Callable[[], object]
) -> list[str | BaseException]:
    """What a default call returns or raises in three threads and three tasks.

    ``settle`` runs once all six joined the request to the host.
    """
    joined = _count_joins(monkeypatch)
    from_threads: list[str | BaseException] = []

    def caller() -> None:
        try:
            from_threads.append(get_access_token())
        except Exception as e:
            from_threads.append(e)

    threads = [threading.Thread(target=caller) for _ in range(3)]

    async def scenario() -> list[str | BaseException]:
        tasks = [asyncio.create_task(get_access_token_async()) for _ in range(3)]
        for thread in threads:
            thread.start()
        await asyncio.to_thread(_wait_until, lambda: len(joined) == 6)
        settle()
        return list(await asyncio.gather(*tasks, return_exceptions=True))

    from_tasks = asyncio.run(scenario())
    for thread in threads:
        thread.join(timeout=5)
    return [*from_threads, *from_tasks]


def _a_default_call_and_one_made_while_its_request_is_out(
    ask: Ask, host: FakeHost, monkeypatch: pytest.MonkeyPatch, scopes: str
) -> list[str | None]:
    """What a default call returns, then a call with ``scopes`` made while its request is out.

    The host answers once the later call sent its own request or joined the default one.
    """
    joined = _count_joins(monkeypatch)
    answers: list[str | None] = [None, None]

    def call(index: int, *args: str) -> None:
        answers[index] = ask(*args)

    default = threading.Thread(target=call, args=(0,))
    later = threading.Thread(target=call, args=(1, scopes))
    default.start()
    _wait_until(lambda: joined)
    later.start()
    _wait_until(lambda: len(host.pending) == 2 or len(joined) == 2)
    host.answer_pending()
    for thread in (default, later):
        thread.join(timeout=5)
    return answers


class TestConcurrentCallers:
    def test_callers_in_threads_and_async_code_share_one_request(
        self, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))

        outcomes = _three_threads_and_three_tasks(
            monkeypatch, lambda: host.pending[0].set_result(HOST_TOKEN)
        )

        assert outcomes == [HOST_TOKEN] * 6
        assert host.requests == [None]

    def test_a_shared_request_that_fails_leaves_every_caller_the_held_token(
        self, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        error = HostError("System.UnauthorizedAccessException")

        outcomes = _three_threads_and_three_tasks(
            monkeypatch, lambda: host.pending[0].set_exception(error)
        )

        assert outcomes == [START_TOKEN] * 6
        assert host.requests == [None]

    def test_a_shared_request_that_fails_after_expiry_raises_its_error_in_every_caller(
        self, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(EXPIRED_START_TOKEN, FakeHost(silent=True))
        error = HostError("System.UnauthorizedAccessException")

        outcomes = _three_threads_and_three_tasks(
            monkeypatch, lambda: host.pending[0].set_exception(error)
        )

        assert [_carries(outcome, error) for outcome in outcomes] == [True] * 6
        assert error.__traceback__ is None, "each caller raised its own copy"
        assert host.requests == [None]

    def test_callers_that_join_a_request_late_share_its_30_second_deadline(
        self, start_job: StartJob, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)
        first = _in_thread(get_access_token)
        _wait_until(lambda: joined)
        clock.advance(2)
        assert first() == START_TOKEN
        clock.wall += 300
        clock.mono += 18

        late = [
            _in_thread(get_access_token),
            _in_thread(get_access_token),
            _in_thread(lambda: asyncio.run(get_access_token_async())),
        ]
        _wait_until(lambda: len(joined) == 4)
        clock.mono += 10

        for result in late:
            with pytest.raises(TimeoutError):
                result()
        assert host.requests == [None]
        assert host.pending[0].cancelled()

    def test_a_scoped_call_made_while_a_default_request_is_out_sends_its_own(
        self, ask: Ask, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(
            START_TOKEN,
            FakeHost(
                lambda scopes: f"token for {scopes}" if scopes else HOST_TOKEN,
                silent=True,
            ),
        )

        answers = _a_default_call_and_one_made_while_its_request_is_out(
            ask, host, monkeypatch, "OR.Jobs"
        )

        assert answers == [HOST_TOKEN, "token for OR.Jobs"]
        assert host.requests == [None, "OR.Jobs"]

    def test_a_call_with_blank_scopes_shares_the_default_request(
        self, ask: Ask, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))

        answers = _a_default_call_and_one_made_while_its_request_is_out(
            ask, host, monkeypatch, "  "
        )

        assert answers == [HOST_TOKEN, HOST_TOKEN]
        assert host.requests == [None]

    def test_a_cancelled_caller_leaves_the_shared_request_to_the_others(
        self, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = start_job(START_TOKEN, FakeHost(silent=True))
        joined = _count_joins(monkeypatch)

        async def scenario() -> str:
            first = asyncio.create_task(get_access_token_async())
            await asyncio.to_thread(_wait_until, lambda: joined)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(get_access_token_async())
            await asyncio.to_thread(_wait_until, lambda: len(joined) == 2)
            host.pending[0].set_result(HOST_TOKEN)
            return await second

        assert asyncio.run(scenario()) == HOST_TOKEN
        assert host.requests == [None]
        source = _job_access_token._source
        assert source is not None and source.pending is None

    def test_a_late_answer_after_uninstall_stays_with_its_own_run(
        self, ask: Ask, job_env: None, start_job: StartJob
    ) -> None:
        old = FakeHost(silent=True)
        uninstall = install_job_access_token(JOB_KEY, old.request)
        answers: list[str] = []
        caller = threading.Thread(target=lambda: answers.append(get_access_token()))
        caller.start()
        _wait_until(lambda: old.pending)

        uninstall()
        resumed = start_job(FRESH_START_TOKEN)
        old.pending[0].set_result(HOST_TOKEN)
        caller.join(timeout=5)

        assert answers == [HOST_TOKEN]
        assert ask() == FRESH_START_TOKEN
        assert resumed.requests == []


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


def _logged(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == _job_access_token.__name__
    ]


class TestWhatTheJobLogs:
    @pytest.fixture(autouse=True)
    def capture(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG, logger=_job_access_token.__name__)

    def test_each_streak_of_failures_logs_one_warning_and_the_answer_ending_it_logs_info(
        self,
        ask: Ask,
        start_job: StartJob,
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        failing = _raise(HostError("System.UnauthorizedAccessException"))
        host = start_job(START_TOKEN, FakeHost(failing))
        for _ in range(3):
            assert ask() == START_TOKEN
            clock.advance(30)
        host.answer = lambda scopes: HOST_TOKEN
        assert ask() == HOST_TOKEN
        clock.advance(3300)
        host.answer = _raise(TimeoutError("slow"))
        assert ask() == HOST_TOKEN

        assert _logged(caplog) == [
            (
                logging.WARNING,
                "The job's host did not issue an access token (HostError: "
                "System.UnauthorizedAccessException). Asking again in 30 seconds; "
                "further failures are not logged until it issues one.",
            ),
            (logging.INFO, "The job's host issues access tokens again."),
            (
                logging.WARNING,
                "The job's host did not issue an access token (TimeoutError: slow). "
                "Asking again in 30 seconds; further failures are not logged until it "
                "issues one.",
            ),
        ]
        assert host.requests == [None] * 5
        assert not any(token in caplog.text for token in (START_TOKEN, HOST_TOKEN))

    @pytest.mark.parametrize("scopes", [None, "OR.Jobs"])
    def test_a_host_that_cannot_issue_tokens_is_logged_once_at_info(
        self,
        ask: Ask,
        start_job: StartJob,
        caplog: pytest.LogCaptureFixture,
        scopes: str | None,
    ) -> None:
        start_job(
            START_TOKEN, FakeHost(_raise(HostError("System.NotSupportedException")))
        )

        assert [ask(scopes), ask(), ask("OR.Assets")] == [START_TOKEN] * 3

        assert _logged(caplog) == [
            (
                logging.INFO,
                "The job's host cannot issue access tokens "
                "(System.NotSupportedException); the job uses the token in its "
                "environment.",
            )
        ]

    def test_a_failure_after_the_job_uninstalled_its_host_is_not_logged(
        self, job_env: None, caplog: pytest.LogCaptureFixture
    ) -> None:
        old = FakeHost(silent=True)
        uninstall = install_job_access_token(JOB_KEY, old.request)
        result = _in_thread(get_access_token)
        _wait_until(lambda: old.pending)

        uninstall()
        old.pending[0].set_exception(ConnectionError("gone"))

        assert result() == START_TOKEN
        assert _logged(caplog) == []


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
    def test_a_fresh_starting_token_is_kept_without_asking(
        self, follow: Follow, start_job: StartJob
    ) -> None:
        host = start_job(FRESH_START_TOKEN)

        assert follow(FRESH_START_TOKEN) == FRESH_START_TOKEN
        assert host.requests == []

    def test_the_starting_token_near_expiry_is_exchanged_for_the_hosts_token(
        self, follow: Follow, host: FakeHost
    ) -> None:
        assert [follow(START_TOKEN), follow(START_TOKEN)] == [HOST_TOKEN] * 2
        assert host.requests == [None]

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
        assert follow(START_TOKEN) == HOST_TOKEN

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
    def test_a_failed_request_for_an_expired_token_keeps_the_token(
        self,
        follow: Follow,
        start_job: StartJob,
        answer: Callable[[str | None], Any],
    ) -> None:
        host = start_job(EXPIRED_START_TOKEN, FakeHost(answer))

        assert follow(EXPIRED_START_TOKEN) == EXPIRED_START_TOKEN
        assert follow(EXPIRED_START_TOKEN) == EXPIRED_START_TOKEN
        assert host.requests == [None]

    def test_a_host_that_does_not_answer_in_time_keeps_the_token(
        self, follow: Follow, start_job: StartJob, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.01)
        host = start_job(EXPIRED_START_TOKEN, FakeHost(silent=True))

        assert follow(EXPIRED_START_TOKEN) == EXPIRED_START_TOKEN
        _wait_until(lambda: host.pending[0].cancelled())

    def test_in_the_quiet_period_after_a_failure_the_hosts_held_token_replaces_the_starting_token(
        self, follow: Follow, host: FakeHost, clock: FakeClock
    ) -> None:
        assert follow(START_TOKEN) == HOST_TOKEN
        clock.advance(3400)
        host.answer = _raise(HostError("System.UnauthorizedAccessException"))

        assert follow(START_TOKEN) == HOST_TOKEN
        clock.advance(5)
        assert follow(START_TOKEN) == HOST_TOKEN
        assert host.requests == [None, None]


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
    async def test_a_fresh_starting_token_is_sent_without_asking(
        self,
        httpx_mock: HTTPXMock,
        start_job: StartJob,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        host = start_job(FRESH_START_TOKEN)
        job_config.secret = FRESH_START_TOKEN
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {FRESH_START_TOKEN}"] * 2
        assert host.requests == []

    @pytest.mark.anyio
    async def test_near_expiry_the_hosts_token_is_sent(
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

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {HOST_TOKEN}"] * 2
        assert host.requests == [None]

    @pytest.mark.anyio
    async def test_a_failed_request_sends_the_starting_token(
        self,
        httpx_mock: HTTPXMock,
        start_job: StartJob,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        error = HostError("System.UnauthorizedAccessException")
        host = start_job(EXPIRED_START_TOKEN, FakeHost(_raise(error)))
        job_config.secret = EXPIRED_START_TOKEN
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {EXPIRED_START_TOKEN}"] * 2
        assert host.requests == [None]

    @pytest.mark.anyio
    async def test_a_client_kept_from_an_earlier_run_of_the_job_sends_the_jobs_token(
        self,
        httpx_mock: HTTPXMock,
        start_job: StartJob,
        job_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, json={})
        httpx_mock.add_response(url=url, json={})
        host = start_job(FRESH_START_TOKEN)
        job_config.secret = "earlier-run-token"
        service = BaseService(config=job_config, execution_context=execution_context)

        service.request("GET", "/endpoint")
        await service.request_async("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {FRESH_START_TOKEN}"] * 2
        assert host.requests == []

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


class TestUiPathFactory:
    def test_a_client_built_from_the_jobs_environment_sends_the_jobs_token(
        self, httpx_mock: HTTPXMock, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_BASE_URL, URL)
        httpx_mock.add_response(url=f"{URL}/endpoint", json={})
        api_client = UiPath().api_client
        assert host.requests == [], "building the client asks the host nothing"

        api_client.request("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {HOST_TOKEN}"]
        assert host.requests == [None]

    def test_a_client_given_an_explicit_secret_never_asks(
        self, httpx_mock: HTTPXMock, host: FakeHost, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_BASE_URL, URL)
        httpx_mock.add_response(url=f"{URL}/endpoint", json={})
        sdk = UiPath(secret=START_TOKEN)

        sdk.api_client.request("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {START_TOKEN}"]
        assert host.requests == []
