import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from uipath_ipc import NamedPipeClientTransport, NamedPipeServerTransport

from tests.cli.utils import supervisor as helpers
from tests.cli.utils.supervisor import (  # noqa: F401
    gone,
    no_default_event_loop,
    pid_alive,
    read_pid,
    unique_pipe,
    wait_without_yielding,
)
from uipath._cli._supervisor._process_tree import (
    SpawnedTree,
    normalize_exit_code,
    remove_stale_pipe,
    server_command,
    spawn_tree,
)

SCRIPT = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
with open(sys.argv[1] + ".tmp", "w") as f:
    f.write(str(child.pid))
import os
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
if sys.argv[2] == "stay":
    time.sleep(600)
sys.exit(int(sys.argv[2]))
"""


async def _start(pid_file: Path, mode: str) -> SpawnedTree:
    return await spawn_tree([sys.executable, "-c", SCRIPT, str(pid_file), mode])


async def _end(tree: SpawnedTree) -> None:
    tree.kill()
    await tree.wait(10)
    tree.close()


@pytest.mark.timeout(120)
async def test_kill_ends_the_process_and_its_child(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    tree = await _start(pid_file, "stay")
    try:
        child = await read_pid(pid_file)
        tree.kill()
        assert await tree.wait(10) == 137
        assert await gone(child, 10)
        assert not tree.alive()
    finally:
        await _end(tree)


@pytest.mark.timeout(120)
async def test_wait_reports_the_exit_code(tmp_path: Path) -> None:
    tree = await _start(tmp_path / "child.pid", "7")
    try:
        assert await tree.wait(10) == 7
    finally:
        await _end(tree)


@pytest.mark.timeout(120)
async def test_wait_times_out_while_the_process_runs(tmp_path: Path) -> None:
    tree = await _start(tmp_path / "child.pid", "stay")
    try:
        assert await tree.wait(0.2) is None
        assert tree.alive()
        tree.kill()
        assert await tree.wait(10) == 137
    finally:
        await _end(tree)


@pytest.mark.timeout(120)
async def test_close_ends_what_the_process_left_behind(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    tree = await _start(pid_file, "0")
    try:
        child = await read_pid(pid_file)
        assert await tree.wait(10) == 0
        tree.close()
        assert await gone(child, 10)
    finally:
        await _end(tree)


@pytest.mark.timeout(120)
async def test_kill_and_close_after_exit_are_harmless(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    tree = await _start(pid_file, "5")
    try:
        assert await tree.wait(10) == 5
        for _ in range(2):
            tree.kill()
            tree.close()
        assert not tree.alive()
        assert await tree.wait(1) == 5
    finally:
        await _end(tree)


@pytest.mark.timeout(120)
async def test_output_carries_stdout_and_stderr() -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr)"
    tree = await spawn_tree([sys.executable, "-c", code])
    try:
        assert {b"out", b"err"} <= set((await tree.output.read()).split())
        assert await tree.wait(10) == 0
    finally:
        await _end(tree)


def test_normalize_exit_code() -> None:
    assert [normalize_exit_code(c) for c in (None, -9, 3)] == [1, 137, 3]


@pytest.mark.timeout(120)
def test_server_command_runs_the_cli() -> None:
    command, env = server_command("--help")
    result = subprocess.run(
        command, env=env, capture_output=True, text=True, check=True
    )
    assert "--ipc-pipe" in result.stdout


@pytest.mark.timeout(120)
async def test_unread_output_holds_the_writer_back_and_arrives_whole() -> None:
    total = 16 * 1024 * 1024
    code = (
        "import sys\n"
        "chunk = b'x' * 65536\n"
        f"for _ in range({total} // len(chunk)):\n"
        "    sys.stdout.buffer.write(chunk)\n"
        "sys.stdout.buffer.flush()\n"
    )
    tree = await spawn_tree([sys.executable, "-c", code])
    try:
        assert await tree.wait(2.0) is None
        received = 0
        while chunk := await tree.output.read(1024 * 1024):
            received += len(chunk)
        assert received == total
        assert await tree.wait(30) == 0
    finally:
        await _end(tree)


@pytest.mark.timeout(120)
async def test_close_ends_a_running_process_and_its_child(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    tree = await _start(pid_file, "stay")
    try:
        child = await read_pid(pid_file)
        tree.close()
        assert await tree.wait(10) is not None
        assert await gone(tree.pid, 10)
        assert await gone(child, 10)
    finally:
        await _end(tree)


def _failing_attach(monkeypatch: pytest.MonkeyPatch, error: Exception) -> list[Any]:
    created: list[Any] = []

    def attach(self: Any) -> None:
        created.append(self)
        raise error

    monkeypatch.setattr(
        "uipath._cli._supervisor._process_tree._WindowsTree.attach", attach
    )
    return created


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
@pytest.mark.timeout(120)
async def test_a_process_that_cannot_join_its_job_is_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _failing_attach(monkeypatch, OSError("could not assign"))
    with pytest.raises(OSError, match="could not assign"):
        await spawn_tree([sys.executable, "-c", "import time; time.sleep(600)"])
    tree = created[0]
    try:
        assert await gone(tree.pid, 10)
        assert tree._job is None
    finally:
        tree.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
@pytest.mark.timeout(120)
async def test_a_process_is_ended_when_job_setup_fails_unexpectedly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _failing_attach(monkeypatch, RuntimeError("boom"))
    with pytest.raises(RuntimeError, match="boom"):
        await spawn_tree([sys.executable, "-c", "import time; time.sleep(600)"])
    tree = created[0]
    try:
        assert await gone(tree.pid, 10)
    finally:
        tree.close()


@pytest.mark.skipif(sys.platform == "win32", reason="descriptor inheritance is POSIX")
@pytest.mark.timeout(120)
async def test_a_descriptor_in_pass_fds_is_inherited(tmp_path: Path) -> None:
    ours, theirs = socket.socketpair()
    script = (
        "import socket, sys; "
        "s = socket.socket(fileno=int(sys.argv[1])); "
        "s.sendall(b'hello'); s.close()"
    )
    tree = await spawn_tree(
        [sys.executable, "-c", script, str(theirs.fileno())],
        pass_fds=(theirs.fileno(),),
    )
    try:
        theirs.close()
        ours.settimeout(30)
        assert ours.recv(5) == b"hello"
        assert await tree.wait(30) == 0
    finally:
        ours.close()
        await _end(tree)


@pytest.mark.skipif(sys.platform == "win32", reason="descriptor inheritance is POSIX")
@pytest.mark.timeout(120)
async def test_a_descriptor_outside_pass_fds_is_not_inherited() -> None:
    ours, theirs = socket.socketpair()
    script = (
        "import os, sys; "
        "sys.exit(9 if os.path.exists('/proc/self/fd/' + sys.argv[1]) else 0)"
    )
    tree = await spawn_tree([sys.executable, "-c", script, str(theirs.fileno())])
    try:
        assert await tree.wait(30) == 0
    finally:
        ours.close()
        theirs.close()
        await _end(tree)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses descriptors")
async def test_pass_fds_is_refused_on_windows() -> None:
    with pytest.raises(ValueError, match="pass_fds"):
        await spawn_tree([sys.executable, "-c", "pass"], pass_fds=(3,))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows hands pids out again")
@pytest.mark.timeout(120)
async def test_a_pid_held_by_a_process_created_after_it_was_first_seen_counts_as_gone() -> (
    None
):
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        # Windows reuses pids; an earlier test may have recorded this one.
        helpers._first_seen.pop(process.pid, None)
        assert pid_alive(process.pid) is True

        helpers._first_seen[process.pid] = time.time() - 3600

        assert pid_alive(process.pid) is False
        assert await gone(process.pid, 1) is True
    finally:
        process.kill()
        process.wait()


@pytest.mark.timeout(120)
async def test_a_process_ended_from_outside_is_not_alive_before_the_loop_hears_of_it(
    tmp_path: Path,
) -> None:
    tree = await _start(tmp_path / "child.pid", "stay")
    try:
        await read_pid(tmp_path / "child.pid")
        assert tree.alive()

        helpers.kill_process(tree.pid)
        wait_without_yielding(lambda: not pid_alive(tree.pid))

        assert tree.alive() is False
    finally:
        await _end(tree)


@pytest.mark.skipif(sys.platform == "win32", reason="named pipes are sockets only here")
def test_a_stale_pipe_is_removed_where_the_ipc_library_binds_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    name = unique_pipe("uipath-stale-pipe")
    stale = Path(NamedPipeServerTransport(name)._posix_address)
    stale.touch()

    remove_stale_pipe(name)

    assert not stale.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="named pipes are sockets only here")
def test_the_ipc_library_still_names_the_path_of_a_pipe() -> None:
    client = NamedPipeClientTransport("x")._posix_address
    server = NamedPipeServerTransport("x")._posix_address

    assert client == server
    assert client.endswith("CoreFxPipe_x")
