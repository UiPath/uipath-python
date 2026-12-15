import ast
import asyncio
import inspect
import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.cli.utils.supervisor import (  # noqa: F401
    caplog_reaches_pipe_check_loggers,
    fresh_server_state,
    no_default_event_loop,
    unique_pipe,
    with_proxy,
)
from uipath._cli._server_contract import EXIT_CODE_STOPPED
from uipath._cli._supervisor import _process_tree, _template, _worker
from uipath._cli._supervisor._process_tree import remove_stale_pipe, server_command

pytestmark = pytest.mark.usefixtures("fresh_server_state")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux parent death signal")
def test_a_spawned_worker_checks_its_parent_before_preload() -> None:
    with pytest.raises(SystemExit) as stopped:
        with _worker.watch_parent_during_preload(os.getppid() + 1):
            pytest.fail("worker started preload after supervisor exit")
    assert stopped.value.code == EXIT_CODE_STOPPED


def test_parent_death_signal_only_covers_preload() -> None:
    if sys.platform != "linux":
        pytest.skip("Linux parent death signal")
    import ctypes
    import signal

    def death_signal() -> int:
        current = ctypes.c_int()
        if ctypes.CDLL(None).prctl(2, ctypes.byref(current), 0, 0, 0) != 0:
            pytest.skip("parent death signal is unavailable")
        return current.value

    initial = death_signal()
    with _worker.watch_parent_during_preload(os.getppid()):
        assert death_signal() == signal.SIGKILL
    assert death_signal() == initial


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


linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="peers are told apart on Linux"
)


@linux_only
async def test_a_worker_serves_its_supervisor_only(pipe: str) -> None:
    thread = _serve_in_background(pipe, supervisor_pid=os.getpid())

    assert await with_proxy(pipe, lambda proxy: proxy.Register()) is True
    await asyncio.to_thread(thread.join, 10)

    assert not thread.is_alive()


@linux_only
async def test_a_worker_refuses_a_process_that_is_not_its_supervisor(
    pipe: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="uipath._cli._supervisor._peers")
    thread = _serve_in_background(
        pipe, attach_timeout=4, supervisor_pid=os.getpid() + 1
    )

    with pytest.raises((TimeoutError, ConnectionError)):
        await with_proxy(pipe, lambda proxy: proxy.Register(), 2.0)
    await asyncio.to_thread(thread.join, 10)

    assert not thread.is_alive()
    refusals = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("Refused a connection")
    ]
    assert refusals
    assert refusals[0] == (
        f"Refused a connection from process {os.getpid()}: "
        "only the supervisor may use a worker's pipe"
    )


@pytest.mark.skipif(sys.platform == "linux", reason="peers are not checked here")
async def test_a_worker_serves_any_process_where_peers_are_not_checked(
    pipe: str,
) -> None:
    thread = _serve_in_background(pipe, supervisor_pid=os.getpid() + 1)

    assert await with_proxy(pipe, lambda proxy: proxy.Register()) is True
    await asyncio.to_thread(thread.join, 10)

    assert not thread.is_alive()


def test_only_the_supervisor_is_let_into_a_workers_pipe() -> None:
    refusal = _worker._worker_pipe_rule(4242)

    assert refusal(4242) is None
    assert refusal(4243) is not None
    assert refusal(None) is not None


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


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX socket files")
def test_a_pipes_socket_path_is_the_file_its_listener_binds(pipe: str) -> None:
    assert _process_tree.pipe_socket_path(pipe) == str(_pipe_file(pipe))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX socket files")
def test_a_worker_removes_its_socket_file_once_and_ignores_a_missing_one(
    tmp_path: Path,
) -> None:
    socket_file = tmp_path / "socket"
    socket_file.write_text("")

    _worker._unlink(str(socket_file))
    _worker._unlink(str(socket_file))

    assert socket_file.exists() is False


