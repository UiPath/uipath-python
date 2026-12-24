import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer
from multidict import CIMultiDict

_OPEN = {
    "upgrades": [],
    "pingInterval": 25000,
    "pingTimeout": 20000,
    "maxPayload": 1000000,
}


class SocketIOEndpoint:
    """A socket.io endpoint at ``host`` that records each connect's headers and can drop the connection."""

    def __init__(self) -> None:
        self.host = ""
        self.handshakes: list[CIMultiDict[str]] = []
        self._connected = asyncio.Condition()
        self._sockets: list[web.WebSocketResponse] = []

    async def wait_for_connects(self, count: int) -> None:
        async with self._connected:
            await asyncio.wait_for(
                self._connected.wait_for(lambda: len(self.handshakes) >= count), 5
            )

    async def drop(self) -> None:
        """Close the transport with no socket.io disconnect, as a network failure does."""
        for ws in self._sockets:
            await ws.close()

    async def emit(self, event: str, data: object) -> None:
        await self._sockets[-1].send_str("42" + json.dumps([event, data]))

    async def _handle(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._sockets.append(ws)
        sid = f"eio-{len(self._sockets)}"
        await ws.send_str("0" + json.dumps({"sid": sid, **_OPEN}))
        async for message in ws:
            if message.type == WSMsgType.TEXT and message.data.startswith("40"):
                await ws.send_str("40" + json.dumps({"sid": f"sio-{sid}"}))
                async with self._connected:
                    self.handshakes.append(request.headers.copy())
                    self._connected.notify_all()
        return ws


@pytest.fixture
async def socketio_endpoint() -> AsyncIterator[SocketIOEndpoint]:
    endpoint = SocketIOEndpoint()
    app = web.Application()
    app.router.add_get("/socket.io/", endpoint._handle)
    server = TestServer(app)
    await server.start_server()
    endpoint.host = f"{server.host}:{server.port}"
    yield endpoint
    await server.close()
