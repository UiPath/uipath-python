import asyncio
import os
import re
import sys
import tempfile
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.cli.test_supervisor_pool import FakeFactory
from tests.cli.utils.supervisor import (  # noqa: F401
    FakeTree,
    gone,
    no_default_event_loop,
    settle,
    until,
)
from uipath._cli._supervisor import _output, _spawn
from uipath._cli._supervisor._config import take_worker_environment
from uipath._cli._supervisor._output import OutputHub
from uipath._cli._supervisor._pool import Worker, WorkerPool, detach
from uipath._cli._supervisor._process_tree import SpawnedTree, spawn_tree
from uipath._cli._supervisor._spawn import SpawnFactory


def make_worker(label: str = "w1") -> Worker:
    return Worker("w1", "pipe-w1", FakeTree(), label=label)


@pytest.fixture
def emitted() -> list[str]:
    return []


@pytest.fixture
async def hub(emitted: list[str]) -> AsyncIterator[OutputHub]:
    hub = OutputHub(emitted.append)
    yield hub
    await hub.aclose()


def watched(hub: OutputHub, worker: Worker) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    hub.watch(worker, reader)
    return reader


async def test_the_hub_prefixes_each_line_with_the_workers_label(
    hub: OutputHub, emitted: list[str]
) -> None:
    worker = make_worker("job abc")
    reader = watched(hub, worker)
    reader.feed_data(b"one\ntwo\n")
    reader.feed_eof()
    await settle()
    await hub.aclose()
    assert emitted == ["[job abc] one", "[job abc] two"]


async def test_the_hub_follows_a_label_change(
    hub: OutputHub, emitted: list[str]
) -> None:
    worker = make_worker("worker w1")
    reader = watched(hub, worker)
    reader.feed_data(b"first\n")
    await settle()
    worker.label = "job abc"
    reader.feed_data(b"second\n")
    reader.feed_eof()
    await settle()
    await hub.aclose()
    assert emitted == ["[worker w1] first", "[job abc] second"]


@pytest.mark.skipif(
    sys.platform == "win32", reason="the output socket is a Unix socket"
)
async def test_a_forgotten_worker_is_not_expected_any_more(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    forgotten = Worker("x1", "pipe-x1", FakeTree(), label="job x")
    kept = Worker("x2", "pipe-x2", FakeTree(), label="job y")
    hub.expect(forgotten)
    hub.expect(kept)

    hub.forget(forgotten)
    hub.forget(forgotten)
    for worker_id in ("x1", "x2"):
        _, writer = await connect(path)
        writer.write(f"{worker_id}\nhello\n".encode())
        await writer.drain()
        writer.close()
    for _ in range(200):
        if len(emitted) == 2:
            break
        await asyncio.sleep(0.02)

    assert sorted(emitted) == ["[job y] hello", "[worker x1] hello"]


async def test_the_hub_keeps_undecodable_bytes(
    hub: OutputHub, emitted: list[str]
) -> None:
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"\xff\n")
    reader.feed_eof()
    await settle()
    await hub.aclose()
    assert emitted == ["[w] �"]


async def test_the_hub_survives_a_line_longer_than_the_readers_limit(
    hub: OutputHub, emitted: list[str]
) -> None:
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"x" * 200_000 + b"\nafter\n")
    reader.feed_eof()
    await settle()
    await hub.aclose()
    assert len(emitted) > 2
    assert all(line.startswith("[w] ") for line in emitted)
    assert sum(line.count("x") for line in emitted) == 200_000
    assert emitted[-1] == "[w] after"


async def test_a_line_longer_than_the_limit_is_cut_and_its_rest_ends_at_the_next_line_end(
    monkeypatch: pytest.MonkeyPatch, hub: OutputHub, emitted: list[str]
) -> None:
    monkeypatch.setattr(_output, "_MAX_LINE_CHARS", 10)
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"a" * 25)
    await settle()
    reader.feed_data(b"bc\nnext\n")
    reader.feed_eof()
    await settle()
    await hub.aclose()
    assert emitted == ["[w] " + "a" * 10, "[w] " + "a" * 10, "[w] aaaaabc", "[w] next"]


async def test_the_hub_emits_a_last_line_without_a_newline(
    hub: OutputHub, emitted: list[str]
) -> None:
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"one\r\ntwo")
    reader.feed_eof()
    await settle()
    await hub.aclose()
    assert emitted == ["[w] one", "[w] two"]


