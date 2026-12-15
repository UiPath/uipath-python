"""The job's access token requests, sent to the job's host over the job API."""

import asyncio
import os
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from typing import Any

import pytest

from tests.conftest import START_TOKEN
from uipath._cli import _job_api
from uipath._cli._job_api import PythonUserAccessTokenRequestDto
from uipath.platform.common import (
    _job_access_token,
    get_access_token,
    get_access_token_async,
)

JOB_KEY = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
HOST_TOKEN = "host-token"


@pytest.fixture(autouse=True)
def job_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", START_TOKEN)
    monkeypatch.delenv("UNATTENDED_USER_ACCESS_TOKEN", raising=False)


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


class NoAnswer:
    """An answer that waits on the IPC loop until its request is cancelled."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()

    async def __call__(self, request: PythonUserAccessTokenRequestDto) -> str:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return ""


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
def start_job(ipc_loop: asyncio.AbstractEventLoop) -> StartJob:
    """Run the job, its requests answered by ``api`` on the IPC loop."""

    def start(api: FakeJobApi | None = None) -> FakeJobApi:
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


class TestAHostThatDoesNotAnswerInTime:
    @pytest.fixture(autouse=True)
    def short_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(_job_access_token, "_REQUEST_TIMEOUT_S", 0.05)

    def test_the_call_raises_timeout_and_its_request_is_cancelled_on_the_ipc_loop(
        self, ask: Ask, start_job: StartJob
    ) -> None:
        no_answer = NoAnswer()
        start_job(FakeJobApi(no_answer))

        with pytest.raises(TimeoutError):
            ask()

        assert no_answer.cancelled.wait(timeout=5)


class TestCallsOnTheIpcLoopThread:
    def test_a_synchronous_call_fails_at_once(
        self, start_job: StartJob, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        api = start_job()

        async def on_the_ipc_loop() -> str:
            return get_access_token()

        with pytest.raises(RuntimeError, match="thread that runs the job's IPC"):
            asyncio.run_coroutine_threadsafe(on_the_ipc_loop(), ipc_loop).result(5)
        assert api.requests == []

    def test_an_async_call_gets_the_hosts_token(
        self, start_job: StartJob, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        api = start_job()

        async def on_the_ipc_loop() -> str:
            return await get_access_token_async()

        token = asyncio.run_coroutine_threadsafe(on_the_ipc_loop(), ipc_loop).result(5)

        assert token == HOST_TOKEN
        assert api.threads == ["test-ipc-loop"]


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
        return f"wire-{len(self.received)}"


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
                assert get_access_token() == "wire-1"
                assert await get_access_token_async("OR.Jobs") == "wire-2"
                assert get_access_token() == "wire-3"
            assert get_access_token() == START_TOKEN

        asyncio.run(scenario())
    finally:
        stop()

    # The server deserializes against the contract, so these are typed DTOs after a round trip.
    assert api.received == [
        _dto(None, resume_version=5),
        _dto("OR.Jobs", resume_version=5),
        _dto(None, resume_version=5),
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
