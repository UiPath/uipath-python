import asyncio
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import textwrap
import time
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.cli.utils.supervisor import (
    FakeTree,
    RecordingClient,
    gone,
    job_key,
    make_project,
    pid_alive,
    read_pids,
    run_request,
    settle,
    unique_pipe,
    with_proxy,
)
from uipath._cli._supervisor import _output
from uipath._cli._supervisor._output import OutputHub
from uipath._cli._supervisor._pool import Worker
from uipath._cli._supervisor._process_tree import remove_stale_pipe, server_command
from uipath._cli._supervisor._template import (
    NOT_FORK_SAFE_ENV,
    NOT_FORK_SAFE_GROUP,
    not_fork_safe_modules,
    reseed_after_fork,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="the fork template runs on Linux only"
)

THREAD_MODULE = """
import threading
import time

threading.Thread(target=time.sleep, args=(3600,), daemon=True).start()
"""

FAIL_ONE_FORK_MODULE = """
import os

_real_fork = os.fork
_failed = []


def _fork():
    if not _failed:
        _failed.append(True)
        raise OSError(11, "Resource temporarily unavailable")
    return _real_fork()


os.fork = _fork
"""


def end_group(pid: int) -> None:
    if sys.platform == "win32":
        raise RuntimeError("process groups are a Linux matter here")
    os.killpg(pid, signal.SIGKILL)


def end_process(pid: int) -> None:
    if sys.platform == "win32":
        raise RuntimeError("signals are a Linux matter here")
    os.kill(pid, signal.SIGKILL)


def group_of(pid: int) -> int:
    if sys.platform == "win32":
        raise RuntimeError("process groups are a Linux matter here")
    return os.getpgid(pid)


async def connect(path: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    if sys.platform == "win32":
        raise RuntimeError("Unix sockets are a Linux matter here")
    return await asyncio.open_unix_connection(path)


def write_module(directory: Path, name: str, source: str) -> None:
    (directory / f"{name}.py").write_text(textwrap.dedent(source))


def fake_distribution(
    directory: Path, group: str, name: str, module_source: str
) -> None:
    write_module(directory, name, module_source)
    info = directory / f"{name}-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
    )
    (info / "entry_points.txt").write_text(f"[{group}]\n{name} = {name}:names\n")


def names_returning(*names: str) -> str:
    return f"def names():\n    return {list(names)!r}\n"


def start_ticks_of(pid: int) -> int:
    text = Path(f"/proc/{pid}/stat").read_text()
    return int(text[text.rindex(")") + 2 :].split()[19])


