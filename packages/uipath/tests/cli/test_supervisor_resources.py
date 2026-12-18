import os
import subprocess
import sys
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.cli.utils.supervisor import (  # noqa: F401
    ScanClock,
    no_default_event_loop,
    until,
)
from uipath._cli._supervisor import _process_tree, _resources
from uipath._cli._supervisor._process_tree import (
    SpawnedTree,
    forget_process_scan,
    process_group_members,
    spawn_tree,
)
from uipath._cli._supervisor._resources import (
    MEMORY_POLL_SECONDS,
    memory_supported,
    private_bytes,
)

needs_memory = pytest.mark.skipif(
    not memory_supported(), reason="memory is measured on Linux and Windows only"
)
linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="the scan of /proc is Linux only"
)

NOT_TEXT_NAME_CHILD = """
import ctypes
import time

ctypes.CDLL(None).prctl(15, b"\\xff\\xfe\\xfdname", 0, 0, 0)
print("renamed", flush=True)
time.sleep(600)
"""

ALLOCATING_CHILD = """
import os, sys, time

directory = sys.argv[1]
deadline = time.time() + 100
open(os.path.join(directory, "ready"), "w").close()
while not os.path.exists(os.path.join(directory, "trigger")) and time.time() < deadline:
    time.sleep(0.02)
size = 200 * 1024 * 1024
block = bytearray(size)
for offset in range(0, size, 4096):
    block[offset] = 1
open(os.path.join(directory, "done"), "w").close()
time.sleep(600)
"""

PARENT_WITH_CHILD = """
import os, subprocess, sys, time

directory = sys.argv[1]
child = subprocess.Popen(
    [
        sys.executable,
        "-c",
        "import os, sys, time\\n"
        "end = time.time() + 100\\n"
        "while time.time() < end and not os.path.exists("
        "os.path.join(sys.argv[1], 'end-child')):\\n"
        "    time.sleep(0.02)",
        directory,
    ]
)
open(os.path.join(directory, "ready"), "w").close()
child.wait()
time.sleep(600)
"""


FORKING_PARENT = """
import os, sys, time

directory = sys.argv[1]
size = 100 * 1024 * 1024
block = bytearray(size)
for offset in range(0, size, 4096):
    block[offset] = 1
child = os.fork()
if child == 0:
    open(os.path.join(directory, "child"), "w").write(str(os.getpid()))
    deadline = time.time() + 100
    while not os.path.exists(os.path.join(directory, "trigger")) and time.time() < deadline:
        time.sleep(0.02)
    for offset in range(0, size, 4096):
        block[offset] = 2
    open(os.path.join(directory, "done"), "w").close()
time.sleep(600)
"""


def python_command(script: str, directory: Path) -> tuple[list[str], dict[str, str]]:
    env = dict(os.environ)
    executable = sys.executable
    base = getattr(sys, "_base_executable", None)
    if sys.platform == "win32" and base:
        executable = base
        env.pop("__PYVENV_LAUNCHER__", None)
    return [executable, "-c", script, str(directory)], env


async def start(script: str, directory: Path) -> SpawnedTree:
    command, env = python_command(script, directory)
    return await spawn_tree(command, env)


async def until_exists(path: Path) -> None:
    await until(path.exists)


async def finish(tree: SpawnedTree) -> None:
    tree.kill()
    await tree.wait(10)
    tree.close()


@pytest.fixture
async def trees() -> AsyncIterator[list[SpawnedTree]]:
    started: list[SpawnedTree] = []
    yield started
    for tree in started:
        await finish(tree)
    forget_process_scan()


@needs_memory
@pytest.mark.timeout(120)
async def test_private_bytes_follows_an_allocation(
    tmp_path: Path, trees: list[SpawnedTree]
) -> None:
    tree = await start(ALLOCATING_CHILD, tmp_path)
    trees.append(tree)
    await until_exists(tmp_path / "ready")
    forget_process_scan()
    before = private_bytes(tree.pids())
    assert before is not None

    (tmp_path / "trigger").touch()
    await until_exists(tmp_path / "done")
    forget_process_scan()
    after = private_bytes(tree.pids())

    assert after is not None
    assert after - before > 150 * 1024 * 1024


@needs_memory
@pytest.mark.timeout(120)
async def test_the_tree_includes_a_child_process(
    tmp_path: Path, trees: list[SpawnedTree]
) -> None:
    tree = await start(PARENT_WITH_CHILD, tmp_path)
    trees.append(tree)
    await until_exists(tmp_path / "ready")
    forget_process_scan()

    pids = tree.pids()

    assert len(pids) == 2
    assert tree.pid in pids


@needs_memory
@pytest.mark.timeout(120)
def test_a_pid_that_is_gone_counts_nothing() -> None:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()

    assert private_bytes([process.pid]) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="the job object list is Windows")
