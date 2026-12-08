import subprocess
import sys
from pathlib import Path

import pytest

from tests.cli.utils.supervisor import gone, read_pid
from uipath._cli._supervisor._process_tree import (
    SpawnedTree,
    normalize_exit_code,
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
