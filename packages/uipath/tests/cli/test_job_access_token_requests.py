"""The job's access token requests, sent to the job's host over the job API."""

import asyncio
import os
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from typing import Any

import pytest

from tests.conftest import JOB_START, FakeClock, jwt_token
from uipath._cli import _job_api
from uipath._cli._job_api import PythonUserAccessTokenRequestDto
from uipath.platform.common import (
    _job_access_token,
    get_access_token,
    get_access_token_async,
)

JOB_KEY = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
# 200 seconds left: inside the 5-minute window, so a default call asks the host.
START_TOKEN = jwt_token("start", JOB_START + 200)
FRESH_START_TOKEN = jwt_token("start", JOB_START + 3600)
EXPIRED_START_TOKEN = jwt_token("start", JOB_START - 10)
HOST_TOKEN = jwt_token("host", JOB_START + 3600)

pytestmark = pytest.mark.usefixtures("job_clock")


@pytest.fixture(autouse=True)
def job_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", START_TOKEN)
    monkeypatch.delenv("UNATTENDED_USER_ACCESS_TOKEN", raising=False)


@pytest.fixture(autouse=True)
def waits_follow_the_job_clock(
    monkeypatch: pytest.MonkeyPatch, job_clock: FakeClock
) -> None:
    """A caller waits for the host until it answers or ``job_clock`` reaches the caller's deadline."""

    def wait_settled(pending: Any, until: float) -> bool:
        deadline = time.monotonic() + 5
        while not pending.settled.is_set():
            if job_clock.mono >= until:
                return False
            assert time.monotonic() < deadline, "still waiting on the job clock"
            time.sleep(0.001)
        return True

    monkeypatch.setattr(_job_access_token, "_wait_settled", wait_settled)


