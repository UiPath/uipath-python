import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.cli.utils.supervisor import unique_pipe, with_proxy
from uipath._cli._supervisor import _worker
from uipath._cli._supervisor._process_tree import remove_stale_pipe, server_command


def _serve_in_background(pipe_name: str, **kwargs: Any) -> threading.Thread:
    def run() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(_worker.serve_worker(pipe_name, **kwargs))
        finally:
            loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _pipe_file(pipe_name: str) -> Path:
    return Path(os.environ.get("TMPDIR") or "/tmp") / f"CoreFxPipe_{pipe_name}"


@pytest.fixture
def pipe() -> Any:
    name = unique_pipe("uipath-worker-test")
    yield name
    remove_stale_pipe(name)


async def test_a_worker_serves_the_runtime_contract(pipe: str) -> None:
    thread = _serve_in_background(pipe)

    async def ask(proxy: Any) -> tuple[bool, str]:
        return await proxy.Register(), (await proxy.GetServerInfo()).workerModel

    registered, worker_model = await with_proxy(pipe, ask)
    await asyncio.to_thread(thread.join, 10)

    assert registered is True
    assert worker_model == "inline"
    assert not thread.is_alive()


async def test_a_worker_returns_when_its_supervisor_disconnects(pipe: str) -> None:
    thread = _serve_in_background(pipe)

    assert await with_proxy(pipe, lambda proxy: proxy.Register()) is True
    await asyncio.to_thread(thread.join, 10)

    assert not thread.is_alive()
    if sys.platform != "win32":
        assert not _pipe_file(pipe).exists()


async def test_a_worker_that_is_never_attached_gives_up(pipe: str) -> None:
    thread = _serve_in_background(pipe, attach_timeout=0.2)

    await asyncio.to_thread(thread.join, 10)

    assert not thread.is_alive()
    if sys.platform != "win32":
        assert not _pipe_file(pipe).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="a job object ends the worker")
async def test_a_worker_that_is_never_attached_returns_when_its_supervisor_is_gone(
    pipe: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = iter([4242])
    monkeypatch.setattr(os, "getppid", lambda: next(calls, 1))
    thread = _serve_in_background(pipe)

    await asyncio.to_thread(thread.join, 10)

    assert not thread.is_alive()
    assert not _pipe_file(pipe).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="a job object ends the worker")
async def test_a_worker_notes_its_parent_before_it_initialises(
    pipe: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uipath._cli._server_core import _state

    order: list[str] = []
    real_getppid = os.getppid
    real_init = _state.init

    def getppid() -> int:
        order.append("getppid")
        return real_getppid()

    def init() -> None:
        order.append("init")
        real_init()

    monkeypatch.setattr(os, "getppid", getppid)
    monkeypatch.setattr(_state, "init", init)
    thread = _serve_in_background(pipe, attach_timeout=0.2)

    await asyncio.to_thread(thread.join, 10)

    assert order[:2] == ["getppid", "init"]


@pytest.mark.skipif(sys.platform == "win32", reason="a job object ends the worker")
async def test_a_worker_told_a_parent_that_is_not_its_parent_returns_at_once(
    pipe: str,
) -> None:
    thread = _serve_in_background(pipe, attach_timeout=30, parent_pid=os.getppid() + 1)

    await asyncio.to_thread(thread.join, 5)

    assert not thread.is_alive()
    assert not _pipe_file(pipe).exists()


async def test_a_worker_told_its_real_parent_waits_to_be_attached(pipe: str) -> None:
    thread = _serve_in_background(pipe, parent_pid=os.getppid())

    await asyncio.to_thread(thread.join, 1.5)
    assert thread.is_alive()

    assert await with_proxy(pipe, lambda proxy: proxy.Register()) is True
    await asyncio.to_thread(thread.join, 10)
    assert not thread.is_alive()


@pytest.mark.timeout(120)
async def test_the_worker_command_exits_cleanly_when_the_supervisor_disconnects(
    pipe: str,
) -> None:
    command, env = server_command("--ipc-pipe", pipe, "--worker")
    process = subprocess.Popen(
        command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        registered = await with_proxy(pipe, lambda proxy: proxy.Register(), 90.0)
        exit_code = await asyncio.to_thread(process.wait, 30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    assert registered is True
    assert exit_code == 0


def test_a_worker_without_a_pipe_is_a_usage_error() -> None:
    from click.testing import CliRunner

    from uipath._cli.cli_server import server

    result = CliRunner().invoke(server, ["--worker"])

    assert result.exit_code == 2
    assert "--worker needs --ipc-pipe" in result.output


def test_a_worker_with_an_http_option_is_a_usage_error() -> None:
    from click.testing import CliRunner

    from uipath._cli.cli_server import server

    result = CliRunner().invoke(server, ["--worker", "--ipc-pipe", "p", "--tcp"])

    assert result.exit_code == 2
    assert "--worker" in result.output


def test_the_worker_option_is_hidden_from_help() -> None:
    from click.testing import CliRunner

    from uipath._cli.cli_server import server

    assert "--worker" not in CliRunner().invoke(server, ["--help"]).output


def test_a_stuck_worker_ends_itself_after_the_grace_period(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended = threading.Event()
    monkeypatch.setattr(_worker, "_EXIT_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(_worker, "_end_own_tree", ended.set)

    _worker._exit_even_if_a_job_is_stuck()

    assert ended.wait(10) is True


async def test_a_worker_reports_the_detach_of_its_supervisor(pipe: str) -> None:
    detached = threading.Event()
    thread = _serve_in_background(pipe, on_detach=detached.set)

    await with_proxy(pipe, lambda proxy: proxy.Register())
    await asyncio.to_thread(thread.join, 10)

    assert detached.is_set() is True


async def test_run_worker_passes_the_parent_pid_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: dict[str, Any] = {}

    async def serve(pipe_name: str, **kwargs: Any) -> None:
        received["pipe_name"] = pipe_name
        received.update(kwargs)

    monkeypatch.setattr(_worker, "serve_worker", serve)

    await asyncio.to_thread(_worker.run_worker, "p", parent_pid=4242)

    assert received["pipe_name"] == "p"
    assert received["parent_pid"] == 4242
    assert received["on_detach"] is _worker._exit_even_if_a_job_is_stuck