async def _detach_while_the_parent_is(
    monkeypatch: pytest.MonkeyPatch, pipe: str, gone: bool, single_use: bool
) -> list[str]:
    parent = os.getppid()
    ended: list[str] = []
    parent_gone = threading.Event()
    monkeypatch.setattr(_worker, "_end_own_tree", lambda: ended.append("ended"))
    monkeypatch.setattr(
        os, "getppid", lambda: parent + 1 if parent_gone.is_set() else parent
    )

    def on_detach() -> None:
        if gone:
            parent_gone.set()

    thread = _serve_in_background(
        pipe, on_detach=on_detach, parent_pid=parent, single_use=single_use
    )
    await with_proxy(pipe, lambda proxy: proxy.Register())
    await asyncio.to_thread(thread.join, 10)
    assert thread.is_alive() is False
    return ended


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
async def test_a_spawned_worker_ends_its_tree_at_detach_when_its_supervisor_is_gone(
    monkeypatch: pytest.MonkeyPatch, pipe: str
) -> None:
    ended = await _detach_while_the_parent_is(monkeypatch, pipe, True, False)

    assert ended == ["ended"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
async def test_a_forked_worker_returns_at_detach_when_its_template_is_gone(
    monkeypatch: pytest.MonkeyPatch, pipe: str
) -> None:
    ended = await _detach_while_the_parent_is(monkeypatch, pipe, True, True)

    assert ended == []


@pytest.mark.parametrize("single_use", [False, True])
async def test_a_worker_returns_normally_at_detach_while_its_parent_exists(
    monkeypatch: pytest.MonkeyPatch, pipe: str, single_use: bool
) -> None:
    ended = await _detach_while_the_parent_is(monkeypatch, pipe, False, single_use)

    assert ended == []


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


@pytest.mark.parametrize("supervisor_pid", [4242, None])
async def test_run_worker_passes_the_supervisor_pid_on(
    monkeypatch: pytest.MonkeyPatch, supervisor_pid: int | None
) -> None:
    received: dict[str, Any] = {}

    async def serve(pipe_name: str, **kwargs: Any) -> None:
        received.update(kwargs)

    monkeypatch.setattr(_worker, "serve_worker", serve)

    await asyncio.to_thread(_worker.run_worker, "p", supervisor_pid=supervisor_pid)

    assert received["supervisor_pid"] == supervisor_pid


SERVING_SCRIPT = """
import asyncio
import json
import os
import sys
import time

from uipath._cli._supervisor._process_tree import remove_stale_pipe
from uipath._cli._supervisor._worker import import_worker_modules, serve_worker

pipe = sys.argv[1]
PIPE_ROOT = chr(92) * 2 + "." + chr(92) + "pipe" + chr(92)
path = (
    PIPE_ROOT + pipe
    if sys.platform == "win32"
    else os.path.join(os.environ.get("TMPDIR") or "/tmp", "CoreFxPipe_" + pipe)
)
import_worker_modules()
before = set(sys.modules)


async def main() -> None:
    task = asyncio.ensure_future(serve_worker(pipe, attach_timeout=60))
    deadline = time.monotonic() + 60
    while not os.path.exists(path):
        assert time.monotonic() < deadline, "the worker never served"
        assert not task.done(), "the worker stopped"
        await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


asyncio.run(main())
added = sorted(
    name
    for name in set(sys.modules) - before
    if name.split(".")[0] in ("uipath", "uipath_ipc")
)
remove_stale_pipe(pipe)
print(json.dumps(added))
"""


@pytest.mark.timeout(120)
def test_a_worker_imports_nothing_of_its_own_once_the_preload_function_ran(
    pipe: str,
) -> None:
    command, env = server_command()
    interpreter = command[0]
    result = subprocess.run(
        [interpreter, "-c", SERVING_SCRIPT, pipe],
        env=env,
        capture_output=True,
        text=True,
        timeout=100,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


def _imported_modules(function: Any) -> set[str]:
    package = function.__module__.rsplit(".", 1)[0]
    names: set[str] = set()
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(function)))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                names.add(f"{package}.{node.module}")
            elif node.module is not None:
                names.add(node.module)
    return names


@pytest.mark.parametrize("function", [_worker.serve_worker, _template._fork_worker])
def test_every_module_a_worker_imports_when_it_starts_is_named_by_the_preload(
    function: Any,
) -> None:
    imported = _imported_modules(function)

    assert imported
    assert imported <= set(_worker.WORKER_MODULES)


async def test_a_worker_serves_a_service_that_confines_only_when_it_is_single_use(
    pipe: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uipath._cli import cli_server_ipc

    monkeypatch.setattr(cli_server_ipc, "landlock_abi", lambda: 7)
    monkeypatch.setattr(cli_server_ipc, "thread_count", lambda: 1)
    thread = _serve_in_background(pipe, single_use=True)

    info = await with_proxy(pipe, lambda proxy: proxy.GetServerInfo())
    await asyncio.to_thread(thread.join, 10)

    assert "file-confinement" in info.capabilities


async def test_a_worker_is_not_single_use_by_default(
    pipe: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uipath._cli import cli_server_ipc

    monkeypatch.setattr(cli_server_ipc, "landlock_abi", lambda: 7)
    monkeypatch.setattr(cli_server_ipc, "thread_count", lambda: 1)
    thread = _serve_in_background(pipe)

    info = await with_proxy(pipe, lambda proxy: proxy.GetServerInfo())
    await asyncio.to_thread(thread.join, 10)

    assert "file-confinement" not in info.capabilities


@pytest.mark.parametrize("single_use", [True, False])
async def test_run_worker_passes_single_use_on(
    monkeypatch: pytest.MonkeyPatch, single_use: bool
) -> None:
    received: dict[str, Any] = {}

    async def serve(pipe_name: str, **kwargs: Any) -> None:
        received.update(kwargs)

    monkeypatch.setattr(_worker, "serve_worker", serve)

    await asyncio.to_thread(_worker.run_worker, "p", single_use=single_use)

    assert received["single_use"] is single_use


async def test_run_worker_is_not_single_use_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: dict[str, Any] = {}

    async def serve(pipe_name: str, **kwargs: Any) -> None:
        received.update(kwargs)

    monkeypatch.setattr(_worker, "serve_worker", serve)

    await asyncio.to_thread(_worker.run_worker, "p")

    assert received["single_use"] is False
