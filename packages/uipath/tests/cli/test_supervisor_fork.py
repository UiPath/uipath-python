import asyncio
import contextlib
import logging
import os
import subprocess
import sys
import time
import types
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from tests.cli.utils.supervisor import (  # noqa: F401
    FAIL_ONE_FORK_MODULE,
    HANG_MODULE,
    THREAD_MODULE,
    FakeTree,
    ScanClock,
    descendants_of,
    end_group,
    end_process,
    fake_distribution,
    gone,
    group_of,
    job_key,
    make_project,
    names_returning,
    no_default_event_loop,
    pid_alive,
    python_path_with,
    read_pid,
    run_request,
    settle,
    start_ticks_of,
    unique_pipe,
    until,
    wait_without_yielding,
    worker_pids_of,
    write_module,
)
from uipath._cli._supervisor import _app, _fork, _output, _process_tree
from uipath._cli._supervisor._config import SupervisorConfig
from uipath._cli._supervisor._fork import (
    ForkedTree,
    ForkFactory,
    TemplateGone,
    TemplateNotForkSafe,
)
from uipath._cli._supervisor._linux_proc import parse_start_ticks, read_state_and_start
from uipath._cli._supervisor._output import OutputHub
from uipath._cli._supervisor._pool import (
    Worker,
    WorkerUnavailable,
    attach,
    detach,
    read_output_to_end,
)
from uipath._cli._supervisor._process_tree import (
    SpawnedTree,
    forget_process_scan,
    process_group_members,
    remove_stale_pipe,
    server_command,
    spawn_tree,
)

linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="the fork template runs on Linux only"
)

TEMPLATE_ONLY_HANG_MODULE = """
import sys
import time

if "--fork-template" in sys.argv:
    time.sleep(3600)
"""

BLOCK_FORK_MODULE = """
import os
import time

_entered = os.environ.get("FORK_ENTERED_MARKER")


def _fork():
    if _entered:
        open(_entered, "w").close()
    time.sleep(3600)


os.fork = _fork
"""

BLOCK_FIRST_FORK_MODULE = """
import os
import time

_marker = os.environ["FORK_BLOCK_MARKER"]
_entered = os.environ["FORK_ENTERED_MARKER"]


def _fork():
    open(_entered, "w").close()
    time.sleep(3600)


if not os.path.exists(_marker):
    open(_marker, "w").close()
    os.fork = _fork
"""

DELAY_FORK_MODULE = """
import os
import time

_real_fork = os.fork
_marker = os.environ.get("FORK_DELAY_MARKER")
_release = os.environ.get("FORK_RELEASE_MARKER")


def _fork():
    time.sleep(2)
    pid = _real_fork()
    if pid and _marker:
        open(_marker, "w").close()
    if pid and _release:
        deadline = time.time() + 60
        while not os.path.exists(_release) and time.time() < deadline:
            time.sleep(0.01)
    return pid


os.fork = _fork
"""

FAKE_TEMPLATE = """
import json
import os
import socket
import sys
import time

control = socket.socket(fileno=int(sys.argv[1]))
ready = {"event": "ready", "pid": os.getpid(), "threads": 1, "sockets": 0}
control.sendall(json.dumps(ready).encode() + b"\\n")
if sys.argv[2] != "quiet":
    control.sendall(b"x" * 200000 if sys.argv[2] == "long" else b"not json")
    control.sendall(b"\\n")
time.sleep(3600)
"""

READY_TEMPLATE = """
import json
import os
import socket
import sys
import time

control = socket.socket(fileno=int(sys.argv[1]))
ready = {"event": "ready", "pid": os.getpid(), "threads": 1, "sockets": 0}
if sys.argv[2] != "absent":
    ready["excludedLoaded"] = json.loads(sys.argv[2])
control.sendall(json.dumps(ready).encode() + b"\\n")
time.sleep(3600)
"""

FORK_ENV = {"UIPATH_SERVER_WORKER_MODEL": "fork"}


class LogCapture:
    def __init__(self) -> None:
        self.records: list[logging.LogRecord] = []

    @contextlib.contextmanager
    def at_level(self, level: int, logger: str) -> Iterator[None]:
        records = self.records

        class Collect(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        target = logging.getLogger(logger)
        handler = Collect(level)
        previous = target.level
        target.addHandler(handler)
        target.setLevel(level)
        try:
            yield
        finally:
            target.removeHandler(handler)
            target.setLevel(previous)


@pytest.fixture
def logs() -> LogCapture:
    return LogCapture()


class RecordingHub(OutputHub):
    def __init__(self, emit: Callable[[str], None]) -> None:
        super().__init__(emit)
        self.forgotten: list[Worker] = []

    def forget(self, worker: Worker) -> None:
        self.forgotten.append(worker)
        super().forget(worker)

    @property
    def expected_ids(self) -> list[str]:
        return list(self._expected)


class Spawns:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str] | None, tuple[int, ...]]] = []
        self.trees: list[SpawnedTree] = []


@pytest.fixture
def emitted() -> list[str]:
    return []


@pytest.fixture
async def hub(emitted: list[str]) -> AsyncIterator[RecordingHub]:
    hub = RecordingHub(emitted.append)
    yield hub
    await hub.aclose()


@pytest.fixture
def spawns(monkeypatch: pytest.MonkeyPatch) -> Any:
    spawns = Spawns()

    async def recording_spawn(
        command: list[str],
        env: dict[str, str] | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> SpawnedTree:
        spawns.calls.append((command, env, pass_fds))
        tree = await spawn_tree(command, env, pass_fds)
        spawns.trees.append(tree)
        return tree

    monkeypatch.setattr(_fork, "spawn_tree", recording_spawn)
    yield spawns
    for tree in spawns.trees:
        tree.kill()
        tree.close()


@pytest.fixture
async def workers() -> AsyncIterator[list[Worker]]:
    created: list[Worker] = []
    yield created
    for worker in created:
        await detach(worker)
        worker.tree.kill()
        await worker.tree.wait(10)
        worker.tree.close()
        remove_stale_pipe(worker.pipe_name)


@pytest.fixture
async def factory(hub: RecordingHub, spawns: Spawns) -> AsyncIterator[ForkFactory]:
    factory = ForkFactory(hub)
    yield factory
    await factory.aclose()


@pytest.fixture
def short_close_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_fork, "_CLOSE_GRACE_SECONDS", 0.3)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def shared_factory() -> AsyncIterator[ForkFactory]:
    hub = OutputHub(lambda line: None)
    factory = ForkFactory(hub)
    await factory.start()
    yield factory
    await factory.aclose()
    await hub.aclose()


@pytest_asyncio.fixture(loop_scope="module")
async def shared_workers() -> AsyncIterator[list[Worker]]:
    created: list[Worker] = []
    yield created
    for worker in created:
        await detach(worker)
        worker.tree.kill()
        await worker.tree.wait(10)
        worker.tree.close()
        remove_stale_pipe(worker.pipe_name)