async def test_the_hub_keeps_reading_when_emit_fails() -> None:
    seen: list[str] = []

    def emit(line: str) -> None:
        seen.append(line)
        if len(seen) == 1:
            raise OSError("closed")

    hub = OutputHub(emit)
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"one\ntwo\n")
    reader.feed_eof()
    await settle()
    await hub.aclose()
    assert seen == ["[w] one", "[w] two"]


async def test_closing_the_hub_does_not_wait_for_an_output_that_never_ends(
    monkeypatch: pytest.MonkeyPatch, emitted: list[str]
) -> None:
    monkeypatch.setattr(_output, "_CLOSE_WAIT_SECONDS", 0.05)
    hub = OutputHub(emitted.append)
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"hello\n")
    await asyncio.wait_for(hub.aclose(), 10)
    assert emitted == ["[w] hello"]


async def test_closing_the_hub_lets_a_finished_output_drain(
    emitted: list[str],
) -> None:
    hub = OutputHub(emitted.append)
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"late\n")
    reader.feed_eof()
    await hub.aclose()
    assert emitted == ["[w] late"]


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[SpawnedTree]:
    trees: list[SpawnedTree] = []

    async def recording_spawn(
        command: list[str], env: dict[str, str] | None = None
    ) -> SpawnedTree:
        tree = await spawn_tree(command, env)
        trees.append(tree)
        return tree

    monkeypatch.setattr(_spawn, "spawn_tree", recording_spawn)
    return trees


@pytest.fixture(autouse=True)
def no_process_left(spawned: list[SpawnedTree]) -> Any:
    yield
    for tree in spawned:
        tree.kill()
        tree.close()


@pytest.mark.timeout(120)
async def test_a_spawned_worker_serves_and_retires(
    hub: OutputHub, spawned: list[SpawnedTree]
) -> None:
    factory = SpawnFactory(hub)
    await factory.start()
    worker = await factory.create()
    assert await worker.proxy.Register() is True
    assert worker.tree.alive()
    assert worker.label == f"worker {worker.worker_id}"
    await detach(worker)
    assert await worker.tree.wait(30) == 0
    worker.tree.close()
    await factory.aclose()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe paths use TMPDIR")
@pytest.mark.timeout(120)
async def test_worker_binds_with_a_long_alias_for_the_same_tmpdir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, hub: OutputHub
) -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        alias = tmp_path / ("alias" * 24)
        alias.symlink_to(directory, target_is_directory=True)
        monkeypatch.setenv("TMPDIR", directory)
        override = {"TMPDIR": directory, "UIPATH_SERVER_WORKER_ENV_TMPDIR": str(alias)}
        factory = SpawnFactory(hub, take_worker_environment(override))

        worker = await factory.create()
        try:
            assert await worker.proxy.Register() is True
        finally:
            await detach(worker)
            await worker.tree.wait(30)
            worker.tree.close()
            await factory.aclose()


@pytest.mark.timeout(120)
async def test_worker_startup_output_uses_utf8_even_with_a_code_page_override(
    hub: OutputHub, emitted: list[str], tmp_path: Path
) -> None:
    (tmp_path / "sitecustomize.py").write_text('print("caf" + chr(233), flush=True)\n')
    env = {"PYTHONIOENCODING": "cp1252", "PYTHONPATH": str(tmp_path)}
    factory = SpawnFactory(hub, env)
    worker = await factory.create()
    try:
        await until(lambda: any("caf" in line for line in emitted))
        assert f"[worker {worker.worker_id}] caf\u00e9" in emitted
    finally:
        await detach(worker)
        await worker.tree.wait(30)
        worker.tree.close()
        await factory.aclose()


