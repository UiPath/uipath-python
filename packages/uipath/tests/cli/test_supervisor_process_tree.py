import asyncio
import json
import os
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
    end_group,
    gone,
    no_default_event_loop,
    pid_alive,
    read_pid,
    unique_pipe,
    wait_without_yielding,
)
from uipath._cli._supervisor import _process_tree
from uipath._cli._supervisor._process_tree import (
    SpawnedTree,
    forget_process_scan,
    interpreter_options,
    is_own_process,
    normalize_exit_code,
    process_group_members,
    remove_stale_pipe,
    server_command,
    spawn_tree,
)

_CHILD_OPTIONS = [
    "-B",
    "-X",
    "utf8",
    "-X",
    "int_max_str_digits=5000",
    "-W",
    "error::ResourceWarning",
]

_REPORT = (
    "[sys.warnoptions, sorted(str(item) for item in sys._xoptions.items()), "
    "sys.flags.dont_write_bytecode]"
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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux worker identity")
@pytest.mark.timeout(60)
@pytest.mark.parametrize("without_pidfd", [False, True])
async def test_spawned_worker_kill_survives_an_unreadable_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, without_pidfd: bool
) -> None:
    if without_pidfd:
        monkeypatch.setattr(_process_tree, "_open_pidfd", lambda pid: None)
    pid_file = tmp_path / "child.pid"
    tree = await _start(pid_file, "stay")
    try:
        child = await read_pid(pid_file)
        assert tree.alive()
        with monkeypatch.context() as during_stop:
            during_stop.setattr(_process_tree, "read_state_and_start", lambda pid: None)
            tree.kill()
            assert await tree.wait(5) == 137
            assert await gone(child, 5)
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
def test_server_command_carries_the_interpreter_options() -> None:
    script = (
        "import json\n"
        "from uipath._cli._supervisor._process_tree import server_command\n"
        'print(json.dumps(server_command("--worker")[0]))\n'
    )
    result = subprocess.run(
        [sys.executable, *_CHILD_OPTIONS, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    command = json.loads(result.stdout)
    assert command[-4] == "-c"
    assert command[-2:] == ["server", "--worker"]
    carried = command[1:-4]
    assert "-B" in carried
    assert "-Werror::ResourceWarning" in carried
    pairs = list(zip(carried, carried[1:], strict=False))
    assert ("-X", "utf8") in pairs
    assert ("-X", "int_max_str_digits=5000") in pairs
    x_values = [value for flag, value in pairs if flag == "-X"]
    assert len(x_values) == len(set(x_values))


@pytest.mark.timeout(120)
def test_a_process_started_with_the_carried_options_is_configured_like_its_parent() -> (
    None
):
    child_script = (
        "import json, os, sys\n"
        "from uipath._cli._supervisor._process_tree import server_command\n"
        'command, env = server_command("--worker")\n'
        f"print(json.dumps({{'report': {_REPORT}, 'command': command, "
        "'launcher': None if env is None else env.get('__PYVENV_LAUNCHER__')}))\n"
    )
    first = subprocess.run(
        [sys.executable, *_CHILD_OPTIONS, "-c", child_script],
        capture_output=True,
        text=True,
        check=True,
    )
    reported = json.loads(first.stdout)
    command = reported["command"]
    head = command[: command.index("-c")]
    env = dict(os.environ)
    if reported["launcher"] is not None:
        env["__PYVENV_LAUNCHER__"] = reported["launcher"]
    second = subprocess.run(
        [*head, "-c", f"import json, sys\nprint(json.dumps({_REPORT}))"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(second.stdout) == reported["report"]
    assert reported["report"][2] == 1
    assert reported["report"][0] == ["error::ResourceWarning"]


def test_interpreter_options_adds_only_what_the_helper_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "_xoptions",
        {"utf8": True, "int_max_str_digits": "5000", "frozen_modules": "off"},
    )
    monkeypatch.setattr(
        subprocess,
        "_args_from_interpreter_flags",
        lambda: ["-B", "-X", "utf8", "-X", "frozen_modules=off"],
    )
    assert interpreter_options() == [
        "-B",
        "-X",
        "utf8",
        "-X",
        "frozen_modules=off",
        "-X",
        "int_max_str_digits=5000",
    ]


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
    theirs.set_inheritable(True)
    script = """
import errno, os, sys
try:
    os.fstat(int(sys.argv[1]))
except OSError as error:
    sys.exit(0 if error.errno == errno.EBADF else 1)
sys.exit(9)
"""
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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux worker identity")
@pytest.mark.parametrize("without_pidfd", [False, True])
async def test_unreadable_stat_after_exit_does_not_signal_a_recycled_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, without_pidfd: bool
) -> None:
    if without_pidfd:
        monkeypatch.setattr(_process_tree, "_open_pidfd", lambda pid: None)
    tree = await _start(tmp_path / "child.pid", "stay")
    try:
        await read_pid(tmp_path / "child.pid")
        helpers.kill_process(tree.pid)
        wait_without_yielding(lambda: not pid_alive(tree.pid))
        # asyncio has not delivered the exit notification yet.
        with monkeypatch.context() as during_stop:
            during_stop.setattr(_process_tree, "read_state_and_start", lambda pid: None)
            during_stop.setattr(os, "killpg", lambda *_: pytest.fail("late group kill"))
            assert not tree.alive()
            tree.kill()
    finally:
        await _end(tree)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux worker identity")
async def test_start_time_mismatch_prevents_a_group_kill_without_pidfd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_process_tree, "_open_pidfd", lambda pid: None)
    tree = await _start(tmp_path / "child.pid", "stay")
    try:
        await read_pid(tmp_path / "child.pid")
        with monkeypatch.context() as during_stop:
            during_stop.setattr(
                _process_tree, "read_state_and_start", lambda pid: ("S", -1)
            )
            during_stop.setattr(os, "killpg", lambda *_: pytest.fail("wrong process"))
            assert not tree.alive()
            tree.kill()
    finally:
        await _end(tree)


@pytest.mark.skipif(
    sys.platform not in ("linux", "win32"),
    reason="requires /proc or Windows process handles",
)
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


NAMED_CHILD = r"""
import ctypes, sys, time
ctypes.CDLL(None).prctl(15, b"\xff\xfe\xfdname")
print("named", flush=True)
time.sleep(60)
"""

LEADER_OF_NAMED_CHILD = f"""
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", {NAMED_CHILD!r}], stdout=subprocess.PIPE)
assert child.stdout is not None
child.stdout.readline()
print(child.pid, flush=True)
time.sleep(60)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="/proc is Linux")
@pytest.mark.timeout(120)
def test_a_process_with_an_undecodable_name_is_still_a_group_member() -> None:
    leader = subprocess.Popen(
        [sys.executable, "-c", LEADER_OF_NAMED_CHILD],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    assert leader.stdout is not None
    try:
        child_pid = int(leader.stdout.readline())
        forget_process_scan()

        members = process_group_members(leader.pid)

        assert child_pid in members
        assert leader.pid in members
    finally:
        forget_process_scan()
        end_group(leader.pid)
        leader.wait()
        leader.stdout.close()


@pytest.mark.parametrize("setting", [None, "cp1252:backslashreplace"])
@pytest.mark.parametrize("flags", [[], ["-E"], ["-I", "-X", "utf8=0"]])
def test_worker_capture_keeps_the_job_environment_and_uses_utf8(
    monkeypatch: pytest.MonkeyPatch, setting: str | None, flags: list[str]
) -> None:
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    extra = {"PYTHONIOENCODING": setting} if setting is not None else {}
    monkeypatch.setattr(
        _process_tree,
        "_CLI_ENTRY",
        "import os, sys, json\n"
        "print(json.dumps([os.getenv('PYTHONIOENCODING'), sys.flags.isolated]))\n"
        "print(chr(233))\n"
        "print(chr(233), file=sys.stderr)",
    )
    command, env = server_command("--worker", extra_environment=extra)
    command[1:1] = flags

    result = subprocess.run(
        command, env=env, capture_output=True, check=True, timeout=30
    )

    header, out = result.stdout.decode("utf-8").splitlines()
    assert json.loads(header) == [setting, int("-I" in flags)]
    assert out == result.stderr.decode("utf-8").strip() == chr(233)


def test_server_command_puts_the_extra_environment_over_the_inherited_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PROBE_INHERITED", "a")
    monkeypatch.setenv("PROBE_REPLACED", "old")

    _, env = server_command("--worker", extra_environment={"PROBE_REPLACED": "new"})

    assert env is not None
    assert env["PROBE_INHERITED"] == "a"
    assert env["PROBE_REPLACED"] == "new"


@pytest.mark.skipif(sys.platform != "linux", reason="orphans are adopted on Linux")
@pytest.mark.timeout(120)
async def test_a_started_process_is_own_until_its_exit_is_seen(tmp_path: Path) -> None:
    tree = await _start(tmp_path / "child.pid", "3")
    try:
        assert is_own_process(tree.pid) is True
        assert await tree.wait(10) == 3
        assert is_own_process(tree.pid) is False
    finally:
        await _end(tree)


@pytest.mark.skipif(sys.platform != "linux", reason="orphans are adopted on Linux")
@pytest.mark.timeout(120)
async def test_every_pid_is_own_while_a_process_is_being_started(
    tmp_path: Path,
) -> None:
    unrelated = 2**22 + 1
    starting = asyncio.ensure_future(_start(tmp_path / "child.pid", "stay"))
    await asyncio.sleep(0)
    during = is_own_process(unrelated)
    tree = await starting
    try:
        assert during is True
        assert is_own_process(unrelated) is False
    finally:
        await _end(tree)