on_the_shared_template = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture
def preload_in_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    def install(module_name: str, source: str) -> None:
        directory = tmp_path / "mods"
        directory.mkdir(exist_ok=True)
        write_module(directory, module_name, source)
        fake_distribution(
            directory,
            "uipath.preload",
            f"{module_name}_loader",
            names_returning(module_name),
        )
        monkeypatch.setenv("PYTHONPATH", python_path_with(directory))

    return install


async def new_worker(factory: ForkFactory, workers: list[Worker]) -> Worker:
    worker = await factory.create()
    workers.append(worker)
    return worker


async def start_unix_process() -> subprocess.Popen[bytes]:
    return subprocess.Popen(["sleep", "60"], start_new_session=True)


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_a_forked_worker_serves_and_is_single_use(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)

    assert await worker.proxy.Register() is True
    assert shared_factory.reusable is False
    assert shared_factory.model == "fork"
    assert worker.single_use is True
    assert worker.label == f"worker {worker.worker_id}"
    assert group_of(worker.tree.pid) == worker.tree.pid


@linux_only
@pytest.mark.timeout(120)
async def test_retirement_closes_a_forked_workers_output_even_when_a_helper_keeps_it(
    factory: ForkFactory,
    hub: RecordingHub,
    workers: list[Worker],
    emitted: list[str],
    tmp_path: Path,
) -> None:
    await factory.start()
    background = set(hub._tasks)
    worker = await new_worker(factory, workers)
    project = make_project(tmp_path / "output")
    marker = project / "helper.pid"
    try:
        result = await worker.proxy.RunJob(
            run_request(project, job_key(265), "hold_output", stream=False)
        )
        assert result.reason == "completed"
        await detach(worker)
        assert await worker.tree.wait(10) == 0
        await read_output_to_end(worker.tree)
        worker.tree.close()

        await until(lambda: hub._tasks <= background, 5)
        await until(lambda: any("last worker line" in line for line in emitted), 5)
        assert pid_alive(int(marker.read_text()))
    finally:
        if marker.exists():
            with contextlib.suppress(ProcessLookupError):
                end_process(int(marker.read_text()))


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_a_forked_worker_flushes_its_buffered_log_on_exit(
    shared_factory: ForkFactory, shared_workers: list[Worker], tmp_path: Path
) -> None:
    worker = await new_worker(shared_factory, shared_workers)
    project = make_project(tmp_path / "logging")
    result = await worker.proxy.RunJob(
        run_request(project, job_key(266), "buffered", stream=False)
    )
    assert result.reason == "completed"
    await detach(worker)
    assert await worker.tree.wait(10) == 0
    assert (project / "buffered.log").read_text().strip() == "flushed on worker exit"


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_kill_ends_a_forked_worker_and_its_exit_is_seen(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)

    worker.tree.kill()

    assert await worker.tree.wait(10) == 137
    assert worker.tree.alive() is False
    assert await gone(worker.tree.pid, 10)


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_a_forked_workers_pids_hold_the_worker(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)
    forget_process_scan()

    assert worker.tree.pids() == [worker.tree.pid]


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_a_forked_worker_is_listed_when_the_kept_scan_predates_it(
    shared_factory: ForkFactory,
    shared_workers: list[Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_process_tree, "_monotonic", ScanClock())
    forget_process_scan()
    process_group_members(os.getpid())

    worker = await new_worker(shared_factory, shared_workers)

    assert worker.tree.pids() == [worker.tree.pid]


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_a_forked_workers_pids_are_empty_after_it_exited(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)

    worker.tree.kill()
    assert await worker.tree.wait(10) == 137
    forget_process_scan()

    assert worker.tree.pids() == []


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_wait_returns_when_the_worker_exits_while_the_template_runs(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)
    started = time.monotonic()

    worker.tree.kill()
    code = await worker.tree.wait(10)

    assert code == 137
    assert time.monotonic() - started < 5


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_wait_gives_up_while_the_worker_runs(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)

    assert await worker.tree.wait(0.2) is None
    assert worker.tree.alive() is True


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_kill_leaves_a_recycled_pid_alone(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)
    await detach(worker)
    assert await worker.tree.wait(30) is not None
    unrelated = await start_unix_process()
    try:
        worker.tree.pid = unrelated.pid

        worker.tree.kill()
        worker.tree.close()
        await asyncio.sleep(0.3)

        assert unrelated.poll() is None
        assert pid_alive(unrelated.pid)
    finally:
        unrelated.kill()
        unrelated.wait()


@linux_only
@on_the_shared_template
@pytest.mark.timeout(120)
async def test_kill_leaves_a_process_with_other_start_ticks_alone(
    shared_factory: ForkFactory, shared_workers: list[Worker]
) -> None:
    worker = await new_worker(shared_factory, shared_workers)
    real_pid = worker.tree.pid
    unrelated = await start_unix_process()
    try:
        worker.tree.pid = unrelated.pid

        worker.tree.kill()
        await asyncio.sleep(0.3)

        assert unrelated.poll() is None
        worker.tree.pid = real_pid
        assert worker.tree.alive() is True
    finally:
        unrelated.kill()
        unrelated.wait()


def test_start_ticks_are_read_after_the_last_parenthesis() -> None:
    stat = "7 (we ) ird) S " + " ".join(str(field) for field in range(4, 40))

    assert parse_start_ticks(stat) == 22


@linux_only
@pytest.mark.timeout(120)
async def test_template_must_be_able_to_reap_workers(
    factory: ForkFactory, preload_in_template: Any
) -> None:
    preload_in_template(
        "fork_child_signal",
        "import signal\nsignal.signal(signal.SIGCHLD, signal.SIG_IGN)",
    )
    with pytest.raises(TemplateNotForkSafe, match="SIGCHLD"):
        await factory.start()


@linux_only
@pytest.mark.timeout(120)
async def test_worker_exit_does_not_run_template_cleanup(
    tmp_path: Path, factory: ForkFactory, preload_in_template: Any
) -> None:
    marker = tmp_path / "cleanup"
    preload_in_template(
        "fork_exit_handler",
        f"import atexit\nfrom pathlib import Path\natexit.register(Path({str(marker)!r}).touch)\n",
    )
    await factory.start()
    worker = await factory.create()
    await detach(worker)
    assert await worker.tree.wait(10) == 0
    assert not marker.exists()
    await factory.aclose()
    assert marker.exists()


@linux_only
@pytest.mark.timeout(120)
async def test_an_unsafe_preload_is_refused(
    factory: ForkFactory, spawns: Spawns, preload_in_template: Any
) -> None:
    preload_in_template("fork_thread_module", THREAD_MODULE)

    with pytest.raises(TemplateNotForkSafe, match="2 threads") as refused:
        await factory.start()

    assert "0 open sockets" in str(refused.value)
    assert await spawns.trees[0].wait(30) is not None
    assert await gone(spawns.trees[0].pid, 30)


@linux_only
@pytest.mark.timeout(120)
async def test_a_ready_template_that_loaded_an_excluded_module_is_refused(
    factory: ForkFactory,
    spawns: Spawns,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_command(*args: str, **kwargs: Any) -> tuple[list[str], None]:
        fd = args[args.index("--control-fd") + 1]
        return [sys.executable, "-c", READY_TEMPLATE, fd, '["pkg_b", "pkg_a"]'], None

    monkeypatch.setattr(_fork, "server_command", fake_command)

    with pytest.raises(TemplateNotForkSafe, match="pkg_b, pkg_a"):
        await factory.start()

    assert await spawns.trees[0].wait(30) is not None
    assert await gone(spawns.trees[0].pid, 30)


@linux_only
@pytest.mark.timeout(120)
@pytest.mark.parametrize("excluded", ["[]", "absent"])
async def test_a_ready_template_with_no_excluded_module_loaded_is_accepted(
    excluded: str,
    factory: ForkFactory,
    spawns: Spawns,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_command(*args: str, **kwargs: Any) -> tuple[list[str], None]:
        fd = args[args.index("--control-fd") + 1]
        return [sys.executable, "-c", READY_TEMPLATE, fd, excluded], None

    monkeypatch.setattr(_fork, "server_command", fake_command)

    await factory.start()

    assert factory.template_pid == spawns.trees[0].pid


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_that_loaded_an_excluded_module_falls_back_to_spares(
    hub: OutputHub,
    spawns: Spawns,
    tmp_path: Path,
    preload_in_template: Any,
    monkeypatch: pytest.MonkeyPatch,
    logs: LogCapture,
) -> None:
    preload_in_template("fork_includes_excluded", "import fork_excluded_dep\n")
    write_module(tmp_path / "mods", "fork_excluded_dep", "")
    monkeypatch.setenv("UIPATH_SERVER_NOT_FORK_SAFE_MODULES", "fork_excluded_dep")
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)

    with logs.at_level(logging.WARNING, logger=_app.__name__):
        await pool.start()
    try:
        assert pool.model == "spawn"
        assert await gone(spawns.trees[0].pid, 30)
    finally:
        await pool.aclose()

    warnings = [r.getMessage() for r in logs.records if r.levelno == logging.WARNING]
    assert any("fork_excluded_dep" in message for message in warnings)
    assert any("using spare workers" in message for message in warnings)


@linux_only
@pytest.mark.timeout(120)
@pytest.mark.parametrize(
    "inherited,expected", [(None, "1"), ("4", "4")], ids=["unset", "set"]
)
async def test_the_template_starts_with_one_blas_thread_unless_told_otherwise(
    inherited: str | None,
    expected: str,
    factory: ForkFactory,
    spawns: Spawns,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_command(*args: str, **kwargs: Any) -> tuple[list[str], None]:
        fd = args[args.index("--control-fd") + 1]
        return [sys.executable, "-c", FAKE_TEMPLATE, fd, "quiet"], None

    monkeypatch.setattr(_fork, "server_command", fake_command)
    if inherited is None:
        monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    else:
        monkeypatch.setenv("OPENBLAS_NUM_THREADS", inherited)

    await factory.start()

    env = spawns.calls[0][1]
    assert env is not None
    assert env["OPENBLAS_NUM_THREADS"] == expected
    assert len(spawns.calls[0][2]) == 1


def template_command_with_real_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    def fake_command(
        *args: str, **kwargs: Any
    ) -> tuple[list[str], dict[str, str] | None]:
        _, env = server_command(*args, **kwargs)
        fd = args[args.index("--control-fd") + 1]
        return [sys.executable, "-c", FAKE_TEMPLATE, fd, "quiet"], env

    monkeypatch.setattr(_fork, "server_command", fake_command)


@linux_only
@pytest.mark.timeout(120)
async def test_the_template_is_started_with_the_worker_environment(
    hub: RecordingHub,
    spawns: Spawns,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template_command_with_real_environment(monkeypatch)
    factory = ForkFactory(
        hub, {"UIPATH_TEST_WORKER_ONLY": "1", "PYTHONIOENCODING": "cp1252"}
    )
    try:
        await factory.start()

        env = spawns.calls[0][1]
        assert env is not None
        assert env["UIPATH_TEST_WORKER_ONLY"] == "1"
        assert env["PYTHONIOENCODING"] == "utf-8"
    finally:
        await factory.aclose()


@linux_only
@pytest.mark.timeout(120)
async def test_a_worker_only_blas_setting_wins_over_the_default(
    hub: RecordingHub,
    spawns: Spawns,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template_command_with_real_environment(monkeypatch)
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    factory = ForkFactory(hub, {"OPENBLAS_NUM_THREADS": "3"})
    try:
        await factory.start()

        env = spawns.calls[0][1]
        assert env is not None
        assert env["OPENBLAS_NUM_THREADS"] == "3"
    finally:
        await factory.aclose()


@linux_only
@pytest.mark.timeout(120)
async def test_a_ready_template_is_logged_with_its_pid(
    factory: ForkFactory, logs: LogCapture
) -> None:
    with logs.at_level(logging.INFO, logger=_fork.__name__):
        await factory.start()

    messages = [
        record.getMessage()
        for record in logs.records
        if record.levelno == logging.INFO and record.name == _fork.__name__
    ]
    assert any(
        message.startswith(f"fork template ready: pid={factory.template_pid}")
        for message in messages
    ), messages


@linux_only
@pytest.mark.timeout(120)
async def test_template_lost_before_output_verification_is_retried(
    factory: ForkFactory, workers: list[Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    await factory.start()
    original = factory._control
    assert original is not None
    from uipath._cli._supervisor._peer_credentials import peer_pid

    def lose_first_template(writer: asyncio.StreamWriter) -> int | None:
        if not original.gone:
            original.terminate()
            return None
        return peer_pid(writer)

    monkeypatch.setattr(_output, "peer_pid", lose_first_template)
    worker = await new_worker(factory, workers)
    assert factory.template_pid != original.process.pid
    assert await worker.proxy.Register() is True


@linux_only
@pytest.mark.timeout(120)
async def test_template_lost_during_registration_is_retried(
    factory: ForkFactory, workers: list[Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    await factory.start()
    original = factory._control
    assert original is not None

    async def lose_first_template(worker: Worker) -> None:
        if not original.gone:
            # Output has been verified, but the worker still watches its parent.
            original.terminate()
            await until(lambda: not worker.tree.alive(), 10)
        await attach(worker)

    monkeypatch.setattr(_fork, "attach", lose_first_template)
    worker = await new_worker(factory, workers)
    assert factory.template_pid != original.process.pid
    assert await worker.proxy.Register() is True


@linux_only
@pytest.mark.timeout(120)
async def test_unverified_output_fails_within_the_fork_deadline_and_leaves_no_worker(
    factory: ForkFactory,
    hub: RecordingHub,
    workers: list[Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await factory.start()
    template = factory.template_pid
    with monkeypatch.context() as patch:
        patch.setattr(_output, "peer_pid", lambda writer: None)
        patch.setattr(_fork, "FORK_TIMEOUT_SECONDS", 1.0)
        with pytest.raises(WorkerUnavailable, match="verify"):
            await asyncio.wait_for(factory.create(), 5)

    assert hub.expected_ids == []
    await until(lambda: children_of(template) == [], 10)
    worker = await new_worker(factory, workers)
    assert factory.template_pid == template
    assert await worker.proxy.Register() is True


@linux_only
@pytest.mark.timeout(120)
async def test_the_templates_own_output_is_labelled(
    factory: ForkFactory, emitted: list[str]
) -> None:
    await factory.start()

    await until(lambda: any(line.startswith("[fork template] ") for line in emitted))
    assert any(line.startswith("[fork template] ") for line in emitted), emitted


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_that_died_is_restarted_for_the_next_worker(
    factory: ForkFactory, workers: list[Worker], spawns: Spawns
) -> None:
    await factory.start()
    first_template = factory.template_pid
    end_process(first_template)

    worker = await new_worker(factory, workers)

    assert await worker.proxy.Register() is True
    assert factory.template_pid != first_template
    assert len(spawns.calls) == 2


@linux_only
@pytest.mark.timeout(120)
async def test_concurrent_creates_share_one_restart(
    factory: ForkFactory, workers: list[Worker], spawns: Spawns
) -> None:
    await factory.start()
    end_process(factory.template_pid)

    created = await asyncio.gather(factory.create(), factory.create())
    workers.extend(created)

    assert len(spawns.calls) == 2
    assert created[0].tree.pid != created[1].tree.pid
    for worker in created:
        assert await worker.proxy.Register() is True


@linux_only
@pytest.mark.timeout(120)
async def test_the_template_control_descriptor_is_private_during_preload(
    tmp_path: Path, factory: ForkFactory, preload_in_template: Any
) -> None:
    marker = tmp_path / "inheritable"
    preload_in_template(
        "fork_descriptor",
        f"""
import os
import sys
from pathlib import Path

fd = int(sys.argv[sys.argv.index("--control-fd") + 1])
Path({str(marker)!r}).write_text(str(os.get_inheritable(fd)))
""",
    )
    await factory.start()
    assert marker.read_text() == "False"


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_blocked_in_preload_ends_with_the_supervisor(
    tmp_path: Path, preload_in_template: Any
) -> None:
    marker = tmp_path / "template.pid"
    preload_in_template(
        "fork_wait_in_preload",
        f"""
import os
import sys
import time
from pathlib import Path

if "--fork-template" in sys.argv:
    Path({str(marker)!r}).write_text(str(os.getpid()))
    time.sleep(120)
""",
    )
    pipe = unique_pipe("template-preload")
    command, env = server_command(
        "--supervisor",
        "--ipc-pipe",
        pipe,
        "--spares",
        "0",
        extra_environment={"UIPATH_SERVER_WORKER_MODEL": "fork"},
    )
    supervisor = subprocess.Popen(command, env=env)
    template = None
    try:
        template = await read_pid(marker, timeout=60)
        supervisor.kill()
        supervisor.wait(10)
        assert await gone(template, 5)
    finally:
        supervisor.kill()
        supervisor.wait(10)
        if template is not None and pid_alive(template):
            with contextlib.suppress(ProcessLookupError):
                end_process(template)
        remove_stale_pipe(pipe)


@linux_only
@pytest.mark.timeout(120)
async def test_a_worker_exit_is_seen_even_if_the_template_socket_is_held_open(
    factory: ForkFactory, workers: list[Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Keep a duplicate of the template end, just like a helper that outlives it.
    with contextlib.ExitStack() as copies:

        async def hold_socket(
            command: list[str], env: dict[str, str] | None, pass_fds: tuple[int, ...]
        ) -> SpawnedTree:
            copies.callback(os.close, os.dup(pass_fds[0]))
            return await spawn_tree(command, env, pass_fds)

        monkeypatch.setattr(_fork, "spawn_tree", hold_socket)
        await factory.start()
        worker = await new_worker(factory, workers)
        pid = factory.template_pid
        end_process(pid)
        assert await gone(pid, 10)
        worker.tree.kill()
        assert await worker.tree.wait(5) == 1
        assert not worker.tree.alive()


@linux_only
@pytest.mark.timeout(120)
async def test_a_worker_survives_its_template_and_its_exit_is_still_seen(
    factory: ForkFactory, workers: list[Worker]
) -> None:
    await factory.start()
    worker = await new_worker(factory, workers)
    factory_template = factory.template_pid
    end_process(factory_template)
    assert await gone(factory_template, 10)
    await asyncio.sleep(0.3)

    assert worker.tree.alive() is True
    assert await worker.proxy.Register() is True

    await detach(worker)

    assert await worker.tree.wait(30) == 1
    assert worker.tree.alive() is False


@linux_only
@pytest.mark.timeout(120)
async def test_template_stops_its_worker_when_pidfds_are_unavailable(
    factory: ForkFactory, workers: list[Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    await factory.start()
    worker = await new_worker(factory, workers)

    def unavailable(pid: int) -> int:
        raise OSError("no pidfds")

    monkeypatch.setattr(os, "pidfd_open", unavailable, raising=False)
    worker.tree.kill()
    assert await worker.tree.wait(10) is not None
    assert await gone(worker.tree.pid, 10)


@linux_only
@pytest.mark.timeout(120)
async def test_a_worker_whose_template_is_gone_can_still_be_killed(
    factory: ForkFactory, workers: list[Worker]
) -> None:
    await factory.start()
    worker = await new_worker(factory, workers)
    end_process(factory.template_pid)
    await settle()

    worker.tree.kill()

    assert await worker.tree.wait(30) == 1
    assert await gone(worker.tree.pid, 10)


@linux_only
@pytest.mark.timeout(120)
async def test_a_transient_first_fork_failure_does_not_abort_warmup(
    hub: RecordingHub, preload_in_template: Any
) -> None:
    preload_in_template("fork_fail_one", FAIL_ONE_FORK_MODULE)
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "fork", 1), hub)
    try:
        await pool.start()
        assert pool.model == "fork"
        assert pool.ready_count == 1
        assert len(hub.forgotten) == 1
    finally:
        await pool.aclose()


@linux_only
@pytest.mark.timeout(120)
async def test_a_fork_that_fails_is_reported_as_unavailable(
    factory: ForkFactory,
    workers: list[Worker],
    hub: RecordingHub,
    preload_in_template: Any,
) -> None:
    preload_in_template("fork_fail_one", FAIL_ONE_FORK_MODULE)
    await factory.start()

    with pytest.raises(WorkerUnavailable, match="Resource temporarily unavailable"):
        await factory.create()
    worker = await new_worker(factory, workers)

    assert len(hub.forgotten) == 1
    assert await worker.proxy.Register() is True


@linux_only
@pytest.mark.timeout(120)
async def test_a_fork_the_template_never_answers_is_unavailable_not_gone(
    factory: ForkFactory,
    hub: RecordingHub,
    spawns: Spawns,
    preload_in_template: Any,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preload_in_template("fork_block", BLOCK_FORK_MODULE)
    monkeypatch.setattr(_fork, "FORK_TIMEOUT_SECONDS", 0.5)
    await factory.start()

    with pytest.raises(WorkerUnavailable):
        await factory.create()

    assert len(spawns.calls) == 1
    assert len(hub.forgotten) == 1


@linux_only
@pytest.mark.timeout(120)
async def test_a_fork_request_that_cannot_be_sent_is_unavailable_within_the_deadline(
    factory: ForkFactory,
    hub: RecordingHub,
    spawns: Spawns,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_command(*args: str, **kwargs: Any) -> tuple[list[str], None]:
        fd = args[args.index("--control-fd") + 1]
        return [sys.executable, "-c", READY_TEMPLATE, fd, "[]"], None

    async def never_sent(self: Any, request: dict[str, Any]) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(_fork, "server_command", fake_command)
    monkeypatch.setattr(_fork, "FORK_TIMEOUT_SECONDS", 0.5)
    await factory.start()
    control = factory._control
    assert control is not None
    monkeypatch.setattr(_fork._Control, "send", never_sent)

    with pytest.raises(WorkerUnavailable, match="did not answer"):
        await asyncio.wait_for(factory.create(), 10)

    assert control.pending == {}
    assert control.gone is True
    assert len(hub.forgotten) == 1
    assert hub.expected_ids == []
    assert await gone(spawns.trees[0].pid, 30)


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_that_does_not_answer_a_fork_is_ended_and_replaced_by_the_next_create(
    factory: ForkFactory,
    spawns: Spawns,
    preload_in_template: Any,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preload_in_template("fork_block", BLOCK_FORK_MODULE)
    monkeypatch.setattr(_fork, "FORK_TIMEOUT_SECONDS", 0.5)
    await factory.start()
    first = spawns.trees[0]

    with pytest.raises(WorkerUnavailable):
        await factory.create()
    assert await first.wait(30) is not None
    assert len(spawns.calls) == 1

    with pytest.raises(WorkerUnavailable):
        await factory.create()

    assert len(spawns.calls) == 2
    assert factory.template_pid == spawns.trees[1].pid


@linux_only
@pytest.mark.timeout(120)
async def test_start_ends_the_template_when_it_is_cancelled(
    factory: ForkFactory, spawns: Spawns
) -> None:
    task = asyncio.ensure_future(factory.start())
    await until(lambda: bool(spawns.trees))
    pid = spawns.trees[0].pid

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await spawns.trees[0].wait(30) is not None
    assert await gone(pid, 30)


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_that_never_reports_is_gone_and_is_ended(
    factory: ForkFactory,
    spawns: Spawns,
    preload_in_template: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preload_in_template("fork_hang", HANG_MODULE)
    monkeypatch.setattr(_fork, "TEMPLATE_START_TIMEOUT_SECONDS", 1.0)

    with pytest.raises(TemplateGone):
        await factory.start()

    assert await gone(spawns.trees[0].pid, 30)


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_that_cannot_be_started_is_gone_with_its_cause(
    factory: ForkFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing_spawn(*args: Any, **kwargs: Any) -> SpawnedTree:
        raise OSError("no such interpreter")

    monkeypatch.setattr(_fork, "spawn_tree", failing_spawn)

    with pytest.raises(TemplateGone) as gone_error:
        await factory.start()

    assert isinstance(gone_error.value.__cause__, OSError)


@linux_only
@pytest.mark.timeout(120)
@pytest.mark.parametrize("kind", ["garbage", "long"])
async def test_an_unreadable_event_is_treated_as_the_template_being_gone(
    kind: str,
    factory: ForkFactory,
    spawns: Spawns,
    short_close_grace: None,
    monkeypatch: pytest.MonkeyPatch,
    logs: LogCapture,
) -> None:
    def fake_command(*args: str, **kwargs: Any) -> tuple[list[str], None]:
        fd = args[args.index("--control-fd") + 1]
        return [sys.executable, "-c", FAKE_TEMPLATE, fd, kind], None

    monkeypatch.setattr(_fork, "server_command", fake_command)
    with logs.at_level(logging.WARNING, logger=_fork.__name__):
        await factory.start()
        with pytest.raises(TemplateGone):
            await factory.create()

    assert len(spawns.calls) == 2
    assert any(record.levelno == logging.WARNING for record in logs.records)


@linux_only
@pytest.mark.timeout(120)
async def test_aclose_is_idempotent_and_ends_the_template(
    factory: ForkFactory, spawns: Spawns
) -> None:
    await factory.start()
    pid = factory.template_pid

    await factory.aclose()
    await factory.aclose()

    assert await gone(pid, 30)


def posix_socket_of(pipe_name: str) -> str:
    from uipath_ipc import NamedPipeClientTransport

    address = NamedPipeClientTransport(pipe_name)._posix_address
    assert isinstance(address, str)
    return address


def children_of(pid: int) -> list[int]:
    text = Path(f"/proc/{pid}/task/{pid}/children").read_text()
    return [int(child) for child in text.split()]


async def until_spawned(spawns: Spawns, count: int) -> None:
    await until(
        lambda: len(spawns.trees) >= count,
        message=f"fewer than {count} templates were started",
    )


@linux_only
@pytest.mark.timeout(120)
async def test_a_create_waiting_for_its_fork_when_the_factory_closes_ends_with_template_gone(
    factory: ForkFactory,
    spawns: Spawns,
    preload_in_template: Any,
    short_close_grace: None,
    logs: LogCapture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = tmp_path / "fork-entered"
    monkeypatch.setenv("FORK_ENTERED_MARKER", str(entered))
    preload_in_template("fork_block", BLOCK_FORK_MODULE)
    with logs.at_level(logging.INFO, logger=_fork.__name__):
        await factory.start()
        pid = factory.template_pid
        creating = asyncio.ensure_future(factory.create())
        await until(entered.exists, 30, "the template never entered the fork")

        await factory.aclose()
        with pytest.raises(TemplateGone):
            await asyncio.wait_for(creating, 60)

    ready = [r for r in logs.records if "fork template ready" in r.getMessage()]
    assert len(ready) == 1
    assert len(spawns.calls) == 1
    assert await gone(pid, 30)


@linux_only
@pytest.mark.timeout(120)
async def test_a_create_waiting_for_a_restart_when_the_factory_closes_ends_with_template_gone(
    factory: ForkFactory, spawns: Spawns
) -> None:
    await factory.start()
    end_process(factory.template_pid)
    creating = asyncio.ensure_future(factory.create())
    await until_spawned(spawns, 2)

    await factory.aclose()
    with pytest.raises(TemplateGone):
        await asyncio.wait_for(creating, 60)

    assert creating.cancelled() is False
    assert await gone(spawns.trees[1].pid, 30)


@linux_only
@pytest.mark.timeout(120)
async def test_a_create_cancelled_as_the_factory_closes_stays_cancelled(
    factory: ForkFactory, spawns: Spawns
) -> None:
    await factory.start()
    end_process(factory.template_pid)
    creating = asyncio.ensure_future(factory.create())
    await until_spawned(spawns, 2)
    restarting = factory._restarting
    assert restarting is not None
    restarting.add_done_callback(lambda _: creating.cancel())

    await factory.aclose()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(creating, 60)

    assert creating.cancelled() is True
    assert await gone(spawns.trees[1].pid, 30)


@linux_only
@pytest.mark.timeout(120)
async def test_a_cancelled_create_stays_cancelled_while_a_restart_runs(
    factory: ForkFactory, workers: list[Worker], spawns: Spawns
) -> None:
    await factory.start()
    end_process(factory.template_pid)
    creating = asyncio.ensure_future(factory.create())
    await until_spawned(spawns, 2)

    creating.cancel()
    with pytest.raises(asyncio.CancelledError):
        await creating

    assert creating.cancelled() is True
    worker = await new_worker(factory, workers)
    assert await worker.proxy.Register() is True
    assert len(spawns.calls) == 2


@linux_only
@pytest.mark.timeout(120)
async def test_a_start_that_finishes_after_close_leaves_no_template(
    factory: ForkFactory, spawns: Spawns
) -> None:
    starting = asyncio.ensure_future(factory.start())
    await until_spawned(spawns, 1)

    await factory.aclose()
    with pytest.raises(TemplateGone):
        await asyncio.wait_for(starting, 60)

    assert spawns.trees[0].alive() is False
    assert await gone(spawns.trees[0].pid, 30)
    with pytest.raises(TemplateGone):
        _ = factory.template_pid


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_that_dies_while_a_create_waits_is_restarted_for_it(
    factory: ForkFactory,
    workers: list[Worker],
    spawns: Spawns,
    preload_in_template: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = tmp_path / "fork-entered"
    monkeypatch.setenv("FORK_BLOCK_MARKER", str(tmp_path / "blocked-once"))
    monkeypatch.setenv("FORK_ENTERED_MARKER", str(entered))
    preload_in_template("fork_block_first", BLOCK_FIRST_FORK_MODULE)
    await factory.start()
    first_template = factory.template_pid
    creating = asyncio.ensure_future(factory.create())
    await until(entered.exists, 30, "the template never entered the fork")
    assert creating.done() is False

    end_process(first_template)
    worker = await asyncio.wait_for(creating, 90)
    workers.append(worker)

    assert await worker.proxy.Register() is True
    assert factory.template_pid != first_template
    assert len(spawns.calls) == 2


@linux_only
@pytest.mark.timeout(120)
async def test_a_create_cancelled_while_it_waits_gets_its_late_worker_ended(
    factory: ForkFactory,
    hub: RecordingHub,
    preload_in_template: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forked = tmp_path / "forked"
    released = tmp_path / "released"
    monkeypatch.setenv("FORK_DELAY_MARKER", str(forked))
    monkeypatch.setenv("FORK_RELEASE_MARKER", str(released))
    preload_in_template("fork_delay", DELAY_FORK_MODULE)
    await factory.start()
    template = factory.template_pid
    creating = asyncio.ensure_future(factory.create())
    await until(lambda: bool(hub.expected_ids))
    await settle()

    creating.cancel()
    with pytest.raises(asyncio.CancelledError):
        await creating
    await until(forked.exists, 30, "the delayed fork never happened")
    pipe_name = hub.forgotten[0].pipe_name
    socket_file = posix_socket_of(pipe_name)
    await until(
        lambda: os.path.exists(socket_file), 60, "the late worker never bound its pipe"
    )
    released.write_text("")
    await until(lambda: children_of(template) == [], 30, "the late worker lives")

    assert len(hub.forgotten) == 1
    assert hub.expected_ids == []
    assert not os.path.exists(socket_file)


@linux_only
@pytest.mark.timeout(120)
async def test_a_fork_not_answered_in_time_ends_the_template_so_no_late_worker_appears(
    factory: ForkFactory,
    hub: RecordingHub,
    preload_in_template: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preload_in_template("fork_delay", DELAY_FORK_MODULE)
    monkeypatch.setattr(_fork, "FORK_TIMEOUT_SECONDS", 0.5)
    await factory.start()
    template = factory.template_pid

    with pytest.raises(WorkerUnavailable):
        await factory.create()

    assert await gone(template, 30)
    assert hub.expected_ids == []


@linux_only
@pytest.mark.timeout(120)
@pytest.mark.parametrize("reaper_first", [False, True])
async def test_kill_ends_the_group_of_a_worker_that_is_a_zombie(
    reaper_first: bool,
) -> None:
    script = (
        "import subprocess, sys; "
        "member = subprocess.Popen(['sleep', '600']); "
        "print(member.pid, flush=True)"
    )
    leader = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, start_new_session=True
    )
    assert leader.stdout is not None
    member = int(leader.stdout.readline())
    leader.stdout.close()
    leader_start = start_ticks_of(leader.pid)
    control = types.SimpleNamespace(gone=True, closed=asyncio.Future())
    tree = ForkedTree(control)  # type: ignore[arg-type]
    try:

        def is_zombie() -> bool:
            stat = read_state_and_start(leader.pid)
            return stat is not None and stat[0] == "Z"

        await until(is_zombie)
        tree.bind(leader.pid, leader_start)
        assert tree.alive() is False

        if reaper_first:
            from uipath._cli._supervisor import _peers

            assert await _peers.reap_adopted(lambda pid: pid != leader.pid) == 1
            assert read_state_and_start(leader.pid) is None
        else:
            tree.kill()
        assert await gone(member, 10)
    finally:
        stat = read_state_and_start(leader.pid)
        if stat is not None and stat[1] == leader_start:
            with contextlib.suppress(ProcessLookupError):
                end_group(leader.pid)
        leader.wait()


async def test_aclose_is_safe_before_start(hub: OutputHub) -> None:
    factory = ForkFactory(hub)

    await factory.aclose()
    await factory.aclose()


class FakeFork:
    model = "fork"
    reusable = False
    start_error: Exception | None = None
    create_error: Exception | None = None
    close_error: Exception | None = None
    first_create_waits_for_close = False

    def __init__(
        self, output: OutputHub, worker_environment: Mapping[str, str] | None = None
    ) -> None:
        self.worker_environment = worker_environment
        self.started = 0
        self.closed = 0
        self.created = 0
        self.close_event = asyncio.Event()

    async def start(self) -> None:
        self.started += 1
        if self.start_error is not None:
            raise self.start_error

    async def create(self) -> Worker:
        self.created += 1
        if self.first_create_waits_for_close and self.created == 1:
            await self.close_event.wait()
            raise TemplateGone("the fork factory is closed")
        await asyncio.sleep(0)
        if self.create_error is not None:
            raise self.create_error
        return Worker(f"f{self.created}", f"pipe-f{self.created}", FakeTree())

    async def aclose(self) -> None:
        self.closed += 1
        self.close_event.set()
        if self.close_error is not None and self.closed == 1:
            raise self.close_error


class FakeSpawn:
    model = "spawn"
    reusable = True

    def __init__(
        self, output: OutputHub, worker_environment: Mapping[str, str] | None = None
    ) -> None:
        self.worker_environment = worker_environment
        self.started = 0
        self.closed = 0
        self.created = 0

    async def start(self) -> None:
        self.started += 1

    async def create(self) -> Worker:
        self.created += 1
        return Worker(f"s{self.created}", f"pipe-s{self.created}", FakeTree())

    async def aclose(self) -> None:
        self.closed += 1


class RecordingConsole:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str) -> None:
        self.warnings.append(message)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Any:
    class Fakes:
        console = RecordingConsole()
        fork: FakeFork
        spawn: FakeSpawn

    def make_fork(
        output: OutputHub, worker_environment: Mapping[str, str] | None = None
    ) -> FakeFork:
        Fakes.fork = FakeFork(output, worker_environment)
        return Fakes.fork

    def make_spawn(
        output: OutputHub, worker_environment: Mapping[str, str] | None = None
    ) -> FakeSpawn:
        Fakes.spawn = FakeSpawn(output, worker_environment)
        return Fakes.spawn

    monkeypatch.setattr(_app, "ForkFactory", make_fork)
    monkeypatch.setattr(_app, "SpawnFactory", make_spawn)
    monkeypatch.setattr(_app, "console", Fakes.console)
    monkeypatch.setattr(FakeFork, "start_error", None)
    monkeypatch.setattr(FakeFork, "create_error", None)
    monkeypatch.setattr(FakeFork, "close_error", None)
    monkeypatch.setattr(FakeFork, "first_create_waits_for_close", False)
    return Fakes


def serving_on(monkeypatch: pytest.MonkeyPatch, linux: bool) -> None:
    monkeypatch.setattr(_app, "fork_supported", lambda: linux)


@pytest.mark.parametrize(
    "linux,model,expected,warned",
    [
        (True, "auto", "fork", False),
        (True, "fork", "fork", False),
        (True, "spawn", "spawn", False),
        (False, "auto", "spawn", False),
        (False, "spawn", "spawn", False),
        (False, "fork", "spawn", True),
    ],
)
async def test_the_worker_model_follows_the_platform_and_the_setting(
    linux: bool,
    model: str,
    expected: str,
    warned: bool,
    fakes: Any,
    hub: OutputHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serving_on(monkeypatch, linux)

    pool = await _app.create_source(SupervisorConfig("p", 4, 0, model, 9), hub)
    await pool.start()
    try:
        assert pool.model == expected
    finally:
        await pool.aclose()

    assert len(fakes.console.warnings) == int(warned)
    if warned:
        assert "Linux" in fakes.console.warnings[0]
        assert "using spare workers" in fakes.console.warnings[0]


async def test_both_factories_get_the_worker_environment(hub: OutputHub) -> None:
    worker_environment = {"UIPATH_TEST_WORKER_ONLY": "1"}

    factory = _app._ForkOrSpawnFactory(hub, worker_environment)

    assert factory._fork._worker_environment is worker_environment
    assert factory._spawn._worker_environment is worker_environment


async def test_the_pool_gives_the_configured_worker_environment_to_its_factories(
    fakes: Any, hub: OutputHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    serving_on(monkeypatch, True)
    config = SupervisorConfig(
        "p", 4, 0, "auto", 9, worker_environment={"UIPATH_TEST_WORKER_ONLY": "1"}
    )

    await _app.create_source(config, hub)

    assert fakes.fork.worker_environment == {"UIPATH_TEST_WORKER_ONLY": "1"}
    assert fakes.spawn.worker_environment == {"UIPATH_TEST_WORKER_ONLY": "1"}


@pytest.mark.parametrize(
    "error",
    [
        TemplateNotForkSafe("the fork template holds 2 threads and 1 open sockets"),
        TemplateGone("the fork template exited"),
    ],
)
async def test_an_unsafe_template_falls_back_to_spares(
    error: Exception,
    fakes: Any,
    hub: OutputHub,
    monkeypatch: pytest.MonkeyPatch,
    logs: LogCapture,
) -> None:
    serving_on(monkeypatch, True)
    monkeypatch.setattr(FakeFork, "start_error", error)
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)

    with logs.at_level(logging.WARNING, logger=_app.__name__):
        await pool.start()
    try:
        assert pool.model == "spawn"
        assert (await pool.acquire()).worker_id == "s1"
    finally:
        await pool.aclose()

    warnings = [r.getMessage() for r in logs.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "using spare workers" in warnings[0]
    assert str(error) in warnings[0]
    assert fakes.fork.closed >= 1
    assert fakes.spawn.closed == 1


async def test_a_persistent_warmup_fork_failure_is_retried_only_once(
    fakes: Any, hub: OutputHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    serving_on(monkeypatch, True)
    monkeypatch.setattr(FakeFork, "create_error", _fork.ForkFailed("no resources"))
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "fork", 1), hub)
    try:
        with pytest.raises(WorkerUnavailable, match="no resources"):
            await pool.start()
        assert fakes.fork.created == 2
    finally:
        await pool.aclose()


async def test_a_template_that_cannot_come_back_switches_to_spares(
    fakes: Any,
    hub: OutputHub,
    monkeypatch: pytest.MonkeyPatch,
    logs: LogCapture,
) -> None:
    serving_on(monkeypatch, True)
    monkeypatch.setattr(FakeFork, "create_error", TemplateGone("cannot restart"))
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)
    assert pool.model == "fork"

    with logs.at_level(logging.WARNING, logger=_app.__name__):
        await pool.start()
        worker = await pool.acquire()
    try:
        assert worker.worker_id == "s1"
        assert pool.model == "spawn"
        assert (await pool.acquire()).worker_id == "s2"
    finally:
        await pool.aclose()

    warnings = [r.getMessage() for r in logs.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "using spare workers" in warnings[0]
    assert "cannot restart" in warnings[0]
    assert fakes.fork.closed >= 1


async def test_concurrent_creates_that_hit_a_gone_template_switch_once(
    fakes: Any,
    hub: OutputHub,
    monkeypatch: pytest.MonkeyPatch,
    logs: LogCapture,
) -> None:
    serving_on(monkeypatch, True)
    monkeypatch.setattr(FakeFork, "create_error", TemplateGone("cannot restart"))
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)

    with logs.at_level(logging.WARNING, logger=_app.__name__):
        await pool.start()
        created = await asyncio.gather(*(pool.acquire() for _ in range(3)))
    try:
        assert len({worker.worker_id for worker in created}) == 3
        assert pool.model == "spawn"
    finally:
        await pool.aclose()

    warnings = [r for r in logs.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1


@linux_only
@pytest.mark.timeout(120)
async def test_a_template_that_never_comes_up_falls_back_to_spares(
    hub: OutputHub,
    spawns: Spawns,
    preload_in_template: Any,
    monkeypatch: pytest.MonkeyPatch,
    logs: LogCapture,
) -> None:
    preload_in_template("fork_hang", TEMPLATE_ONLY_HANG_MODULE)
    monkeypatch.setattr(_fork, "TEMPLATE_START_TIMEOUT_SECONDS", 1.0)
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)

    with logs.at_level(logging.WARNING, logger=_app.__name__):
        await pool.start()
    try:
        assert pool.model == "spawn"
        assert await gone(spawns.trees[0].pid, 30)
    finally:
        await pool.aclose()

    warnings = [r.getMessage() for r in logs.records if r.levelno == logging.WARNING]
    assert any("using spare workers" in message for message in warnings)


async def test_a_create_in_flight_during_the_fallback_still_gets_a_spawned_worker(
    fakes: Any, hub: OutputHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    serving_on(monkeypatch, True)
    monkeypatch.setattr(FakeFork, "first_create_waits_for_close", True)
    monkeypatch.setattr(FakeFork, "create_error", TemplateGone("cannot restart"))
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)

    starting = asyncio.ensure_future(pool.start())
    first = asyncio.ensure_future(pool.acquire())
    await settle()
    second = await pool.acquire()
    try:
        assert (await asyncio.wait_for(first, 10)).worker_id.startswith("s")
        assert second.worker_id.startswith("s")
        assert pool.model == "spawn"
    finally:
        starting.cancel()
        await asyncio.gather(starting, return_exceptions=True)
        await pool.aclose()


async def test_a_failing_close_of_the_fork_factory_does_not_fail_the_create(
    fakes: Any, hub: OutputHub, monkeypatch: pytest.MonkeyPatch, logs: LogCapture
) -> None:
    serving_on(monkeypatch, True)
    monkeypatch.setattr(FakeFork, "create_error", TemplateGone("cannot restart"))
    monkeypatch.setattr(FakeFork, "close_error", RuntimeError("close failed"))
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)

    with logs.at_level(logging.WARNING, logger=_app.__name__):
        await pool.start()
        worker = await pool.acquire()
    try:
        assert worker.worker_id == "s1"
        assert pool.model == "spawn"
    finally:
        await pool.aclose()

    assert any("close failed" in str(r.exc_info) for r in logs.records)


async def test_the_spawn_factory_is_started_once_when_serving_switches_to_it(
    fakes: Any, hub: OutputHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    serving_on(monkeypatch, True)
    monkeypatch.setattr(FakeFork, "create_error", TemplateGone("cannot restart"))
    pool = await _app.create_source(SupervisorConfig("p", 4, 0, "auto", 9), hub)
    await pool.start()
    assert fakes.spawn.started == 1

    created = await asyncio.gather(*(pool.acquire() for _ in range(3)))
    try:
        assert len(created) == 3
        assert fakes.spawn.started == 1
    finally:
        await pool.aclose()


def _forked_tree_of(process: "subprocess.Popen[bytes]") -> ForkedTree:
    control = types.SimpleNamespace(gone=False, closed=asyncio.Future())
    tree = ForkedTree(control)  # type: ignore[arg-type]
    tree.bind(process.pid, start_ticks_of(process.pid))
    return tree


@linux_only
@pytest.mark.timeout(120)
async def test_stale_reaper_scan_leaves_a_live_worker_alone() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True
    )
    try:
        tree = _forked_tree_of(process)
        _fork.clean_up_adopted_worker(tree.pid)
        assert tree.alive()
    finally:
        process.kill()
        process.wait()


@linux_only
@pytest.mark.timeout(120)
async def test_a_worker_ended_from_outside_is_not_alive_before_the_template_reports_it() -> (
    None
):
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True
    )
    try:
        tree = _forked_tree_of(process)
        assert tree.alive()

        process.kill()
        wait_without_yielding(lambda: not pid_alive(process.pid))

        assert tree.alive() is False
    finally:
        process.kill()
        process.wait()


@linux_only
@pytest.mark.timeout(120)
async def test_a_worker_whose_pid_is_gone_is_not_alive_before_the_template_reports_it() -> (
    None
):
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True
    )
    try:
        tree = _forked_tree_of(process)
        process.kill()
        process.wait()

        assert tree.alive() is False
    finally:
        process.kill()
        process.wait()


RENAME_SCRIPT = """
import ctypes
import sys
import time

libc = ctypes.CDLL(None, use_errno=True)
libc.prctl(15, ("ab" + "\\u20ac" * 5).encode(), 0, 0, 0)
print("renamed", flush=True)
time.sleep(600)
"""

INVALID_NAME_SCRIPT = RENAME_SCRIPT.replace(
    '("ab" + "\\u20ac" * 5).encode()', 'b"\\xff\\xfe\\xfdname"'
)


@contextlib.contextmanager
def renamed_process(
    script: str = RENAME_SCRIPT,
) -> Iterator["subprocess.Popen[bytes]"]:
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == b"renamed"
        yield process
    finally:
        process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()


def ticks_from_bytes(pid: int) -> int:
    return parse_start_ticks(Path(f"/proc/{pid}/stat").read_bytes().decode("latin-1"))


@linux_only
@pytest.mark.timeout(120)
def test_a_process_whose_name_is_cut_inside_a_character_is_read() -> None:
    with renamed_process() as process:
        name = Path(f"/proc/{process.pid}/comm").read_bytes().rstrip(b"\n")
        with pytest.raises(UnicodeDecodeError):
            name.decode()

        stat = read_state_and_start(process.pid)

        assert stat is not None
        assert stat[0] in "SR"
        assert stat[1] == ticks_from_bytes(process.pid)


@linux_only
@pytest.mark.timeout(120)
async def test_a_worker_whose_name_is_cut_inside_a_character_is_alive_and_killed() -> (
    None
):
    with renamed_process() as process:
        control = types.SimpleNamespace(gone=False, closed=asyncio.Future())
        tree = ForkedTree(control)  # type: ignore[arg-type]
        tree.bind(process.pid, ticks_from_bytes(process.pid))

        assert tree.alive() is True

        tree.kill()

        assert process.wait(10) == -9


@linux_only
@pytest.mark.timeout(120)
def test_a_process_whose_name_is_not_text_is_a_descendant_with_start_ticks() -> None:
    with renamed_process(INVALID_NAME_SCRIPT) as process:
        assert process.pid in descendants_of(os.getpid())
        assert start_ticks_of(process.pid) > 0


@linux_only
@pytest.mark.timeout(120)
def test_workers_are_listed_despite_a_command_line_that_is_not_text() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)", b"\xff\xfe\xfd"]
    )
    try:
        assert worker_pids_of(process.pid) == []
    finally:
        process.kill()
        process.wait()