def patch_command(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(
        _spawn,
        "server_command",
        lambda *args, **kwargs: ([sys.executable, "-c", code], None),
    )


@pytest.mark.timeout(120)
async def test_the_worker_is_told_the_supervisors_pid(
    monkeypatch: pytest.MonkeyPatch, hub: OutputHub, spawned: list[SpawnedTree]
) -> None:
    commands: list[tuple[str, ...]] = []

    def recording_command(*args: str, **kwargs: Any) -> tuple[list[str], None]:
        commands.append(args)
        return [sys.executable, "-c", "raise SystemExit(3)"], None

    monkeypatch.setattr(_spawn, "server_command", recording_command)
    with pytest.raises(RuntimeError):
        await SpawnFactory(hub).create()

    command = list(commands[0])
    assert command[command.index("--parent-pid") + 1] == str(os.getpid())


@pytest.mark.timeout(120)
async def test_a_worker_that_cannot_start_is_cleaned_up(
    monkeypatch: pytest.MonkeyPatch, hub: OutputHub, spawned: list[SpawnedTree]
) -> None:
    patch_command(monkeypatch, "raise SystemExit(3)")
    factory = SpawnFactory(hub)
    with pytest.raises(RuntimeError):
        await factory.create()
    assert len(spawned) == 1
    assert spawned[0].alive() is False
    assert await gone(spawned[0].pid, 30)


@pytest.mark.timeout(120)
async def test_a_cancelled_create_leaves_no_process_behind(
    monkeypatch: pytest.MonkeyPatch, hub: OutputHub, spawned: list[SpawnedTree]
) -> None:
    patch_command(monkeypatch, "import time; print('up', flush=True); time.sleep(600)")
    factory = SpawnFactory(hub)
    task = asyncio.ensure_future(factory.create())
    await until(lambda: bool(spawned))
    pid = spawned[0].pid
    await settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await spawned[0].wait(30) is not None
    assert await gone(pid, 30)


@pytest.mark.timeout(120)
async def test_start_up_output_carries_the_workers_label(
    monkeypatch: pytest.MonkeyPatch,
    hub: OutputHub,
    emitted: list[str],
    spawned: list[SpawnedTree],
) -> None:
    patch_command(monkeypatch, "print('booting', flush=True); raise SystemExit(3)")
    factory = SpawnFactory(hub)
    with pytest.raises(RuntimeError):
        await factory.create()
    await hub.aclose()
    assert len(emitted) == 1
    assert emitted[0].endswith("] booting")
    assert not emitted[0].startswith("[] ")
    assert emitted[0].startswith("[worker ")


WAIT = 10.0


class BlockedEmit:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.entered = threading.Event()
        self.lines: list[str] = []
        self.threads: list[int] = []

    def __call__(self, line: str) -> None:
        self.entered.set()
        self.threads.append(threading.get_ident())
        self.release.wait(WAIT)
        self.lines.append(line)


async def wait_until(condition: Any) -> None:
    await until(condition, WAIT)


async def test_a_writer_that_blocks_does_not_stall_the_loop_and_overflow_is_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_output, "_MAX_QUEUED_LINES", 5)
    blocked = BlockedEmit()
    hub = OutputHub(blocked)
    worker = make_worker("w")
    reader = watched(hub, worker)
    reader.feed_data("".join(f"line {i}\n" for i in range(100)).encode())
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    beat = asyncio.ensure_future(ticker())
    try:
        await asyncio.wait_for(asyncio.to_thread(blocked.entered.wait, WAIT), WAIT)
        seen = ticks
        await wait_until(lambda: ticks >= seen + 5)
        blocked.release.set()
        await wait_until(hub._queue.empty)
        reader.feed_data(b"after\n")
        reader.feed_eof()
        await hub.aclose()
    finally:
        beat.cancel()
        blocked.release.set()

    notices = [line for line in blocked.lines if line.startswith("[supervisor] ")]
    normal = [line for line in blocked.lines if line.startswith("[w] ")]
    assert len(notices) == 1
    match = re.fullmatch(
        r"\[supervisor\] dropped (\d+) lines of worker output", notices[0]
    )
    assert match is not None
    dropped = int(match.group(1))
    assert dropped > 0
    assert len(normal) + dropped == 101
    assert normal[-1] == "[w] after"
    assert blocked.lines.index(notices[0]) == len(blocked.lines) - 2
    numbers = [int(line.split()[-1]) for line in normal[:-1]]
    assert numbers == sorted(numbers)
    assert threading.get_ident() not in blocked.threads


async def test_lines_over_the_size_budget_are_dropped_and_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_output, "_MAX_QUEUED_CHARS", 1000)
    blocked = BlockedEmit()
    hub = OutputHub(blocked)
    reader = watched(hub, make_worker("w"))
    text = "x" * 100
    reader.feed_data("".join(f"{text}\n" for _ in range(30)).encode())
    try:
        await asyncio.wait_for(asyncio.to_thread(blocked.entered.wait, WAIT), WAIT)
        await settle()
        blocked.release.set()
        await wait_until(hub._queue.empty)
        reader.feed_eof()
        await hub.aclose()
    finally:
        blocked.release.set()

    notices = [line for line in blocked.lines if line.startswith("[supervisor] ")]
    normal = [line for line in blocked.lines if line.startswith("[w] ")]
    assert len(normal) < 30
    assert all(line == f"[w] {text}" for line in normal)
    assert len(notices) == 1
    assert (
        notices[0] == f"[supervisor] dropped {30 - len(normal)} lines of worker output"
    )


