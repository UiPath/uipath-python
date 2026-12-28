import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal

import pytest
from aiohttp import WSCloseCode, WSMsgType, web
from aiohttp.test_utils import TestServer
from pysignalr.client import SignalRClient

from tests.conftest import START_TOKEN, FakeJobTokenHost, host_token
from uipath._cli._debug import _bridge
from uipath._cli._debug._bridge import SignalRDebugBridge
from uipath.runtime import UiPathRuntimeResult, UiPathRuntimeStatus

RECORD_SEPARATOR = "\x1e"


class _Hub:
    def __init__(self) -> None:
        self.upgrade_cookies: list[str | None] = []
        self.invocations: list[dict[str, Any]] = []

    async def negotiate(self, request: web.Request) -> web.Response:
        response = web.json_response({"connectionId": "conn-1", "negotiateVersion": 0})
        response.set_cookie("affinity", "backend-1")
        return response

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        self.upgrade_cookies.append(request.headers.get("Cookie"))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            for record in filter(None, message.data.split(RECORD_SEPARATOR)):
                frame = json.loads(record)
                if "protocol" in frame:
                    await ws.send_str("{}" + RECORD_SEPARATOR)
                elif frame.get("type") == 1:
                    self.invocations.append(frame)
                    if "invocationId" in frame:
                        completion = {
                            "type": 3,
                            "invocationId": frame["invocationId"],
                            "error": "command rejected",
                        }
                        await ws.send_str(json.dumps(completion) + RECORD_SEPARATOR)
        return ws


@pytest.fixture
async def hub() -> AsyncIterator[tuple[_Hub, str]]:
    state = _Hub()
    app = web.Application()
    app.router.add_post("/hub/negotiate", state.negotiate)
    app.router.add_get("/hub", state.websocket)
    server = TestServer(app)
    await server.start_server()
    # aiohttp's default cookie jar ignores cookies from IP-address hosts.
    yield state, str(server.make_url("/hub")).replace("127.0.0.1", "localhost")
    await server.close()


async def test_websocket_upgrade_sends_the_negotiate_cookie(
    hub: tuple[_Hub, str],
) -> None:
    state, url = hub
    client = SignalRClient(url, connection_timeout=1)
    opened = asyncio.Event()

    async def on_open() -> None:
        opened.set()

    client.on_open(on_open)
    run_task = asyncio.create_task(client.run())
    try:
        await asyncio.wait_for(opened.wait(), timeout=5)
    finally:
        run_task.cancel()
        await asyncio.gather(run_task, return_exceptions=True)

    assert state.upgrade_cookies == ["affinity=backend-1"]