@pytest.mark.timeout(120)
async def test_a_job_with_more_processes_than_the_first_buffer_holds_is_listed(
    tmp_path: Path, trees: list[SpawnedTree], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_process_tree, "_INITIAL_JOB_PIDS", 1)
    tree = await start(PARENT_WITH_CHILD, tmp_path)
    trees.append(tree)
    await until_exists(tmp_path / "ready")

    pids = tree.pids()

    assert len(pids) == 2
    assert tree.pid in pids


@needs_memory
@pytest.mark.timeout(120)
async def test_a_tree_that_has_exited_has_no_processes(
    tmp_path: Path, trees: list[SpawnedTree], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_process_tree, "_monotonic", ScanClock())
    tree = await start(PARENT_WITH_CHILD, tmp_path)
    trees.append(tree)
    await until_exists(tmp_path / "ready")
    forget_process_scan()
    assert len(tree.pids()) == 2

    tree.kill()
    assert await tree.wait(10) is not None

    assert tree.pids() == []


@needs_memory
@pytest.mark.timeout(120)
async def test_a_child_that_ends_leaves_the_list(
    tmp_path: Path, trees: list[SpawnedTree]
) -> None:
    tree = await start(PARENT_WITH_CHILD, tmp_path)
    trees.append(tree)
    await until_exists(tmp_path / "ready")
    forget_process_scan()
    assert len(tree.pids()) == 2

    (tmp_path / "end-child").touch()

    def only_the_leader() -> bool:
        forget_process_scan()
        return tree.pids() == [tree.pid]

    await until(only_the_leader, timeout=15.0)


@linux_only
@pytest.mark.timeout(120)
async def test_a_live_tree_is_listed_when_the_kept_scan_predates_it(
    tmp_path: Path, trees: list[SpawnedTree], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_process_tree, "_monotonic", ScanClock())
    forget_process_scan()
    process_group_members(os.getpid())

    tree = await start(ALLOCATING_CHILD, tmp_path)
    trees.append(tree)

    assert tree.pids() == [tree.pid]