async def test_the_lines_of_one_worker_keep_their_order(emitted: list[str]) -> None:
    hub = OutputHub(emitted.append)
    reader = watched(hub, make_worker("w"))
    reader.feed_data("".join(f"line {i}\n" for i in range(2000)).encode())
    reader.feed_eof()
    await hub.aclose()

    assert emitted == [f"[w] line {i}" for i in range(2000)]


async def test_closing_the_hub_returns_when_the_writer_is_stuck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_output, "_CLOSE_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(_output, "_MAX_QUEUED_LINES", 1)
    blocked = BlockedEmit()
    hub = OutputHub(blocked)
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"one\n")
    await asyncio.wait_for(asyncio.to_thread(blocked.entered.wait, WAIT), WAIT)
    try:
        reader.feed_data(b"two\n")
        reader.feed_eof()
        await asyncio.wait_for(hub.aclose(), 5.0)
    finally:
        blocked.release.set()
    assert hub._writer is not None
    await asyncio.to_thread(hub._writer.join, WAIT)
    assert not hub._writer.is_alive()
    assert blocked.lines == ["[w] one", "[w] two"]


async def test_a_lines_label_is_taken_when_the_line_is_read() -> None:
    blocked = BlockedEmit()
    hub = OutputHub(blocked)
    worker = make_worker("job a")
    reader = watched(hub, worker)
    reader.feed_data(b"one\n")
    await asyncio.wait_for(asyncio.to_thread(blocked.entered.wait, WAIT), WAIT)
    reader.feed_data(b"two\n")
    await settle()
    worker.label = "worker w1"
    blocked.release.set()
    reader.feed_eof()
    await hub.aclose()

    assert blocked.lines == ["[job a] one", "[job a] two"]


async def test_a_fragment_is_printed_under_the_label_it_arrived_under(
    emitted: list[str],
) -> None:
    hub = OutputHub(emitted.append)
    worker = make_worker("job A")
    reader = watched(hub, worker)
    reader.feed_data(b"x")
    await settle()
    worker.label = "job B"
    reader.feed_data(b"y\n")
    reader.feed_eof()
    await hub.aclose()

    assert emitted == ["[job A] x", "[job B] y"]


async def test_output_of_one_job_that_spans_several_reads_is_one_line(
    emitted: list[str],
) -> None:
    hub = OutputHub(emitted.append)
    reader = watched(hub, make_worker("job A"))
    reader.feed_data(b"par")
    await settle()
    reader.feed_data(b"tial\n")
    reader.feed_eof()
    await hub.aclose()

    assert emitted == ["[job A] partial"]


async def test_closing_the_hub_twice_is_harmless(emitted: list[str]) -> None:
    hub = OutputHub(emitted.append)
    reader = watched(hub, make_worker("w"))
    reader.feed_data(b"one\n")
    reader.feed_eof()
    await hub.aclose()
    await hub.aclose()

    assert emitted == ["[w] one"]


TAIL_PROGRAM = (
    "import os, sys\n"
    "for i in range(50):\n"
    "    print('last', i)\n"
    "sys.stdout.flush()\n"
    "os._exit(3)\n"
)


@pytest.mark.timeout(120)
async def test_the_last_lines_of_a_retired_worker_that_died_are_printed(
    hub: OutputHub, emitted: list[str], spawned: list[SpawnedTree]
) -> None:
    tree = await spawn_tree([sys.executable, "-c", TAIL_PROGRAM], None)
    spawned.append(tree)
    worker = Worker("w1", "pipe-w1", tree, label="worker w1")
    hub.watch(worker, tree.output)
    pool = WorkerPool(FakeFactory(), 0, 50)

    pool.release(worker, clean=False)
    await pool.aclose()
    await hub.aclose()

    assert emitted == [f"[worker w1] last {i}" for i in range(50)]


@pytest.mark.timeout(120)
async def test_the_last_lines_of_a_worker_that_failed_to_start_are_printed(
    monkeypatch: pytest.MonkeyPatch,
    hub: OutputHub,
    emitted: list[str],
    spawned: list[SpawnedTree],
) -> None:
    patch_command(monkeypatch, TAIL_PROGRAM)
    with pytest.raises(RuntimeError):
        await SpawnFactory(hub).create()
    await hub.aclose()

    assert [line.split("] ", 1)[1] for line in emitted] == [
        f"last {i}" for i in range(50)
    ]
