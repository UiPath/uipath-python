import asyncio
import contextlib
import json
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import click
import pytest
from aiohttp import ClientSession, UnixConnector, web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from tests.cli.utils.supervisor import no_default_event_loop  # noqa: F401
from uipath._cli import _server_http, cli_server
from uipath._cli._server_core import _ServerState

WAIT_SECONDS = 10
PROBE_SECONDS = 5
UNIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="unix domain sockets")


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch: pytest.MonkeyPatch) -> _ServerState:
    state = _ServerState()
    monkeypatch.setattr(_server_http, "_state", state)
    return state


@pytest.fixture
def click_context() -> Iterator[None]:
    with click.Context(click.Command("server")):
        yield


@pytest.fixture
def socket_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    if sys.platform == "win32":
        yield tmp_path_factory.mktemp("s")
        return
    directory = Path(tempfile.mkdtemp(prefix="s", dir="/tmp"))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def short_socket(socket_dir: Path, name: str) -> str:
    path = str(socket_dir / name)
    assert len(path) < 90
    return path


@contextlib.asynccontextmanager
async def running(task: "asyncio.Task[None]") -> AsyncIterator[None]:
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, WAIT_SECONDS)


@contextlib.asynccontextmanager
async def ack_server(
    path: str, status: int = 200, probe_health: bool = False
) -> AsyncIterator["asyncio.Future[dict[str, Any]]"]:
    received: asyncio.Future[dict[str, Any]] = (
        asyncio.get_running_loop().create_future()
    )

    async def handle_ack(request: web.Request) -> web.Response:
        body = await request.json()
        message: dict[str, Any] = {"path": request.path, "body": body}
        if probe_health:
            try:
                message["health"], _ = await asyncio.wait_for(
                    unix_get(body["socket"], "/health"), PROBE_SECONDS
                )
            except Exception as error:
                message["health"] = f"{type(error).__name__}: {error}"
        received.set_result(message)
        return web.Response(status=status)

    app = web.Application()
    app.router.add_post("/api/python/ack", handle_ack)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.UnixSite(runner, path).start()
        yield received
    finally:
        await runner.cleanup()


async def unix_get(path: str, url_path: str) -> tuple[int, str]:
    async with ClientSession(connector=UnixConnector(path=path)) as session:
        async with session.get(f"http://localhost{url_path}") as response:
            return response.status, await response.text()


async def wait_for_ack(
    received: "asyncio.Future[dict[str, Any]]", task: "asyncio.Task[None]"
) -> dict[str, Any]:
    pending: set[asyncio.Future[Any]] = {received, task}
    await asyncio.wait(
        pending, timeout=WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED
    )
    if task.done() and not received.done():
        task.result()
    assert received.done()
    return received.result()


def test_generate_socket_path_is_a_sock_file_in_the_temp_directory() -> None:
    path = _server_http.generate_socket_path()

    assert os.path.dirname(path) == tempfile.gettempdir()
    assert str(os.getpid()) in os.path.basename(path)
    assert path.endswith(".sock")


@UNIX_ONLY
async def test_send_ack_posts_the_ready_message_to_the_ack_socket(
    socket_dir: Path,
) -> None:
    ack_path = short_socket(socket_dir, "ack.sock")
    async with ack_server(ack_path) as received:
        await _server_http.send_ack(ack_path, "/run/server.sock")
        message = await asyncio.wait_for(received, WAIT_SECONDS)

    assert message == {
        "path": "/api/python/ack",
        "body": {"status": "ready", "socket": "/run/server.sock"},
    }


@UNIX_ONLY
async def test_send_ack_exits_when_the_peer_answers_another_status(
    socket_dir: Path, click_context: None
) -> None:
    ack_path = short_socket(socket_dir, "ack.sock")
    async with ack_server(ack_path, status=500) as received:
        with pytest.raises(click.exceptions.Exit) as raised:
            await _server_http.send_ack(ack_path, "/run/server.sock")
        message = await asyncio.wait_for(received, WAIT_SECONDS)

    assert raised.value.exit_code == 1
    assert message == {
        "path": "/api/python/ack",
        "body": {"status": "ready", "socket": "/run/server.sock"},
    }


