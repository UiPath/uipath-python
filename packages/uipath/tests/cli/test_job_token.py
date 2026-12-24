"""Tests for the job's access token requests to its host."""

import asyncio
import os
import threading
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any

import pytest

from tests.conftest import START_TOKEN
from uipath._cli import _job_api
from uipath.platform.common import get_access_token, get_access_token_async

JOB_ID = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
UNATTENDED = "UNATTENDED_USER_ACCESS_TOKEN"
ACCESS = "UIPATH_ACCESS_TOKEN"


class FakeJobApi:
    """Fake job API proxy; answers "fresh" and records the thread of each request."""

    def __init__(self) -> None:
        self.requests: list[Any] = []
        self.threads: list[str] = []

    async def GetUserAccessToken(self, request: Any) -> Any:
        self.requests.append(request)
        self.threads.append(threading.current_thread().name)
        return "fresh"


@pytest.fixture(autouse=True)
def job_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_ID)
    monkeypatch.setenv(ACCESS, START_TOKEN)
    monkeypatch.delenv(UNATTENDED, raising=False)


@pytest.fixture
def ipc_loop() -> Iterator[asyncio.AbstractEventLoop]:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=loop.run_forever, name="test-ipc-loop", daemon=True
    )
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=5)
    loop.close()


class TestCallsOnTheIpcLoopThread:
    def test_a_synchronous_call_fails_at_once(
        self, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        api = FakeJobApi()
        _job_api.install_access_token_requests(JOB_ID, None, api, ipc_loop)

        async def on_the_ipc_loop() -> str:
            return get_access_token()

        with pytest.raises(RuntimeError, match="thread that runs the job's IPC"):
            asyncio.run_coroutine_threadsafe(on_the_ipc_loop(), ipc_loop).result(5)
        assert api.requests == []

    def test_an_async_call_after_a_refused_one_gets_the_hosts_token(
        self, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        api = FakeJobApi()
        _job_api.install_access_token_requests(JOB_ID, None, api, ipc_loop)

        async def refused() -> str:
            return get_access_token()

        async def awaited() -> str:
            return await get_access_token_async()

        with pytest.raises(RuntimeError, match="thread that runs the job's IPC"):
            asyncio.run_coroutine_threadsafe(refused(), ipc_loop).result(5)
        token = asyncio.run_coroutine_threadsafe(awaited(), ipc_loop).result(5)

        assert token == "fresh"
        assert len(api.requests) == 1

    def test_an_async_call_gets_the_hosts_token(
        self, ipc_loop: asyncio.AbstractEventLoop
    ) -> None:
        api = FakeJobApi()
        _job_api.install_access_token_requests(JOB_ID, None, api, ipc_loop)

        async def on_the_ipc_loop() -> str:
            return await get_access_token_async()

        token = asyncio.run_coroutine_threadsafe(on_the_ipc_loop(), ipc_loop).result(5)

        assert token == "fresh"
        assert api.threads == ["test-ipc-loop"]


def test_token_request_dto_wire_keys_are_pinned() -> None:
    serialization = pytest.importorskip("uipath_ipc.wire.serialization")
    request = _job_api.PythonUserAccessTokenRequestDto(jobKey="j")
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
        return f"wire-token-{len(self.received)}"


def test_a_connected_job_gets_its_token_from_the_host_over_the_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("uipath_ipc")
    _isolate_output_sinks(monkeypatch)
    api = _WireApi()
    pipe = _unique_pipe()
    stop = _serve_jobapi_in_background(pipe, api)
    try:

        async def scenario() -> None:
            async with _job_api.handler_ipc_connection(pipe, JOB_ID, 5):
                # Called on the job's own loop thread, as synchronous job code does.
                assert get_access_token() == "wire-token-1"
                assert await get_access_token_async("OR.Jobs") == "wire-token-2"
                assert get_access_token() == "wire-token-3"
            # Teardown stops the requests.
            assert get_access_token() == START_TOKEN

        asyncio.run(scenario())
    finally:
        stop()

    # The server deserializes against the contract, so these are typed DTOs after a round trip.
    assert [(r.jobKey, r.resumeVersion, r.scopes) for r in api.received] == [
        (JOB_ID, 5, None),
        (JOB_ID, 5, "OR.Jobs"),
        (JOB_ID, 5, None),
    ]


def _old_job_api_contract() -> type:
    """IPythonJobApi as served by a host from before the token call."""
    methods = {
        name: getattr(_job_api.IPythonJobApi, name)
        for name in vars(_job_api.IPythonJobApi)
        if not name.startswith("_") and name != "GetUserAccessToken"
    }
    return type("IPythonJobApi", (), methods)


def test_a_host_without_the_method_leaves_the_job_its_environment_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("uipath_ipc")
    _isolate_output_sinks(monkeypatch)
    api = _WireApi()
    pipe = _unique_pipe()
    stop = _serve_jobapi_in_background(pipe, api, contract=_old_job_api_contract())
    try:

        async def scenario() -> None:
            async with _job_api.handler_ipc_connection(pipe, JOB_ID, None):
                assert get_access_token() == START_TOKEN
                assert await get_access_token_async("OR.Jobs") == START_TOKEN

        asyncio.run(scenario())
    finally:
        stop()

    assert api.received == []