class TemplateProcess:
    def __init__(self, process: subprocess.Popen[bytes], control: socket.socket):
        self.process = process
        self.control = control
        self.pids: list[int] = []
        self._pending: list[dict[str, Any]] = []
        self._buffer = b""
        self._ready: dict[str, Any] = {}

    def _read_event(self, timeout: float) -> dict[str, Any]:
        self.control.settimeout(timeout)
        while b"\n" not in self._buffer:
            chunk = self.control.recv(65536)
            if not chunk:
                raise EOFError("the template closed the control socket")
            self._buffer += chunk
        line, self._buffer = self._buffer.split(b"\n", 1)
        event: dict[str, Any] = json.loads(line)
        return event

    def next_event(self, *names: str, timeout: float = 60.0) -> dict[str, Any]:
        for event in self._pending:
            if event["event"] in names:
                self._pending.remove(event)
                return event
        while True:
            event = self._read_event(timeout)
            if event["event"] in names:
                return event
            self._pending.append(event)

    def request_fork(self, worker_id: str, pipe: str) -> dict[str, Any]:
        request = {"op": "fork", "workerId": worker_id, "pipe": pipe}
        self.control.sendall(json.dumps(request).encode() + b"\n")
        event = self.next_event("forked", "forkFailed")
        if event["event"] == "forked":
            self.pids.append(event["pid"])
        return event

    def fork(self, worker_id: str, pipe: str) -> dict[str, Any]:
        event = self.request_fork(worker_id, pipe)
        assert event["event"] == "forked", event
        return event

    @property
    def ready(self) -> dict[str, Any]:
        return self._ready

    def close(self) -> None:
        self.control.close()
        try:
            self.process.wait(15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        for pid in self.pids:
            try:
                end_group(pid)
            except (ProcessLookupError, PermissionError):
                pass


StartTemplate = Callable[..., TemplateProcess]


@pytest.fixture
def start_template(tmp_path: Path) -> Iterator[StartTemplate]:
    started: list[TemplateProcess] = []
    log = (tmp_path / "template.log").open("wb")

    def start(
        env: dict[str, str] | None = None, *server_args: str, cwd: Path | None = None
    ) -> TemplateProcess:
        parent_end, child_end = socket.socketpair()
        command, tree_env = server_command(
            "--fork-template", "--control-fd", str(child_end.fileno()), *server_args
        )
        process_env = dict(tree_env if tree_env is not None else os.environ)
        process_env.update(env or {})
        process = subprocess.Popen(
            command,
            env=process_env,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            pass_fds=[child_end.fileno()],
        )
        child_end.close()
        template = TemplateProcess(process, parent_end)
        started.append(template)
        template._ready = template.next_event("ready", timeout=120)
        return template

    yield start
    for template in started:
        template.close()
    log.close()


@pytest.fixture
def template(start_template: StartTemplate) -> TemplateProcess:
    return start_template()


@pytest.fixture
def pipe() -> Iterator[str]:
    name = unique_pipe("uipath-template-test")
    yield name
    remove_stale_pipe(name)


@pytest.fixture
def extra_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    directory = tmp_path / "extra"
    directory.mkdir()
    monkeypatch.syspath_prepend(str(directory))
    before = set(sys.modules)
    yield directory
    for name in set(sys.modules) - before:
        if name.startswith("tpl_"):
            del sys.modules[name]


def test_not_fork_safe_modules_merges_the_group_and_the_variable(
    monkeypatch: pytest.MonkeyPatch, extra_modules: Path
) -> None:
    fake_distribution(
        extra_modules,
        NOT_FORK_SAFE_GROUP,
        "tpl_group_names",
        names_returning("from_group"),
    )
    monkeypatch.setenv(NOT_FORK_SAFE_ENV, " from_env_a , ,from_env_b,")

    assert not_fork_safe_modules() == frozenset(
        {"from_group", "from_env_a", "from_env_b"}
    )


def test_not_fork_safe_modules_skips_an_entry_point_that_fails(
    monkeypatch: pytest.MonkeyPatch, extra_modules: Path
) -> None:
    monkeypatch.delenv(NOT_FORK_SAFE_ENV, raising=False)
    fake_distribution(
        extra_modules,
        NOT_FORK_SAFE_GROUP,
        "tpl_raising_names",
        "def names():\n    raise RuntimeError('broken')\n",
    )
    fake_distribution(
        extra_modules,
        NOT_FORK_SAFE_GROUP,
        "tpl_good_names",
        names_returning("kept"),
    )

    assert not_fork_safe_modules() == frozenset({"kept"})


def test_reseed_touches_numpy_only_when_it_is_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "numpy", raising=False)
    reseed_after_fork()
    assert "numpy" not in sys.modules

    fake_numpy = types.ModuleType("numpy")
    random = types.SimpleNamespace(seed_calls=0)

    def seed() -> None:
        random.seed_calls += 1

    random.seed = seed
    fake_numpy.__dict__["random"] = random
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy)
    reseed_after_fork()

    assert random.seed_calls == 1


@pytest.mark.timeout(120)
def test_the_template_reports_one_thread_and_no_sockets(
    template: TemplateProcess,
) -> None:
    assert (template.ready["threads"], template.ready["sockets"]) == (1, 0)
    assert template.ready["pid"] == template.process.pid
    assert template.ready["preloadSeconds"] >= 0