@UNIX_ONLY
async def test_send_ack_exits_when_nothing_listens_on_the_ack_socket(
    socket_dir: Path, click_context: None
) -> None:
    missing = short_socket(socket_dir, "none.sock")

    with pytest.raises(click.exceptions.Exit) as raised:
        await _server_http.send_ack(missing, "/x.sock")

    assert raised.value.exit_code == 1


def request_without_job_key() -> web.Request:
    return make_mocked_request("POST", "/jobs//x", match_info={"job_key": ""})


@pytest.fixture
async def client() -> AsyncIterator[TestClient[web.Request, web.Application]]:
    async with TestClient(TestServer(_server_http.create_app())) as test_client:
        yield test_client


async def test_start_rejects_a_request_without_a_job_key() -> None:
    response = await _server_http.handle_start(request_without_job_key())

    assert response.status == 400
    assert json.loads(response.text or "") == {
        "success": False,
        "error": "Missing job_key",
    }


async def test_start_rejects_environment_variables_that_are_not_an_object(
    client: TestClient[web.Request, web.Application],
) -> None:
    response = await client.post(
        "/jobs/job-1/start",
        json={"command": "run", "environmentVariables": ["A=1"]},
    )

    assert response.status == 400
    assert await response.json() == {
        "success": False,
        "error": "Invalid field: 'environmentVariables' must be a dict",
    }