@linux_only
@pytest.mark.timeout(120)
async def test_a_tree_the_scan_lists_has_each_process_once(
    tmp_path: Path, trees: list[SpawnedTree], monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = await start(PARENT_WITH_CHILD, tmp_path)
    trees.append(tree)
    await until_exists(tmp_path / "ready")
    forget_process_scan()

    pids = tree.pids()

    assert len(pids) == 2
    assert len(set(pids)) == 2
    assert pids.count(tree.pid) == 1


@linux_only
@pytest.mark.timeout(120)
async def test_one_scan_serves_every_tree_within_the_interval(
    tmp_path: Path, trees: list[SpawnedTree], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("one", "two"):
        directory = tmp_path / name
        directory.mkdir()
        tree = await start(PARENT_WITH_CHILD, directory)
        trees.append(tree)
        await until_exists(directory / "ready")
    scans: list[int] = []
    real_scan = _process_tree._scan_process_groups

    def counting_scan() -> _process_tree._ProcessGroups:
        scans.append(1)
        clock.now += _process_tree._SCAN_MAX_AGE_SECONDS * 2
        return real_scan()

    clock = ScanClock()
    monkeypatch.setattr(_process_tree, "_scan_process_groups", counting_scan)
    monkeypatch.setattr(_process_tree, "_monotonic", clock)
    forget_process_scan()

    first = trees[0].pids()
    second = trees[1].pids()

    assert len(scans) == 1
    assert len(first) == 2
    assert len(second) == 2

    clock.now += _process_tree._SCAN_MAX_AGE_SECONDS - 0.01
    trees[0].pids()
    assert len(scans) == 1

    clock.now += 0.02
    trees[0].pids()
    assert len(scans) == 2

    forget_process_scan()
    trees[0].pids()
    assert len(scans) == 3


@pytest.mark.parametrize("invalidate", [False, True])
def test_a_stalled_group_scan_cannot_delay_or_replace_a_newer_scan(
    invalidate: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    scans: list[int] = []

    def scan() -> _process_tree._ProcessGroups:
        scans.append(1)
        if len(scans) == 1:
            started.set()
            assert release.wait(10)
            return {}
        return {20: [(21, 100)]}

    def sample() -> list[int]:
        if invalidate:
            forget_process_scan()
        return process_group_members(20)

    monkeypatch.setattr(_process_tree, "_monotonic", ScanClock())
    monkeypatch.setattr(_process_tree, "_scan_process_groups", scan)
    monkeypatch.setattr(_process_tree, "read_state_and_start", lambda pid: ("S", 100))
    forget_process_scan()
    try:
        with ThreadPoolExecutor(max_workers=2) as readers:
            first = readers.submit(process_group_members, 10)
            try:
                assert started.wait(5)
                assert readers.submit(sample).result(timeout=2) == [20, 21]
            finally:
                release.set()
            assert first.result(timeout=5) == [10]
        assert process_group_members(20) == [20, 21]
        assert len(scans) == 2
    finally:
        forget_process_scan()


def test_cached_child_pids_are_checked_before_the_next_measurement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ScanClock()
    monkeypatch.setattr(_process_tree, "_monotonic", clock)
    monkeypatch.setattr(_process_tree, "_scan", (clock.now, {10: [(10, 1), (12, 2)]}))
    monkeypatch.setattr(_process_tree, "read_state_and_start", lambda pid: ("S", 2))
    assert process_group_members(10) == [10, 12]
    monkeypatch.setattr(_process_tree, "read_state_and_start", lambda pid: ("S", 3))
    assert process_group_members(10) == [10]


def test_a_failed_scan_is_distinguishable_from_a_worker_with_no_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failed() -> None:
        raise OSError("cannot list processes")

    monkeypatch.setattr(_process_tree, "_scan_process_groups", failed)
    forget_process_scan()
    with pytest.raises(OSError, match="cannot list processes"):
        process_group_members(10)


@linux_only
def test_a_process_without_smaps_rollup_is_measured_from_smaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block = bytearray(64 * 1024 * 1024)
    for offset in range(0, len(block), 4096):
        block[offset] = 1
    real_read = _resources._read_proc
    reads: list[str] = []

    def without_smaps_rollup(pid: int, name: str) -> str:
        reads.append(name)
        if name == "smaps_rollup":
            raise PermissionError(name)
        return real_read(pid, name)

    monkeypatch.setattr(_resources, "_read_proc", without_smaps_rollup)

    measured = private_bytes([os.getpid()])

    assert reads == ["smaps_rollup", "smaps"]
    assert measured is not None
    assert measured > 60 * 1024 * 1024


def test_unreadable_private_memory_is_not_replaced_with_shared_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(pid: int, name: str) -> str:
        if name == "status":
            return "RssAnon: 131072 kB"
        raise PermissionError(name)

    monkeypatch.setattr(_resources, "_read_proc", unreadable)
    assert _resources._linux_private_bytes(42) is None


def test_missing_measurements_are_distinct_from_a_zero_peak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_resources, "memory_supported", lambda: True)
    monkeypatch.setattr(_resources, "_private_bytes_of", {1: None, 2: 8192, 3: 0}.get)
    assert private_bytes([1]) is None
    assert private_bytes([1, 2]) == 8192
    assert private_bytes([3]) == 0


@linux_only
def test_a_process_whose_name_is_not_text_is_measured_from_smaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_read = _resources._read_proc

    def without_smaps_rollup(pid: int, name: str) -> str:
        if name == "smaps_rollup":
            raise PermissionError(name)
        return real_read(pid, name)

    monkeypatch.setattr(_resources, "_read_proc", without_smaps_rollup)
    child = subprocess.Popen(
        [sys.executable, "-c", NOT_TEXT_NAME_CHILD], stdout=subprocess.PIPE
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline().strip() == b"renamed"

        measured = private_bytes([child.pid])

        assert measured is not None
        assert measured > 0
    finally:
        child.kill()
        child.wait()
        if child.stdout is not None:
            child.stdout.close()


def test_private_bytes_is_none_where_memory_is_not_supported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_resources, "memory_supported", lambda: False)

    assert private_bytes([os.getpid()]) is None


def test_the_poll_interval_is_half_a_second() -> None:
    assert MEMORY_POLL_SECONDS == 0.5


def test_the_scan_is_reused_for_half_the_poll_interval() -> None:
    assert _process_tree._SCAN_MAX_AGE_SECONDS == MEMORY_POLL_SECONDS / 2


@linux_only
@pytest.mark.timeout(120)
@pytest.mark.parametrize("rollup", [True, False])
async def test_pages_a_forked_child_shares_with_its_parent_are_not_private(
    tmp_path: Path,
    trees: list[SpawnedTree],
    monkeypatch: pytest.MonkeyPatch,
    rollup: bool,
) -> None:
    if not rollup:
        real_read = _resources._read_proc

        def without_rollup(pid: int, name: str) -> str:
            if name == "smaps_rollup":
                raise FileNotFoundError(name)
            return real_read(pid, name)

        monkeypatch.setattr(_resources, "_read_proc", without_rollup)
    tree = await start(FORKING_PARENT, tmp_path)
    trees.append(tree)
    await until(
        lambda: (
            (tmp_path / "child").exists() and (tmp_path / "child").stat().st_size > 0
        )
    )
    child = int((tmp_path / "child").read_text())

    shared = private_bytes([child])
    (tmp_path / "trigger").touch()
    await until_exists(tmp_path / "done")
    written = private_bytes([child])

    assert shared is not None and written is not None
    assert shared < 30 * 1024 * 1024
    assert written > 80 * 1024 * 1024