@pytest.mark.timeout(120)
def test_the_template_reports_a_preload_that_starts_a_thread(
    tmp_path: Path, start_template: StartTemplate
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    write_module(directory, "tpl_thread_module", THREAD_MODULE)
    fake_distribution(
        directory,
        "uipath.preload",
        "tpl_thread_loader",
        names_returning("tpl_thread_module"),
    )

    started = start_template({"PYTHONPATH": str(directory)})

    assert started.ready["threads"] == 2


@pytest.mark.timeout(120)
def test_a_module_marked_not_fork_safe_is_left_out(
    tmp_path: Path, start_template: StartTemplate
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    write_module(directory, "tpl_thread_module", THREAD_MODULE)
    fake_distribution(
        directory,
        "uipath.preload",
        "tpl_thread_loader",
        names_returning("tpl_thread_module"),
    )
    fake_distribution(
        directory,
        NOT_FORK_SAFE_GROUP,
        "tpl_thread_guard",
        names_returning("tpl_thread_module"),
    )

    started = start_template({"PYTHONPATH": str(directory)})

    assert started.ready["threads"] == 1


@pytest.mark.timeout(120)
def test_a_module_named_in_the_environment_is_left_out(
    tmp_path: Path, start_template: StartTemplate
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    write_module(directory, "tpl_thread_module", THREAD_MODULE)
    fake_distribution(
        directory,
        "uipath.preload",
        "tpl_thread_loader",
        names_returning("tpl_thread_module"),
    )

    started = start_template(
        {"PYTHONPATH": str(directory), NOT_FORK_SAFE_ENV: "tpl_thread_module"}
    )

    assert started.ready["threads"] == 1


@pytest.mark.timeout(120)
async def test_a_fork_request_yields_a_worker_that_serves(
    template: TemplateProcess, pipe: str
) -> None:
    forked = template.fork("w1", pipe)

    assert forked["workerId"] == "w1"
    assert pid_alive(forked["pid"])
    assert forked["startTicks"] == start_ticks_of(forked["pid"])
    assert forked["startTicks"] > 0
    assert await with_proxy(pipe, lambda proxy: proxy.Register()) is True


@pytest.mark.timeout(120)
async def test_a_workers_exit_is_reported_with_its_code(
    template: TemplateProcess, pipe: str
) -> None:
    forked = template.fork("w1", pipe)
    assert await with_proxy(pipe, lambda proxy: proxy.Register()) is True

    assert await asyncio.to_thread(template.next_event, "exit") == {
        "event": "exit",
        "pid": forked["pid"],
        "exitCode": 0,
    }


@pytest.mark.timeout(120)
def test_a_killed_workers_exit_code_is_normalized(
    template: TemplateProcess, pipe: str
) -> None:
    forked = template.fork("w1", pipe)

    end_process(forked["pid"])

    assert template.next_event("exit") == {
        "event": "exit",
        "pid": forked["pid"],
        "exitCode": 137,
    }


@pytest.mark.timeout(120)
async def test_a_forked_worker_leads_its_own_process_group(
    template: TemplateProcess, pipe: str
) -> None:
    forked = template.fork("w1", pipe)

    deadline = time.monotonic() + 10
    while group_of(forked["pid"]) != forked["pid"]:
        assert time.monotonic() < deadline
        await asyncio.sleep(0.02)


@pytest.mark.timeout(120)
def test_a_forked_worker_is_told_the_templates_pid_as_its_parent(
    template: TemplateProcess, pipe: str
) -> None:
    forked = template.fork("w1", pipe)

    parent = int(
        next(
            line.split()[1]
            for line in Path(f"/proc/{forked['pid']}/status").read_text().splitlines()
            if line.startswith("PPid:")
        )
    )
    assert parent == template.process.pid


@pytest.mark.timeout(120)
async def test_a_child_left_behind_by_a_forked_worker_ends_with_it(
    template: TemplateProcess, pipe: str, tmp_path: Path
) -> None:
    project = make_project(tmp_path / "project")
    key = job_key(1)
    forked = template.fork("w1", pipe)

    async with RecordingClient(pipe) as client:
        result = await client.proxy.RunJob(
            run_request(project, key, "block", seconds=1, stream=False)
        )
        pids = await read_pids(project, key)
        assert result.reason == "completed"
        assert pids["worker"] == forked["pid"]

    exited = await asyncio.to_thread(template.next_event, "exit")
    assert exited["pid"] == forked["pid"]
    assert await gone(pids["child"], 10)


@pytest.mark.timeout(120)
def test_a_fork_that_fails_is_reported_and_the_template_keeps_serving(
    tmp_path: Path, start_template: StartTemplate, pipe: str
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    write_module(directory, "tpl_fail_one_fork", FAIL_ONE_FORK_MODULE)
    fake_distribution(
        directory,
        "uipath.preload",
        "tpl_fail_loader",
        names_returning("tpl_fail_one_fork"),
    )
    started = start_template({"PYTHONPATH": str(directory)})

    failed = started.request_fork("w1", pipe)
    forked = started.fork("w2", pipe)

    assert failed["event"] == "forkFailed"
    assert failed["workerId"] == "w1"
    assert "Resource temporarily unavailable" in failed["error"]
    assert forked["workerId"] == "w2"
    assert pid_alive(forked["pid"])


@pytest.mark.timeout(120)
def test_the_template_exits_when_the_control_socket_closes(
    template: TemplateProcess,
) -> None:
    template.control.close()

    assert template.process.wait(10) == 0


@pytest.mark.timeout(120)
def test_the_template_starts_no_thread_and_opens_no_socket_while_serving(
    template: TemplateProcess, pipe: str
) -> None:
    template.fork("w1", pipe)

    template_dir = Path(f"/proc/{template.process.pid}")
    assert len(list((template_dir / "task").iterdir())) == 1
    sockets = [
        entry
        for entry in (template_dir / "fd").iterdir()
        if os.readlink(entry).startswith("socket:")
    ]
    assert len(sockets) == 1


@pytest.fixture
def emitted() -> list[str]:
    return []


@pytest.fixture
async def hub(emitted: list[str]) -> Any:
    hub = OutputHub(emitted.append)
    yield hub
    await hub.aclose()


async def lines_emitted(emitted: list[str], count: int) -> None:
    deadline = time.monotonic() + 10
    while len(emitted) < count:
        assert time.monotonic() < deadline, emitted
        await asyncio.sleep(0.02)


def make_worker(worker_id: str, label: str) -> Worker:
    return Worker(worker_id, f"pipe-{worker_id}", FakeTree(), label=label)


@pytest.mark.timeout(120)
async def test_a_forked_workers_output_reaches_the_hub(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    hub.expect(make_worker("x1", "job x"))
    code = (
        "import sys\n"
        "from uipath._cli._supervisor._output import connect_output\n"
        f"connect_output({path!r}, 'x1')\n"
        "print('hello', flush=True)\n"
        "print('oops', file=sys.stderr, flush=True)\n"
    )

    child = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-c", code], timeout=60
    )
    await lines_emitted(emitted, 2)

    assert child.returncode == 0
    assert sorted(emitted) == ["[job x] hello", "[job x] oops"]


async def test_the_hub_listens_on_a_private_socket_with_a_short_path(
    hub: OutputHub,
) -> None:
    path = await hub.listen()

    assert len(path.encode()) < 100
    assert stat.S_ISSOCK(os.stat(path).st_mode)
    assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
    assert await hub.listen() == path


async def test_closing_the_hub_removes_the_socket_and_its_directory() -> None:
    hub = OutputHub(lambda line: None)
    path = await hub.listen()

    await hub.aclose()

    assert not os.path.exists(path)
    assert not os.path.exists(os.path.dirname(path))
    with pytest.raises(OSError):
        await connect(path)


async def send(path: str, data: bytes, *, close: bool = True) -> asyncio.StreamWriter:
    _, writer = await connect(path)
    writer.write(data)
    await writer.drain()
    if close:
        writer.close()
        await writer.wait_closed()
    return writer


async def test_lines_arrive_under_the_expected_workers_current_label(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    worker = make_worker("a1", "worker a1")
    hub.expect(worker)

    writer = await send(path, b"a1\nfirst\n", close=False)
    await lines_emitted(emitted, 1)
    worker.label = "job abc"
    writer.write(b"second\n")
    await writer.drain()
    await lines_emitted(emitted, 2)
    writer.close()
    await writer.wait_closed()

    assert emitted == ["[worker a1] first", "[job abc] second"]


async def test_lines_from_an_id_nobody_expects_carry_a_default_label(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()

    await send(path, b"zz\nlost\n")
    await lines_emitted(emitted, 1)

    assert emitted == ["[worker zz] lost"]


async def test_an_expectation_is_dropped_when_its_connection_ends(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    hub.expect(make_worker("a1", "job abc"))

    await send(path, b"a1\nfirst\n")
    await lines_emitted(emitted, 1)
    await settle()
    await send(path, b"a1\nsecond\n")
    await lines_emitted(emitted, 2)

    assert emitted == ["[job abc] first", "[worker a1] second"]


async def test_a_connection_that_closes_before_its_first_line_emits_nothing(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()

    await send(path, b"half-a-line")
    await settle()
    await asyncio.sleep(0.2)

    assert emitted == []


async def test_a_first_line_that_is_too_long_is_closed_with_nothing_emitted(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    reader, writer = await connect(path)

    writer.write(b"x" * 300 + b"\nafter\n")
    await writer.drain()
    rest = await asyncio.wait_for(reader.read(), 10)
    writer.close()

    assert rest == b""
    assert emitted == []


async def test_a_first_line_of_exactly_the_limit_is_accepted(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    worker_id = "w" * 256

    await send(path, worker_id.encode() + b"\nok\n")
    await lines_emitted(emitted, 1)

    assert emitted == [f"[worker {worker_id}] ok"]


async def test_connection_output_follows_the_hubs_reading_rules(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    hub.expect(make_worker("a1", "w"))

    await send(path, b"a1\n" + b"x" * 200_000 + b"\r\nlast\xff")
    await lines_emitted(emitted, 4)

    assert all(line.startswith("[w] ") for line in emitted)
    assert sum(line.count("x") for line in emitted) == 200_000
    assert emitted[-1] == "[w] last�"


async def test_closing_the_hub_does_not_wait_for_a_connection_that_never_ends(
    monkeypatch: pytest.MonkeyPatch, emitted: list[str]
) -> None:
    monkeypatch.setattr(_output, "_CLOSE_WAIT_SECONDS", 0.05)
    hub = OutputHub(emitted.append)
    path = await hub.listen()
    writer = await send(path, b"a1\nhello\n", close=False)
    await lines_emitted(emitted, 1)

    await asyncio.wait_for(hub.aclose(), 10)
    writer.close()

    assert emitted == ["[worker a1] hello"]
