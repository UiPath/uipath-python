import asyncio
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from uipath_ipc import NamedPipeServerTransport

from tests.cli.utils.supervisor import connect, serve_unix, until
from uipath._cli._supervisor import _app, _peers, _process_tree
from uipath._cli._supervisor._linux_proc import read_state_and_start
from uipath._cli._supervisor._peers import PeerCheckedTransport, peer_pid

on_linux = sys.platform == "linux"
linux_only = pytest.mark.skipif(not on_linux, reason="peer processes are read on Linux")


class _FakeWriter:
    def __init__(self) -> None:
        self.closed = False

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return default

    def close(self) -> None:
        self.closed = True


class _FakeInner:
    def __init__(self) -> None:
        self.handler: Any = None
        self.handle = object()

    async def serve(self, on_connection: Any) -> Any:
        self.handler = on_connection
        return self.handle


@pytest.fixture
def children() -> Iterator[list[subprocess.Popen[bytes]]]:
    started: list[subprocess.Popen[bytes]] = []
    yield started
    for child in started:
        child.kill()
        child.wait()
        for pipe in (child.stdin, child.stdout):
            if pipe is not None:
                pipe.close()


def _start(
    children: list[subprocess.Popen[bytes]], code: str, *args: str
) -> subprocess.Popen[bytes]:
    child = subprocess.Popen(
        [sys.executable, "-c", code, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    children.append(child)
    return child


def test_peer_pid_is_none_for_a_writer_without_a_socket() -> None:
    assert peer_pid(_FakeWriter()) is None  # type: ignore[arg-type]


@linux_only
async def test_peer_pid_is_the_connecting_process(
    tmp_path: Path, children: list[subprocess.Popen[bytes]]
) -> None:
    seen: list[int | None] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        seen.append(peer_pid(writer))
        writer.close()

    path = str(tmp_path / "peer.sock")
    server = await serve_unix(handle, path)
    try:
        _, own_writer = await connect(path)
        own_writer.close()
        await until(lambda: len(seen) == 1)
        code = (
            "import socket, sys; s = socket.socket(socket.AF_UNIX); "
            "s.connect(sys.argv[1]); sys.stdin.read()"
        )
        child = _start(children, code, path)
        await until(lambda: len(seen) == 2)
    finally:
        server.close()
        await server.wait_closed()

    assert seen == [os.getpid(), child.pid]


_GRANDCHILD_CODE = (
    "import subprocess, sys; "
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
    "print(g.pid, flush=True); sys.stdin.read(); g.kill(); g.wait()"
)


@linux_only
def test_a_child_and_a_grandchild_descend_from_the_process(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, _GRANDCHILD_CODE)
    assert child.stdout is not None
    grandchild = int(child.stdout.readline())

    assert _peers.is_descendant(child.pid, os.getpid()) is True
    assert _peers.is_descendant(grandchild, os.getpid()) is True


@linux_only
def test_the_process_and_its_parent_do_not_descend_from_a_child(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, "import sys; sys.stdin.read()")

    assert _peers.is_descendant(os.getpid(), os.getpid()) is True
    assert _peers.is_descendant(os.getppid(), os.getpid()) is False
    assert _peers.is_descendant(os.getpid(), child.pid) is False


@linux_only
def test_a_pid_that_does_not_exist_is_not_a_descendant() -> None:
    assert _peers.is_descendant(2**31 - 1, os.getpid()) is False


async def test_an_allowed_peer_reaches_the_connection_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_peers, "peer_pid", lambda writer: 41)
    inner = _FakeInner()
    asked: list[int | None] = []
    reached: list[tuple[Any, Any]] = []

    async def on_connection(reader: Any, writer: Any) -> str:
        reached.append((reader, writer))
        return "served"

    def allowed(pid: int | None) -> bool:
        asked.append(pid)
        return True

    transport = PeerCheckedTransport(
        inner,  # type: ignore[arg-type]
        allowed,
        "not for you",
    )
    handle = await transport.serve(on_connection)
    writer = _FakeWriter()
    result = await inner.handler("reader", writer)

    assert handle is inner.handle
    assert result == "served"
    assert reached == [("reader", writer)]
    assert asked == [41]
    assert writer.closed is False


@pytest.mark.parametrize("pid", [41, None])
async def test_a_refused_peer_is_closed_and_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pid: int | None
) -> None:
    monkeypatch.setattr(_peers, "peer_pid", lambda writer: pid)
    inner = _FakeInner()
    reached: list[Any] = []

    async def on_connection(reader: Any, writer: Any) -> None:
        reached.append(writer)

    transport = PeerCheckedTransport(
        inner,  # type: ignore[arg-type]
        lambda peer: False,
        "it runs inside this server",
    )
    await transport.serve(on_connection)
    writer = _FakeWriter()
    with caplog.at_level(logging.WARNING, logger=_peers.__name__):
        outcome = inner.handler("reader", writer)

    assert outcome is None
    assert reached == []
    assert writer.closed is True
    assert [record.getMessage() for record in caplog.records] == [
        f"Refused a connection from process {pid}: it runs inside this server"
    ]