async def test_start_answers_500_when_the_job_result_is_unexpected(
    client: TestClient[web.Request, web.Application],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run_command(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"ExitCode": 1, "Unexpected": True, "Error": "boom"}

    monkeypatch.setattr(_server_http, "_run_command_isolated", run_command)

    response = await client.post("/jobs/job-1/start", json={"command": "run"})

    assert response.status == 500
    assert await response.json() == {
        "success": False,
        "job_key": "job-1",
        "exitCode": 1,
        "error": "boom",
    }


async def test_stop_rejects_a_request_without_a_job_key() -> None:
    response = await _server_http.handle_stop(request_without_job_key())

    assert response.status == 400
    assert json.loads(response.text or "") == {
        "success": False,
        "error": "Missing job_key",
    }


@pytest.mark.parametrize("action", ["start", "stop"])
@pytest.mark.parametrize(
    "body", ["not json", "[1, 2]", '"text"', "null", "false", "42"]
)
async def test_job_routes_reject_a_body_that_is_not_a_json_object(
    client: TestClient[web.Request, web.Application], action: str, body: str
) -> None:
    response = await client.post(
        f"/jobs/job-1/{action}",
        data=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status == 400
    assert await response.json() == {"success": False, "error": "Invalid JSON"}


@pytest.mark.parametrize("action", ["start", "stop"])
async def test_job_routes_reject_browser_origins_and_non_json_bodies(
    client: TestClient[web.Request, web.Application], action: str
) -> None:
    path = f"/jobs/job-1/{action}"
    response = await client.post(
        path, headers={"Origin": "https://example.test"}, json={}
    )
    assert response.status == 403
    response = await client.post(path, data="{}")
    assert response.status == 415


async def test_stop_rejects_an_origin_even_without_a_body(
    client: TestClient[web.Request, web.Application],
) -> None:
    response = await client.post("/jobs/job-1/stop", headers={"Origin": "null"})
    assert response.status == 403


@UNIX_ONLY
async def test_unix_server_listens_then_sends_the_ack_and_serves_health(
    socket_dir: Path,
) -> None:
    ack_path = short_socket(socket_dir, "ack.sock")
    server_path = short_socket(socket_dir, "srv.sock")
    async with ack_server(ack_path, probe_health=True) as received:
        task = asyncio.create_task(
            _server_http.start_unix_server(ack_path, server_path)
        )
        async with running(task):
            message = await wait_for_ack(received, task)
            assert stat.S_IMODE(os.stat(server_path).st_mode) == 0o600
            status, text = await unix_get(server_path, "/health")

    assert message.pop("health") == 200
    assert message == {
        "path": "/api/python/ack",
        "body": {"status": "ready", "socket": server_path},
    }
    assert (status, text) == (200, "OK")


@UNIX_ONLY
async def test_unix_server_replaces_a_stale_file_at_its_socket_path(
    socket_dir: Path,
) -> None:
    ack_path = short_socket(socket_dir, "ack.sock")
    server_path = short_socket(socket_dir, "srv.sock")
    Path(server_path).write_text("stale")
    async with ack_server(ack_path) as received:
        task = asyncio.create_task(
            _server_http.start_unix_server(ack_path, server_path)
        )
        async with running(task):
            await wait_for_ack(received, task)
            status, _ = await unix_get(server_path, "/health")

    assert status == 200


@UNIX_ONLY
async def test_unix_server_without_a_socket_path_listens_on_a_generated_one(
    socket_dir: Path,
) -> None:
    ack_path = short_socket(socket_dir, "ack.sock")
    async with ack_server(ack_path) as received:
        task = asyncio.create_task(_server_http.start_unix_server(ack_path))
        async with running(task):
            message = await wait_for_ack(received, task)
            generated = Path(message["body"]["socket"])
            assert stat.S_IMODE(generated.parent.stat().st_mode) == 0o700
            assert stat.S_IMODE(generated.stat().st_mode) == 0o600
            status, _ = await unix_get(str(generated), "/health")

    assert not generated.parent.exists()
    assert status == 200


@UNIX_ONLY
def test_private_listener_fits_even_with_a_long_temp_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long_dir = tmp_path / ("t" * 105)
    long_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(long_dir))
    with _server_http._unix_listener(None) as (_, path):
        assert len(os.fsencode(path)) <= 103
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert not Path(path).parent.exists()


@UNIX_ONLY
async def test_unix_server_removes_its_socket_file_when_cancelled(
    socket_dir: Path,
) -> None:
    ack_path = short_socket(socket_dir, "ack.sock")
    server_path = short_socket(socket_dir, "srv.sock")
    async with ack_server(ack_path) as received:
        task = asyncio.create_task(
            _server_http.start_unix_server(ack_path, server_path)
        )
        async with running(task):
            await wait_for_ack(received, task)
            assert os.path.exists(server_path)

    assert not os.path.exists(server_path)


@UNIX_ONLY
async def test_cli_server_wrapper_starts_the_unix_server(socket_dir: Path) -> None:
    ack_path = short_socket(socket_dir, "ack.sock")
    server_path = short_socket(socket_dir, "srv.sock")
    async with ack_server(ack_path) as received:
        task = asyncio.create_task(cli_server.start_unix_server(ack_path, server_path))
        async with running(task):
            message = await wait_for_ack(received, task)
            status, text = await unix_get(server_path, "/health")

    assert message["body"]["socket"] == server_path
    assert (status, text) == (200, "OK")


async def test_tcp_server_serves_health_and_stops_listening_when_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listening: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    class ReportingSite(web.TCPSite):
        async def start(self) -> None:
            await super().start()
            listening.set_result(self._runner.addresses[0][1])

    monkeypatch.setattr(web, "TCPSite", ReportingSite)
    task = asyncio.create_task(_server_http.start_tcp_server("127.0.0.1", 0))
    async with running(task):
        port = await asyncio.wait_for(listening, WAIT_SECONDS)
        async with ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{port}/health") as response:
                assert (response.status, await response.text()) == (200, "OK")

    with pytest.raises(OSError):
        await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), WAIT_SECONDS)
