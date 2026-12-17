import asyncio
import errno
import logging
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from uipath_ipc import NamedPipeServerTransport

from tests.cli.utils.supervisor import (  # noqa: F401
    caplog_reaches_pipe_check_loggers,
    connect,
    no_default_event_loop,
    serve_unix,
    until,
    zombie_children_of,
)
from uipath._cli._supervisor import _app, _peers, _process_tree, _worker
from uipath._cli._supervisor._linux_proc import read_state_and_start
from uipath._cli._supervisor._peer_credentials import (
    peer_is_live_if_supported,
    peer_pid,
)
from uipath._cli._supervisor._peers import PeerCheckedTransport

on_linux = sys.platform == "linux"
linux_only = pytest.mark.skipif(not on_linux, reason="peer processes are read on Linux")


class _FakeWriter:
    def __init__(self, sock: socket.socket | None = None) -> None:
        self.closed = False
        self._socket = sock

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return self._socket if name == "socket" else default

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
        # EOF lets the ancestry helper kill and wait for its own child.
        if child.stdin is not None:
            child.stdin.close()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        finally:
            if child.stdout is not None:
                child.stdout.close()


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
    seen: list[tuple[int | None, bool]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        seen.append((peer_pid(writer), peer_is_live_if_supported(writer)))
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

    assert seen == [(os.getpid(), True), (child.pid, True)]


_GRANDCHILD_CODE = (
    "import subprocess, sys; "
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
    "print(g.pid, flush=True); sys.stdin.read(); g.kill(); g.wait()"
)


@linux_only
def test_a_child_and_a_grandchild_are_traced_to_the_process(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, _GRANDCHILD_CODE)
    assert child.stdout is not None
    grandchild = int(child.stdout.readline())

    assert _peers.trace_ancestry(child.pid, os.getpid()) == "inside"
    assert _peers.trace_ancestry(grandchild, os.getpid()) == "inside"


@linux_only
def test_the_parent_of_the_process_is_traced_to_outside_the_process(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, "import sys; sys.stdin.read()")

    assert _peers.trace_ancestry(os.getpid(), os.getpid()) == "inside"
    assert _peers.trace_ancestry(os.getppid(), os.getpid()) == "outside"
    assert _peers.trace_ancestry(os.getpid(), child.pid) == "outside"


@linux_only
def test_a_pid_that_does_not_exist_cannot_be_traced() -> None:
    assert _peers.trace_ancestry(2**31 - 1, os.getpid()) == "unknown"


def _parents(table: dict[int, int], failures: dict[int, int] | None = None) -> Any:
    remaining = dict(failures or {})
    reads: list[int] = []

    def read_parent(pid: int) -> int:
        reads.append(pid)
        if remaining.get(pid, 0) > 0:
            remaining[pid] -= 1
            raise FileNotFoundError(pid)
        return table[pid]

    read_parent.reads = reads  # type: ignore[attr-defined]
    return read_parent


def test_a_complete_chain_that_does_not_hold_the_server_is_outside() -> None:
    read = _parents({50: 40, 40: 30, 30: 1})

    assert _peers.trace_ancestry(50, 99, read) == "outside"


def test_a_chain_that_holds_the_server_is_inside() -> None:
    read = _parents({50: 40, 40: 99, 99: 1})

    assert _peers.trace_ancestry(50, 99, read) == "inside"


def test_a_chain_ending_at_pid_zero_is_outside() -> None:
    assert _peers.trace_ancestry(50, 99, _parents({50: 0})) == "outside"


def test_a_read_that_fails_once_in_the_middle_is_walked_again() -> None:
    read = _parents({50: 40, 40: 30, 30: 1}, failures={40: 1})

    assert _peers.trace_ancestry(50, 99, read) == "outside"
    assert read.reads == [50, 40, 50, 40, 30]


def test_a_read_that_fails_once_in_the_middle_still_finds_the_server() -> None:
    read = _parents({50: 40, 40: 99, 99: 1}, failures={40: 1})

    assert _peers.trace_ancestry(50, 99, read) == "inside"


def test_three_failing_walks_leave_the_peer_unknown() -> None:
    read = _parents({50: 40, 40: 1}, failures={40: 3})

    assert _peers.trace_ancestry(50, 99, read) == "unknown"
    assert read.reads == [50, 40, 50, 40, 50, 40]


def test_a_peer_without_a_process_entry_is_unknown() -> None:
    read = _parents({}, failures={50: 3})

    assert _peers.trace_ancestry(50, 99, read) == "unknown"


def test_a_chain_longer_than_the_limit_is_unknown() -> None:
    table = {pid: pid - 1 for pid in range(2, 301)}
    table[1] = 0

    assert _peers.trace_ancestry(200, 99999, _parents(table)) == "unknown"


async def test_an_allowed_peer_reaches_the_connection_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_peers, "peer_pid", lambda writer: 41)
    monkeypatch.setattr(_peers, "peer_is_live_if_supported", lambda writer: True)
    inner = _FakeInner()
    asked: list[int | None] = []
    reached: list[tuple[Any, Any]] = []

    async def on_connection(reader: Any, writer: Any) -> str:
        reached.append((reader, writer))
        return "served"

    def refusal(pid: int | None) -> str | None:
        asked.append(pid)
        return None

    transport = PeerCheckedTransport(
        inner,  # type: ignore[arg-type]
        refusal,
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
        lambda peer: "it runs inside this server",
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


async def test_an_unexpected_peer_check_error_closes_the_connection() -> None:
    def broken_check(pid: int | None) -> str | None:
        raise RuntimeError("cannot decide")

    inner = _FakeInner()
    transport = PeerCheckedTransport(inner, broken_check)  # type: ignore[arg-type]
    await transport.serve(lambda reader, writer: pytest.fail("unexpected dispatch"))
    writer = _FakeWriter()
    with pytest.raises(RuntimeError, match="cannot decide"):
        inner.handler("reader", writer)
    assert writer.closed


@linux_only
async def test_an_outside_verdict_requires_a_live_connecting_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Model the kernel's exit notification with a pipe. The numeric PID still
    # has a valid (outside) ancestry, but the original connector has exited.
    sock = Mock(spec=socket.socket)
    reader, end = os.pipe()
    writer = _FakeWriter(sock)
    verdicts: list[int] = []
    pid = os.getpid() + 1

    def outside(pid: int, server: int) -> str:
        verdicts.append(pid)
        os.close(end)
        return "outside"

    monkeypatch.setattr(_peers, "peer_pid", lambda writer: pid)
    monkeypatch.setattr(_app, "trace_ancestry", outside)
    sock.getsockopt.return_value = reader
    inner = _FakeInner()
    transport = PeerCheckedTransport(inner, _app._supervisor_pipe_refusal)  # type: ignore[arg-type]
    dispatch = Mock()
    await transport.serve(dispatch)
    try:
        inner.handler("reader", writer)
        assert verdicts == [pid]
        assert writer.closed
        dispatch.assert_not_called()
        with pytest.raises(OSError) as exc:
            os.fstat(reader)
        assert exc.value.errno == errno.EBADF
    finally:
        if not verdicts:
            os.close(end)
        if not sock.getsockopt.called:
            os.close(reader)


@linux_only
@pytest.mark.parametrize(
    ("error", "accepted"),
    [(errno.ENOPROTOOPT, True), (errno.ESRCH, False), (errno.EPERM, False)],
)
async def test_only_unsupported_peer_pidfds_keep_the_pid_only_verdict(
    monkeypatch: pytest.MonkeyPatch, error: int, accepted: bool
) -> None:
    sock = Mock(spec=socket.socket)
    sock.getsockopt.side_effect = OSError(error, "peer pidfd")
    monkeypatch.setattr(_peers, "peer_pid", lambda writer: 41)
    inner = _FakeInner()
    transport = PeerCheckedTransport(inner, lambda pid: None)  # type: ignore[arg-type]
    dispatch = Mock()
    await transport.serve(dispatch)
    writer = _FakeWriter(sock)
    inner.handler("reader", writer)
    assert dispatch.called is accepted
    assert writer.closed is not accepted


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


async def _refusing_transport(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, describe: Any
) -> Any:
    monkeypatch.setattr(_peers, "peer_pid", lambda writer: 41)
    inner = _FakeInner()
    transport = PeerCheckedTransport(
        inner,  # type: ignore[arg-type]
        describe,
        clock=clock,
    )
    await transport.serve(lambda reader, writer: None)
    return inner.handler


async def test_refusals_are_logged_at_most_once_a_second_and_the_next_line_counts_the_rest(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    handler = await _refusing_transport(
        monkeypatch, clock, lambda peer: "it runs inside"
    )
    writers = [_FakeWriter() for _ in range(5)]

    with caplog.at_level(logging.WARNING, logger=_peers.__name__):
        handler("reader", writers[0])
        clock.now += 0.3
        handler("reader", writers[1])
        clock.now += 0.3
        handler("reader", writers[2])
        clock.now += 0.3
        handler("reader", writers[3])
        clock.now += 0.2
        handler("reader", writers[4])

    assert all(writer.closed for writer in writers)
    assert [record.getMessage() for record in caplog.records] == [
        "Refused a connection from process 41: it runs inside",
        "Refused a connection from process 41 (3 refusals since the last line were "
        "not logged): it runs inside",
    ]


async def test_each_reason_has_its_own_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    reasons = iter(["first reason", "second reason", "first reason"])
    handler = await _refusing_transport(monkeypatch, clock, lambda peer: next(reasons))

    with caplog.at_level(logging.WARNING, logger=_peers.__name__):
        handler("reader", _FakeWriter())
        handler("reader", _FakeWriter())
        handler("reader", _FakeWriter())

    assert [record.getMessage() for record in caplog.records] == [
        "Refused a connection from process 41: first reason",
        "Refused a connection from process 41: second reason",
    ]


async def test_a_refusal_is_logged_with_the_reason_the_function_gives(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(_peers, "peer_pid", lambda writer: 41)
    inner = _FakeInner()
    transport = PeerCheckedTransport(
        inner,  # type: ignore[arg-type]
        lambda peer: f"nobody like {peer}",
    )
    await transport.serve(lambda reader, writer: None)
    with caplog.at_level(logging.WARNING, logger=_peers.__name__):
        inner.handler("reader", _FakeWriter())

    assert [record.getMessage() for record in caplog.records] == [
        "Refused a connection from process 41: nobody like 41"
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
    reaped = await _peers.reap_adopted(lambda pid: pid != child.pid)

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
    reaped = await _peers.reap_adopted(lambda pid: True)

    assert reaped == 0
    state = read_state_and_start(child.pid)
    assert state is not None
    assert state[0] == "Z"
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
async def test_a_process_outside_linux_cannot_become_a_subreaper() -> None:
    assert _peers.become_subreaper() is False
    assert await _peers.reap_adopted(lambda pid: False) == 0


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
def test_the_supervisors_pipe_checks_every_connection(
    ipc_servers: list[dict[str, Any]],
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, "import sys; sys.stdin.read()")
    _app._new_pipe_server("pipe-name", _SERVICE)

    transport = ipc_servers[0]["transport"]
    assert type(transport) is PeerCheckedTransport
    assert transport._refusal(child.pid) is not None
    assert transport._refusal(os.getpid()) is None


@linux_only
@pytest.mark.parametrize("ids", ["{me} {me}", "0", "", None])
async def test_supervisor_requires_procfs_in_its_pid_namespace_before_startup(
    monkeypatch: pytest.MonkeyPatch,
    ipc_servers: list[dict[str, Any]],
    tmp_path: Path,
    ids: str | None,
) -> None:
    from uipath._cli._supervisor._config import SupervisorConfig

    status = tmp_path / "status"
    if ids is not None:
        # A parent namespace can even have assigned the same number.
        status.write_text(f"NStgid:\t{ids.format(me=os.getpid())}\n")
    monkeypatch.setattr(_peers, "_SELF_STATUS", status)
    monkeypatch.setattr(
        _app, "become_subreaper", lambda: pytest.fail("namespace was not checked")
    )
    with pytest.raises(_app.PipeUnavailable, match="PID namespace"):
        await _app.start_supervisor(SupervisorConfig("other-namespace"))
    assert ipc_servers == []


@linux_only
async def test_subreaper_failure_prevents_worker_and_pipe_startup(
    monkeypatch: pytest.MonkeyPatch, ipc_servers: list[dict[str, Any]]
) -> None:
    from uipath._cli._supervisor._config import SupervisorConfig

    async def unexpected_pool(*args: Any) -> None:
        pytest.fail("worker pool started without child subreaper mode")

    monkeypatch.setattr(_app, "become_subreaper", lambda: False)
    monkeypatch.setattr(_app, "create_source", unexpected_pool)
    with pytest.raises(_app.PipeUnavailable, match="child subreaper mode is required"):
        await _app.start_supervisor(SupervisorConfig("no-subreaper"))

    assert ipc_servers == []


@linux_only
async def test_process_scan_runs_off_loop_and_ownership_is_checked_on_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread = threading.get_ident()
    calls: list[int] = []

    def scan() -> list[int]:
        assert threading.get_ident() != loop_thread
        return [123]

    def owned(pid: int) -> bool:
        assert threading.get_ident() == loop_thread
        calls.append(pid)
        return True

    monkeypatch.setattr(_peers, "_ended_children", scan)

    assert await _peers.reap_adopted(owned) == 0
    assert calls == [123]


async def test_a_child_reaped_during_the_scan_does_not_interrupt_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sys.platform != "linux":
        pytest.skip("nonblocking waitpid is used only on Linux")
    loop_thread = threading.get_ident()

    def wait(pid: int, flags: int) -> tuple[int, int]:
        assert threading.get_ident() == loop_thread
        assert flags == os.WNOHANG
        if pid == 101:
            raise ChildProcessError
        if pid == 102:
            return 0, 0
        return pid, 0

    monkeypatch.setattr(_peers, "_ended_children", lambda: [101, 102, 103])
    monkeypatch.setattr(os, "waitpid", wait)
    assert await _peers.reap_adopted(lambda pid: False) == 1


@linux_only
async def test_the_reaper_is_started_when_orphans_can_be_adopted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[str] = []

    async def reap() -> None:
        started.append("reaper")

    monkeypatch.setattr(_app, "become_subreaper", lambda: True)
    monkeypatch.setattr(_app, "_reap_orphans", reap)

    reaper = _app._adopt_orphans()
    assert reaper is not None
    await reaper

    assert started == ["reaper"]


@linux_only
def test_the_supervisors_pipe_serves_its_own_process_and_processes_outside_the_server(
    children: list[subprocess.Popen[bytes]],
) -> None:
    child = _start(children, "import sys; sys.stdin.read()")
    rule = _app._supervisor_pipe_refusal

    assert rule(os.getpid()) is None
    assert rule(os.getppid()) is None
    assert rule(1) is None
    assert rule(child.pid) == "it runs inside this server"


@linux_only
def test_the_supervisors_pipe_refuses_a_peer_that_cannot_be_traced(
    children: list[subprocess.Popen[bytes]],
) -> None:
    ended = _start(children, "pass")
    ended.wait(30)
    rule = _app._supervisor_pipe_refusal

    assert rule(ended.pid) == "its process could not be traced"


def _recording_trace(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    traced: list[int] = []

    def trace(pid: int, server: int) -> str:
        traced.append(pid)
        return "outside"

    monkeypatch.setattr(_app, "trace_ancestry", trace)
    return traced


@pytest.mark.parametrize("pid", [None, 0, -1])
def test_the_supervisors_pipe_refuses_a_peer_the_kernel_cannot_name(
    monkeypatch: pytest.MonkeyPatch, pid: int | None
) -> None:
    traced = _recording_trace(monkeypatch)
    rule = _app._supervisor_pipe_refusal

    assert rule(pid) == "its process could not be identified"
    assert traced == []


def test_the_supervisors_pipe_serves_pid_one_without_reading_a_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    traced = _recording_trace(monkeypatch)

    assert _app._supervisor_pipe_refusal(1) is None
    assert traced == []


@pytest.mark.parametrize("supervisor_pid", [0, -1])
def test_a_worker_without_a_usable_supervisor_pid_serves_no_peer(
    supervisor_pid: int,
) -> None:
    refusal = _worker._worker_pipe_rule(supervisor_pid)

    assert refusal(0) is not None
    assert refusal(supervisor_pid) is not None
    assert refusal(None) is not None


async def test_a_pass_of_the_reaper_that_fails_is_logged_and_the_next_one_runs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(_app, "_REAP_INTERVAL_SECONDS", 0.01)

    async def reap(own: Any) -> int:
        calls.append(len(calls))
        if len(calls) == 1:
            raise OSError("no /proc")
        return 0

    monkeypatch.setattr(_app, "reap_adopted", reap)

    with caplog.at_level(logging.WARNING, logger=_app.__name__):
        task = asyncio.ensure_future(_app._reap_orphans())
        await until(lambda: len(calls) >= 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()
    assert [record.getMessage() for record in caplog.records] == [
        "Reaping adopted processes failed"
    ]


async def test_orphans_are_reaped_every_interval_but_never_the_supervisors_own_processes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(_app, "_REAP_INTERVAL_SECONDS", 0.01)

    async def reap(own: Any) -> int:
        calls.append(own)
        return 0

    monkeypatch.setattr(_app, "reap_adopted", reap)

    task = asyncio.ensure_future(_app._reap_orphans())
    await until(lambda: len(calls) >= 2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert calls[0] is _process_tree.is_own_process
    assert task.cancelled()


NOT_TEXT_NAME_CHILD = """
import ctypes
import time

ctypes.CDLL(None).prctl(15, b"\\xff\\xfe\\xfdname", 0, 0, 0)
print("renamed", flush=True)
time.sleep(600)
"""


@linux_only
def test_zombie_children_are_listed_despite_a_process_name_that_is_not_text() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", NOT_TEXT_NAME_CHILD], stdout=subprocess.PIPE
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline().strip() == b"renamed"

        assert child.pid not in zombie_children_of(os.getpid())
    finally:
        child.kill()
        child.wait()
        if child.stdout is not None:
            child.stdout.close()