@linux_only
async def test_an_ended_child_the_process_did_not_register_is_reaped(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, "pass")

    def ended() -> bool:
        seen = read_state_and_start(child.pid)
        return seen is not None and seen[0] == "Z"

    await until(ended)
    reaped = _peers.reap_adopted(lambda pid: pid != child.pid)

    assert reaped == 1
    assert read_state_and_start(child.pid) is None


@linux_only
async def test_an_ended_child_registered_as_own_is_left_to_its_owner(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, "pass")

    def ended() -> bool:
        seen = read_state_and_start(child.pid)
        return seen is not None and seen[0] == "Z"

    await until(ended)
    reaped = _peers.reap_adopted(lambda pid: True)

    assert reaped == 0
    state = read_state_and_start(child.pid)
    assert state is not None and state[0] == "Z"
    assert child.wait(10) == 0


@linux_only
def test_a_process_can_become_a_subreaper() -> None:
    code = (
        "from uipath._cli._supervisor._peers import become_subreaper; "
        "print(become_subreaper())"
    )
    shown = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout

    assert shown.strip() == "True"


@pytest.mark.skipif(on_linux, reason="a subreaper is a Linux matter")
def test_a_process_outside_linux_cannot_become_a_subreaper() -> None:
    assert _peers.become_subreaper() is False
    assert _peers.reap_adopted(lambda pid: False) == 0


_SERVICE: Any = object()


class _RecordingIpcServer:
    created: list[dict[str, Any]] = []

    def __init__(self, **options: Any) -> None:
        self.created.append(options)


@pytest.fixture
def ipc_servers(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    created: list[dict[str, Any]] = []
    monkeypatch.setattr(_RecordingIpcServer, "created", created)
    monkeypatch.setattr("uipath_ipc.IpcServer", _RecordingIpcServer)
    return created


def test_the_supervisors_pipe_is_not_wrapped_outside_linux(
    monkeypatch: pytest.MonkeyPatch, ipc_servers: list[dict[str, Any]]
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    _app._new_pipe_server("pipe-name", _SERVICE)

    assert type(ipc_servers[0]["transport"]) is NamedPipeServerTransport


@linux_only
def test_the_supervisors_pipe_is_wrapped_once_the_supervisor_adopts_orphans(
    monkeypatch: pytest.MonkeyPatch, ipc_servers: list[dict[str, Any]]
) -> None:
    monkeypatch.setattr(_app, "become_subreaper", lambda: True)

    _app._new_pipe_server("pipe-name", _SERVICE)

    assert type(ipc_servers[0]["transport"]) is PeerCheckedTransport


@linux_only
def test_the_supervisors_pipe_stays_open_with_a_warning_when_orphans_are_not_adopted(
    monkeypatch: pytest.MonkeyPatch,
    ipc_servers: list[dict[str, Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(_app, "become_subreaper", lambda: False)

    with caplog.at_level(logging.WARNING, logger=_app.__name__):
        _app._new_pipe_server("pipe-name", _SERVICE)

    assert type(ipc_servers[0]["transport"]) is NamedPipeServerTransport
    assert [record.getMessage() for record in caplog.records] == [
        "The server cannot adopt orphaned processes, so jobs can reach its pipe"
    ]


@linux_only
def test_the_supervisors_pipe_serves_its_own_process_and_processes_outside_the_server(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, "import sys; sys.stdin.read()")

    assert _app._may_use_supervisors_pipe(os.getpid()) is True
    assert _app._may_use_supervisors_pipe(os.getppid()) is True
    assert _app._may_use_supervisors_pipe(1) is True
    assert _app._may_use_supervisors_pipe(child.pid) is False
    assert _app._may_use_supervisors_pipe(None) is False


async def test_orphans_are_reaped_every_interval_but_never_the_supervisors_own_processes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(_app, "_REAP_INTERVAL_SECONDS", 0.01)

    def reap(own: Any) -> int:
        calls.append(own)
        return 0

    monkeypatch.setattr(_app, "reap_adopted", reap)

    task = asyncio.ensure_future(_app._reap_orphans())
    await until(lambda: len(calls) >= 2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert calls[0] is _process_tree.is_own_process
    assert task.cancelled()