async def test_hub_side_send_error_reaches_the_error_handler(
    hub: tuple[_Hub, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state, url = hub
    bridge = SignalRDebugBridge(hub_url=url)
    errors: list[Any] = []

    async def record_error(error: Any) -> None:
        errors.append(error)

    monkeypatch.setattr(bridge, "_handle_error", record_error)
    await bridge.connect()
    try:
        await bridge._send("OnExecutionStarted", {"job": "1"})
        for _ in range(50):
            if errors:
                break
            await asyncio.sleep(0.05)
    finally:
        await bridge.disconnect()

    assert state.invocations[0]["target"] == "SendCommand"
    assert "invocationId" in state.invocations[0]
    assert [error.error for error in errors] == ["command rejected"]


class _RelayHub:
    def __init__(
        self,
        *,
        acknowledges: bool = True,
        ends_connection: Literal["abort", "close_with_error"] | None = None,
    ) -> None:
        self.acknowledges = acknowledges
        self.ends_connection = ends_connection
        self.relayed: list[str] = []

    async def negotiate(self, request: web.Request) -> web.Response:
        return web.json_response({"connectionId": "conn-1", "negotiateVersion": 0})

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        commands: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        dispatcher = asyncio.create_task(self._dispatch(ws, commands))
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                for record in filter(None, message.data.split(RECORD_SEPARATOR)):
                    frame = json.loads(record)
                    if "protocol" in frame:
                        await ws.send_str("{}" + RECORD_SEPARATOR)
                    elif frame.get("type") == 1 and self.ends_connection == "abort":
                        await ws.close(code=WSCloseCode.MESSAGE_TOO_BIG)
                    elif frame.get("type") == 1 and self.ends_connection:
                        close = {"type": 7, "error": "Connection closed with an error."}
                        await ws.send_str(json.dumps(close) + RECORD_SEPARATOR)
                        await ws.close()
                    elif frame.get("type") == 1:
                        commands.put_nowait(frame)
        finally:
            dispatcher.cancel()
            await asyncio.gather(dispatcher, return_exceptions=True)
        return ws

    async def _dispatch(
        self, ws: web.WebSocketResponse, commands: asyncio.Queue[dict[str, Any]]
    ) -> None:
        while True:
            frame = await commands.get()
            await asyncio.sleep(0.05)
            self.relayed.append(frame["arguments"][0])
            if self.acknowledges:
                completion = {"type": 3, "invocationId": frame["invocationId"]}
                await ws.send_str(json.dumps(completion) + RECORD_SEPARATOR)


@pytest.fixture
async def serve() -> AsyncIterator[Callable[[Any], Awaitable[str]]]:
    servers: list[TestServer] = []

    async def start(state: Any) -> str:
        app = web.Application()
        app.router.add_post("/hub/negotiate", state.negotiate)
        app.router.add_get("/hub", state.websocket)
        server = TestServer(app)
        await server.start_server()
        servers.append(server)
        return str(server.make_url("/hub"))

    yield start
    for server in servers:
        await server.close()


def _completed() -> UiPathRuntimeResult:
    return UiPathRuntimeResult(
        status=UiPathRuntimeStatus.SUCCESSFUL, output={"greeting": "Hello"}
    )


async def test_disconnect_waits_until_the_hub_relays_the_last_command(
    serve: Callable[[_RelayHub], Awaitable[str]],
) -> None:
    state = _RelayHub()
    bridge = SignalRDebugBridge(hub_url=await serve(state))
    await bridge.connect()

    await bridge.emit_execution_started()
    await bridge.emit_execution_completed(_completed())
    await bridge.disconnect()

    assert state.relayed == ["OnExecutionStarted", "OnExecutionCompleted"]


async def test_disconnect_stops_waiting_for_a_hub_that_never_acknowledges(
    serve: Callable[[_RelayHub], Awaitable[str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(_bridge, "SEND_ACKNOWLEDGEMENT_TIMEOUT_SECONDS", 0.5)
    state = _RelayHub(acknowledges=False)
    bridge = SignalRDebugBridge(hub_url=await serve(state))
    await bridge.connect()

    await bridge.emit_execution_completed(_completed())
    _bridge.logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING, logger=_bridge.__name__):
            await bridge.disconnect()
    finally:
        _bridge.logger.removeHandler(caplog.handler)

    assert state.relayed == ["OnExecutionCompleted"]
    assert "before the hub acknowledged 1 command(s)" in caplog.text


@pytest.mark.parametrize("ends_connection", ["abort", "close_with_error"])
async def test_disconnect_does_not_wait_on_a_connection_the_hub_ended(
    serve: Callable[[_RelayHub], Awaitable[str]],
    monkeypatch: pytest.MonkeyPatch,
    ends_connection: Literal["abort", "close_with_error"],
) -> None:
    monkeypatch.setattr(_bridge, "SEND_ACKNOWLEDGEMENT_TIMEOUT_SECONDS", 10.0)
    state = _RelayHub(ends_connection=ends_connection)
    bridge = SignalRDebugBridge(hub_url=await serve(state))
    await bridge.connect()
    loop = asyncio.get_running_loop()
    started = loop.time()

    await bridge.emit_execution_completed(_completed())
    await bridge.disconnect()

    assert loop.time() - started < 5


async def test_a_command_the_hub_rejects_does_not_hold_up_disconnect(
    hub: tuple[_Hub, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_bridge, "SEND_ACKNOWLEDGEMENT_TIMEOUT_SECONDS", 10.0)
    _, url = hub
    bridge = SignalRDebugBridge(hub_url=url)
    await bridge.connect()
    loop = asyncio.get_running_loop()
    started = loop.time()

    await bridge.emit_execution_completed(_completed())
    await bridge.disconnect()

    assert loop.time() - started < 5


class _TokenHub:
    """Records the bearer of each request and command, and drops the open connection on demand."""

    def __init__(self, *, own_token: str | None = None) -> None:
        # With its own token, negotiate redirects the client to connect with that token.
        self.own_token = own_token
        self.negotiate_bearers: list[str | None] = []
        self.upgrade_bearers: list[str | None] = []
        self.command_bearers: list[str | None] = []
        self._sockets: list[web.WebSocketResponse] = []

    async def negotiate(self, request: web.Request) -> web.Response:
        self.negotiate_bearers.append(request.headers.get("Authorization"))
        if self.own_token:
            hub_url = request.url.with_path("/hub").with_query(None)
            return web.json_response(
                {"url": str(hub_url), "accessToken": self.own_token}
            )
        return web.json_response({"connectionId": "conn-1", "negotiateVersion": 0})

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        self.upgrade_bearers.append(request.headers.get("Authorization"))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._sockets.append(ws)
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            for record in filter(None, message.data.split(RECORD_SEPARATOR)):
                frame = json.loads(record)
                if "protocol" in frame:
                    await ws.send_str("{}" + RECORD_SEPARATOR)
                elif frame.get("type") == 1:
                    headers = frame.get("headers") or {}
                    self.command_bearers.append(headers.get("Authorization"))
                    completion = {"type": 3, "invocationId": frame["invocationId"]}
                    await ws.send_str(json.dumps(completion) + RECORD_SEPARATOR)
        return ws

    async def drop_connection(self) -> None:
        await self._sockets[-1].close()


async def _eventually(condition: Callable[[], bool]) -> None:
    for _ in range(250):
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the condition did not hold within 5 seconds")


async def test_a_reconnect_sends_the_jobs_current_token(
    serve: Callable[[_TokenHub], Awaitable[str]],
    job_token_host: FakeJobTokenHost,
) -> None:
    state = _TokenHub()
    bridge = SignalRDebugBridge(hub_url=await serve(state), access_token=START_TOKEN)
    await bridge.connect()
    try:
        await state.drop_connection()
        await _eventually(
            lambda: len(state.upgrade_bearers) == 2 and bridge._connected_event.is_set()
        )
    finally:
        await bridge.disconnect()

    assert state.negotiate_bearers == [f"Bearer {host_token(1)}"]
    assert state.upgrade_bearers == [
        f"Bearer {host_token(1)}",
        f"Bearer {host_token(2)}",
    ]


def _host_fails(scopes: str | None) -> str:
    raise RuntimeError("host gone")


async def test_a_reconnect_while_the_host_fails_keeps_the_last_token(
    serve: Callable[[_TokenHub], Awaitable[str]],
    job_token_host: FakeJobTokenHost,
) -> None:
    state = _TokenHub()
    bridge = SignalRDebugBridge(hub_url=await serve(state), access_token=START_TOKEN)
    await bridge.connect()
    try:
        job_token_host.answer = _host_fails
        await state.drop_connection()
        await _eventually(
            lambda: len(state.upgrade_bearers) == 2 and bridge._connected_event.is_set()
        )
    finally:
        await bridge.disconnect()

    assert state.upgrade_bearers == [f"Bearer {host_token(1)}"] * 2


async def test_a_reconnect_sends_an_answer_equal_to_the_starting_token(
    serve: Callable[[_TokenHub], Awaitable[str]],
    job_token_host: FakeJobTokenHost,
) -> None:
    state = _TokenHub()
    bridge = SignalRDebugBridge(hub_url=await serve(state), access_token=START_TOKEN)
    await bridge.connect()
    try:
        job_token_host.answer = lambda scopes: START_TOKEN
        await state.drop_connection()
        await _eventually(
            lambda: len(state.upgrade_bearers) == 2 and bridge._connected_event.is_set()
        )
    finally:
        await bridge.disconnect()

    assert state.upgrade_bearers == [
        f"Bearer {host_token(1)}",
        f"Bearer {START_TOKEN}",
    ]


async def test_connect_follows_the_access_token_when_the_unattended_one_differs(
    serve: Callable[[_TokenHub], Awaitable[str]],
    split_token_host: FakeJobTokenHost,
) -> None:
    state = _TokenHub()
    bridge = SignalRDebugBridge(hub_url=await serve(state), access_token=START_TOKEN)
    await bridge.connect()
    await bridge.disconnect()

    assert state.negotiate_bearers == [f"Bearer {host_token(1)}"]


async def test_connect_outside_a_job_sends_the_token_given(
    serve: Callable[[_TokenHub], Awaitable[str]],
) -> None:
    state = _TokenHub()
    bridge = SignalRDebugBridge(hub_url=await serve(state), access_token="cli-token")
    await bridge.connect()
    await bridge.disconnect()

    assert state.negotiate_bearers == ["Bearer cli-token"]


async def test_each_command_carries_the_jobs_current_token(
    serve: Callable[[_TokenHub], Awaitable[str]],
    job_token_host: FakeJobTokenHost,
) -> None:
    state = _TokenHub()
    bridge = SignalRDebugBridge(hub_url=await serve(state), access_token=START_TOKEN)
    await bridge.connect()
    try:
        await bridge.emit_execution_started()
        await bridge.emit_execution_completed(_completed())
    finally:
        await bridge.disconnect()

    assert state.command_bearers == [
        f"Bearer {host_token(2)}",
        f"Bearer {host_token(3)}",
    ]


async def test_a_reconnect_keeps_the_token_the_hub_issued(
    serve: Callable[[_TokenHub], Awaitable[str]],
    job_token_host: FakeJobTokenHost,
) -> None:
    state = _TokenHub(own_token="hub-token")
    bridge = SignalRDebugBridge(hub_url=await serve(state), access_token=START_TOKEN)
    await bridge.connect()
    try:
        await state.drop_connection()
        await _eventually(
            lambda: len(state.upgrade_bearers) == 2 and bridge._connected_event.is_set()
        )
        await bridge.emit_execution_started()
    finally:
        await bridge.disconnect()

    assert state.negotiate_bearers == [f"Bearer {host_token(1)}"]
    assert state.upgrade_bearers == ["Bearer hub-token", "Bearer hub-token"]
    assert state.command_bearers == ["Bearer hub-token"]
    assert job_token_host.requests == [None]