@pytest.fixture
def ipc_loop() -> Iterator[asyncio.AbstractEventLoop]:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=loop.run_forever, name="test-ipc-loop", daemon=True
    )
    thread.start()
    yield loop

    async def cancel_unanswered_requests() -> None:
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run_coroutine_threadsafe(cancel_unanswered_requests(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=5)
    loop.close()


Answer = Callable[[PythonUserAccessTokenRequestDto], Awaitable[str]]


def _answer_with(token: str) -> Answer:
    async def answer(request: PythonUserAccessTokenRequestDto) -> str:
        return token

    return answer


def _fail_with(error: Exception) -> Answer:
    async def answer(request: PythonUserAccessTokenRequestDto) -> str:
        raise error

    return answer


class HeldAnswer:
    """An answer that waits on the IPC loop until the test releases it."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._released = asyncio.Event()
        self._token = ""
        self.cancelled = threading.Event()

    async def __call__(self, request: PythonUserAccessTokenRequestDto) -> str:
        try:
            await self._released.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return self._token

    def release(self, token: str) -> None:
        self._token = token
        self._loop.call_soon_threadsafe(self._released.set)


class HostError(Exception):
    """An error the host answered with, named by its .NET type."""

    def __init__(self, type_name: str) -> None:
        super().__init__(type_name)
        self.type_name = type_name


class FakeJobApi:
    """Answers each token request with ``answer``, and records the request and its thread."""

    def __init__(self, answer: Answer | None = None) -> None:
        self.answer = answer or _answer_with(HOST_TOKEN)
        self.requests: list[PythonUserAccessTokenRequestDto] = []
        self.threads: list[str] = []

    async def GetUserAccessToken(self, request: PythonUserAccessTokenRequestDto) -> str:
        self.requests.append(request)
        self.threads.append(threading.current_thread().name)
        return await self.answer(request)


def _dto(
    scopes: str | None = None, resume_version: int | None = None
) -> PythonUserAccessTokenRequestDto:
    return PythonUserAccessTokenRequestDto(
        jobKey=JOB_KEY, resumeVersion=resume_version, scopes=scopes
    )


StartJob = Callable[..., FakeJobApi]


@pytest.fixture
def start_job(
    monkeypatch: pytest.MonkeyPatch, ipc_loop: asyncio.AbstractEventLoop
) -> StartJob:
    """Run the job started with ``start_token``, its requests answered by ``api`` on the IPC loop."""

    def start(
        start_token: str = START_TOKEN, api: FakeJobApi | None = None
    ) -> FakeJobApi:
        monkeypatch.setenv("UIPATH_ACCESS_TOKEN", start_token)
        api = api or FakeJobApi()
        _job_api.install_access_token_requests(JOB_KEY, None, api, ipc_loop)
        return api

    return start


Ask = Callable[..., str]


@pytest.fixture(params=["sync", "async"])
def ask(request: pytest.FixtureRequest) -> Ask:
    """get_access_token, or its async twin run to completion."""
    if request.param == "sync":
        return get_access_token

    def ask_async(*args: Any) -> str:
        return asyncio.run(get_access_token_async(*args))

    return ask_async


def _wait_until(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.005)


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


def _in_thread(call: Callable[[], str]) -> Callable[[], str]:
    """Run ``call`` in a thread; the returned function joins it and returns its result."""
    results: list[str] = []
    thread = threading.Thread(target=lambda: results.append(call()))
    thread.start()

    def result() -> str:
        thread.join(timeout=5)
        assert results, "the call did not return"
        return results[0]

    return result


def test_requests_carry_the_job_and_its_scopes_to_the_callback_on_its_loop(
    ipc_loop: asyncio.AbstractEventLoop,
) -> None:
    api = FakeJobApi()
    uninstall = _job_api.install_access_token_requests(JOB_KEY, 7, api, ipc_loop)
    try:
        assert get_access_token() == HOST_TOKEN
        assert get_access_token("OR.Jobs OR.Folders") == HOST_TOKEN
    finally:
        uninstall()

    assert api.requests == [
        _dto(None, resume_version=7),
        _dto("OR.Jobs OR.Folders", resume_version=7),
    ]
    assert api.threads == ["test-ipc-loop", "test-ipc-loop"]


async def test_async_requests_carry_the_job_and_its_scopes_to_the_callback_on_its_loop(
    ipc_loop: asyncio.AbstractEventLoop,
) -> None:
    api = FakeJobApi()
    uninstall = _job_api.install_access_token_requests(JOB_KEY, None, api, ipc_loop)
    try:
        assert await get_access_token_async() == HOST_TOKEN
        assert await get_access_token_async("OR.Jobs") == HOST_TOKEN
    finally:
        uninstall()

    assert api.requests == [_dto(None), _dto("OR.Jobs")]
    assert api.threads == ["test-ipc-loop", "test-ipc-loop"]


class TestTheHeldToken:
    def test_a_fresh_starting_token_is_returned_without_asking(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        api = start_job(FRESH_START_TOKEN)

        assert [ask(), ask()] == [FRESH_START_TOKEN] * 2
        assert api.requests == []

    def test_inside_the_5_minute_window_the_hosts_token_replaces_it_and_is_held(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        api = start_job(START_TOKEN)

        assert [ask(), ask()] == [HOST_TOKEN] * 2
        assert api.requests == [_dto()]

    def test_an_answer_with_5_minutes_or_less_left_is_held_for_30_seconds(
        self, ask: Ask, start_job: StartJob, job_clock: FakeClock
    ) -> None:
        short = jwt_token("host", JOB_START + 250)
        api = start_job(START_TOKEN, FakeJobApi(_answer_with(short)))

        assert ask() == short
        job_clock.advance(29)
        assert ask() == short
        assert api.requests == [_dto()]
        job_clock.advance(1)
        assert ask() == short
        assert api.requests == [_dto(), _dto()]

    def test_an_expired_token_is_replaced_by_the_hosts(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        api = start_job(EXPIRED_START_TOKEN)

        assert ask() == HOST_TOKEN
        assert api.requests == [_dto()]

    def test_with_the_host_down_the_held_token_answers_until_it_expires(
        self, ask: Ask, start_job: StartJob, job_clock: FakeClock
    ) -> None:
        error = HostError("System.UnauthorizedAccessException")
        api = start_job(START_TOKEN, FakeJobApi(_fail_with(error)))

        assert ask() == START_TOKEN
        job_clock.advance(29)
        assert ask() == START_TOKEN
        assert api.requests == [_dto()]
        job_clock.advance(200)
        with pytest.raises(HostError):
            ask()
        assert api.requests == [_dto(), _dto()]

    def test_an_expired_token_with_the_host_down_raises_then_names_the_expiry(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        error = HostError("System.UnauthorizedAccessException")
        api = start_job(EXPIRED_START_TOKEN, FakeJobApi(_fail_with(error)))

        with pytest.raises(HostError):
            ask()
        with pytest.raises(RuntimeError, match="expired") as quiet:
            ask()

        assert isinstance(quiet.value.__cause__, HostError)
        assert api.requests == [_dto()]

    def test_a_starting_token_without_exp_asks_the_host(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        api = start_job("opaque-start-token")

        assert ask() == HOST_TOKEN
        assert api.requests == [_dto()]

    def test_a_scoped_call_asks_each_time_and_leaves_the_held_token(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        api = start_job(FRESH_START_TOKEN)

        assert [ask("OR.Jobs"), ask("OR.Jobs"), ask()] == [
            HOST_TOKEN,
            HOST_TOKEN,
            FRESH_START_TOKEN,
        ]
        assert api.requests == [_dto("OR.Jobs"), _dto("OR.Jobs")]

    def test_a_host_that_cannot_issue_tokens_is_dropped_for_the_run(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        error = HostError("UiPath.Ipc.MethodNotFoundException")
        api = start_job(EXPIRED_START_TOKEN, FakeJobApi(_fail_with(error)))

        assert [ask(), ask("OR.Jobs")] == [EXPIRED_START_TOKEN] * 2
        assert api.requests == [_dto()]


class TestAHostThatDoesNotAnswerInTime:
    @pytest.fixture(autouse=True)
    def short_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.05)

    def test_an_expired_token_raises_timeout_and_the_request_is_cancelled_on_the_ipc_loop(
        self, ask: Ask, start_job: StartJob, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        held = HeldAnswer(ipc_loop)
        start_job(EXPIRED_START_TOKEN, FakeJobApi(held))

        with pytest.raises(TimeoutError):
            ask()

        assert held.cancelled.wait(timeout=5)

    def test_the_held_token_answers_while_it_has_not_expired(
        self, ask: Ask, start_job: StartJob, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        held = HeldAnswer(ipc_loop)
        api = start_job(START_TOKEN, FakeJobApi(held))

        assert [ask(), ask()] == [START_TOKEN] * 2
        assert api.requests == [_dto()]


class TestASlowHost:
    def test_the_caller_leaves_at_2_seconds_and_the_late_answer_is_held(
        self,
        ask: Ask,
        start_job: StartJob,
        ipc_loop: asyncio.AbstractEventLoop,
        job_clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        held = HeldAnswer(ipc_loop)
        api = start_job(START_TOKEN, FakeJobApi(held))
        joined = _count_joins(monkeypatch)
        result = _in_thread(ask)
        _wait_until(lambda: joined)

        job_clock.advance(2)
        assert result() == START_TOKEN
        held.release(HOST_TOKEN)

        assert joined[0].pending.settled.wait(timeout=5)
        assert ask() == HOST_TOKEN
        assert api.requests == [_dto()]

    def test_a_request_nobody_waits_on_is_cancelled_on_the_ipc_loop_at_its_deadline(
        self,
        ask: Ask,
        start_job: StartJob,
        ipc_loop: asyncio.AbstractEventLoop,
        job_clock: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.3)
        held = HeldAnswer(ipc_loop)
        start_job(START_TOKEN, FakeJobApi(held))
        joined = _count_joins(monkeypatch)
        result = _in_thread(ask)
        _wait_until(lambda: joined)

        job_clock.advance(2)
        assert result() == START_TOKEN

        assert held.cancelled.wait(timeout=5)


class TestCallsOnTheIpcLoopThread:
    def test_a_synchronous_call_fails_at_once(
        self, start_job: StartJob, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        api = start_job(EXPIRED_START_TOKEN)

        async def on_the_ipc_loop() -> str:
            return get_access_token()

        with pytest.raises(RuntimeError, match="thread that runs the job's IPC"):
            asyncio.run_coroutine_threadsafe(on_the_ipc_loop(), ipc_loop).result(5)
        assert api.requests == []

    def test_an_async_call_gets_the_hosts_token(
        self, start_job: StartJob, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        api = start_job(EXPIRED_START_TOKEN)

        async def on_the_ipc_loop() -> str:
            return await get_access_token_async()

        token = asyncio.run_coroutine_threadsafe(on_the_ipc_loop(), ipc_loop).result(5)

        assert token == HOST_TOKEN
        assert api.threads == ["test-ipc-loop"]


def test_callers_in_threads_and_async_code_share_one_request(
    start_job: StartJob,
    ipc_loop: asyncio.AbstractEventLoop,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = HeldAnswer(ipc_loop)
    api = start_job(START_TOKEN, FakeJobApi(held))
    joined = _count_joins(monkeypatch)
    from_threads: list[str] = []
    threads = [
        threading.Thread(target=lambda: from_threads.append(get_access_token()))
        for _ in range(3)
    ]

    async def scenario() -> list[str]:
        tasks = [asyncio.create_task(get_access_token_async()) for _ in range(3)]
        for thread in threads:
            thread.start()
        await asyncio.to_thread(_wait_until, lambda: len(joined) == 6)
        held.release(HOST_TOKEN)
        return list(await asyncio.gather(*tasks))

    from_tasks = asyncio.run(scenario())
    for thread in threads:
        thread.join(timeout=5)

    assert from_tasks == [HOST_TOKEN] * 3
    assert from_threads == [HOST_TOKEN] * 3
    assert api.requests == [_dto()]


def test_a_late_answer_after_uninstall_stays_with_its_own_run(
    ask: Ask, start_job: StartJob, ipc_loop: asyncio.AbstractEventLoop
) -> None:
    held = HeldAnswer(ipc_loop)
    old = FakeJobApi(held)
    uninstall = _job_api.install_access_token_requests(JOB_KEY, 1, old, ipc_loop)
    answers: list[str] = []
    caller = threading.Thread(target=lambda: answers.append(get_access_token()))
    caller.start()
    _wait_until(lambda: old.requests)

    uninstall()
    resumed = start_job(FRESH_START_TOKEN)
    held.release(HOST_TOKEN)
    caller.join(timeout=5)

    assert answers == [HOST_TOKEN]
    assert ask() == FRESH_START_TOKEN
    assert resumed.requests == []


async def test_after_uninstall_the_job_gets_the_environment_token(
    ipc_loop: asyncio.AbstractEventLoop,
) -> None:
    api = FakeJobApi()
    uninstall = _job_api.install_access_token_requests(JOB_KEY, None, api, ipc_loop)

    uninstall()

    assert get_access_token() == START_TOKEN
    assert await get_access_token_async() == START_TOKEN
    assert api.requests == []


def test_shutting_the_connection_down_uninstalls_the_token_requests() -> None:
    class _Client:
        async def aclose(self) -> None:
            return None

    api = FakeJobApi()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    uninstall = _job_api.install_access_token_requests(JOB_KEY, None, api, loop)
    conn = _job_api._HandlerIpcConnection(_Client(), loop, thread, None, uninstall)

    conn._shutdown()

    assert not thread.is_alive()
    assert get_access_token() == START_TOKEN
    assert api.requests == []


def test_token_request_dto_wire_keys_are_pinned() -> None:
    serialization = pytest.importorskip("uipath_ipc.wire.serialization")
    request = PythonUserAccessTokenRequestDto(jobKey="j")
    assert set(serialization.to_wire(request)) == {"jobKey", "resumeVersion", "scopes"}


# -- over a real pipe ---------------------------------------------------------------------

_pipe_counter = 0


def _unique_pipe() -> str:
    global _pipe_counter
    _pipe_counter += 1
    return f"uipath-jobtoken-test-{os.getpid()}-{_pipe_counter}"


def _isolate_output_sinks(monkeypatch: pytest.MonkeyPatch) -> None:
    from uipath.runtime import output_sinks

    monkeypatch.setattr(
        output_sinks, "_log_handler", ContextVar("test_log_handler", default=None)
    )
    monkeypatch.setattr(
        output_sinks, "_result_sink", ContextVar("test_result_sink", default=None)
    )


def _serve_jobapi_in_background(
    pipe: str, api: Any, contract: Any = None
) -> Callable[[], None]:
    """Host ``api`` as IPythonJobApi on ``pipe`` on its own loop/thread; returns stop()."""
    from uipath_ipc import IpcServer, NamedPipeServerTransport

    loop = asyncio.new_event_loop()
    ready = threading.Event()
    holder: dict[str, Any] = {}

    async def _serve() -> None:
        server = IpcServer(
            transport=NamedPipeServerTransport(pipe),
            services={contract or _job_api.IPythonJobApi: api},
            request_timeout=None,
        )
        holder["server"] = server
        async with server:
            ready.set()
            await server.serve_forever()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(_serve())
        except Exception:
            pass
        finally:
            loop.close()

    thread = threading.Thread(target=_run, name="jobtoken-test-server", daemon=True)
    thread.start()
    if not ready.wait(timeout=10):
        raise TimeoutError(f"job-api test server on {pipe!r} did not start")

    def stop() -> None:
        server = holder.get("server")
        if server is not None:
            try:
                asyncio.run_coroutine_threadsafe(server.aclose(), loop).result(
                    timeout=10
                )
            except Exception:
                pass
        thread.join(timeout=10)

    return stop


class _WireApi(_job_api.IPythonJobApi):
    def __init__(self) -> None:
        self.received: list[Any] = []

    async def SendLog(self, log: Any) -> None:
        return None

    async def SetResult(self, result: Any) -> bool:
        return True

    async def GetUserAccessToken(self, request: Any) -> str:
        self.received.append(request)
        return jwt_token(f"wire-{len(self.received)}", JOB_START + 3600)


def _old_job_api_contract() -> type:
    """IPythonJobApi as served by a host from before the token call."""
    methods = {
        name: getattr(_job_api.IPythonJobApi, name)
        for name in vars(_job_api.IPythonJobApi)
        if not name.startswith("_") and name != "GetUserAccessToken"
    }
    return type("IPythonJobApi", (), methods)


def test_a_connected_job_gets_its_token_from_the_host_over_the_pipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("uipath_ipc")
    _isolate_output_sinks(monkeypatch)
    api = _WireApi()
    pipe = _unique_pipe()
    stop = _serve_jobapi_in_background(pipe, api)
    try:

        async def scenario() -> None:
            async with _job_api.handler_ipc_connection(pipe, JOB_KEY, 5):
                # Called on the job's own loop thread, as synchronous job code does.
                assert get_access_token() == jwt_token("wire-1", JOB_START + 3600)
                assert await get_access_token_async("OR.Jobs") == jwt_token(
                    "wire-2", JOB_START + 3600
                )
                assert get_access_token() == jwt_token("wire-1", JOB_START + 3600)
            assert get_access_token() == START_TOKEN

        asyncio.run(scenario())
    finally:
        stop()

    # The server deserializes against the contract, so these are typed DTOs after a round trip.
    assert api.received == [
        _dto(None, resume_version=5),
        _dto("OR.Jobs", resume_version=5),
    ]


def test_a_host_without_the_token_call_leaves_the_job_its_environment_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("uipath_ipc")
    _isolate_output_sinks(monkeypatch)
    api = _WireApi()
    pipe = _unique_pipe()
    stop = _serve_jobapi_in_background(pipe, api, contract=_old_job_api_contract())
    try:

        async def scenario() -> None:
            async with _job_api.handler_ipc_connection(pipe, JOB_KEY, None):
                assert get_access_token() == START_TOKEN
                assert await get_access_token_async("OR.Jobs") == START_TOKEN

        asyncio.run(scenario())
    finally:
        stop()

    assert api.received == []
