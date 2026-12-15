import asyncio
import contextlib
import itertools
import json
import os
import select
import socket
import stat
import subprocess
import sys
import tempfile
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from tests.cli.utils.supervisor import (  # noqa: F401
    FAIL_ONE_FORK_MODULE,
    THREAD_MODULE,
    FakeTree,
    RecordingClient,
    TemplateProcess,
    connect,
    end_group,
    end_process,
    fake_distribution,
    gone,
    group_of,
    job_key,
    kill_process,
    make_project,
    names_returning,
    no_default_event_loop,
    pid_alive,
    python_path_with,
    read_pid,
    read_pids,
    run_request,
    running_template,
    settle,
    start_ticks_of,
    unique_pipe,
    until,
    with_proxy,
    write_module,
)
from uipath._cli import cli_server
from uipath._cli._supervisor import _output, _template
from uipath._cli._supervisor._output import OutputHub
from uipath._cli._supervisor._peer_credentials import peer_pid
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


StartTemplate = Callable[..., TemplateProcess]


@pytest.fixture
def start_template(tmp_path: Path) -> Iterator[StartTemplate]:
    with contextlib.ExitStack() as stack:
        counter = itertools.count(1)

        def start(
            env: dict[str, str] | None = None,
            *server_args: str,
            cwd: Path | None = None,
        ) -> TemplateProcess:
            log = tmp_path / f"template-{next(counter)}.log"
            return stack.enter_context(
                running_template(log, env, *server_args, cwd=cwd)
            )

        yield start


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
    assert template.ready["workerModulesLoaded"] is True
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

    started = start_template({"PYTHONPATH": python_path_with(directory)})

    assert started.ready["threads"] == 2


@pytest.mark.timeout(120)
def test_a_connection_error_in_the_preload_ends_the_template_with_its_traceback(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    write_module(
        directory, "tpl_refused_module", "raise ConnectionError('preload refused')"
    )
    fake_distribution(
        directory,
        "uipath.preload",
        "tpl_refused_loader",
        names_returning("tpl_refused_module"),
    )
    parent_end, child_end = socket.socketpair()
    command, base_env = server_command(
        "--fork-template", "--control-fd", str(child_end.fileno())
    )
    env = dict(base_env if base_env is not None else os.environ)
    env["PYTHONPATH"] = python_path_with(directory)
    try:
        process = subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            pass_fds=[child_end.fileno()],
        )
        child_end.close()
        output, _ = process.communicate(timeout=100)
    finally:
        parent_end.close()
        child_end.close()

    assert process.returncode not in (0, None)
    assert b"ConnectionError: preload refused" in output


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

    started = start_template({"PYTHONPATH": python_path_with(directory)})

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
        {
            "PYTHONPATH": python_path_with(directory),
            NOT_FORK_SAFE_ENV: "tpl_thread_module",
        }
    )

    assert started.ready["threads"] == 1


def test_preload_skips_a_submodule_of_an_excluded_package(
    monkeypatch: pytest.MonkeyPatch, extra_modules: Path
) -> None:
    package = extra_modules / "tpl_excluded_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "sub.py").write_text("")
    monkeypatch.setattr(cli_server, "DEFAULT_PRELOAD_MODULES", ["tpl_excluded_pkg.sub"])

    cli_server.preload_modules(skip=frozenset({"tpl_excluded_pkg"}))

    assert "tpl_excluded_pkg" not in sys.modules
    assert "tpl_excluded_pkg.sub" not in sys.modules


def test_preload_keeps_a_module_whose_name_only_starts_like_an_excluded_one(
    monkeypatch: pytest.MonkeyPatch, extra_modules: Path
) -> None:
    write_module(extra_modules, "tpl_excluded_pkg_other", "")
    monkeypatch.setattr(
        cli_server, "DEFAULT_PRELOAD_MODULES", ["tpl_excluded_pkg_other"]
    )

    cli_server.preload_modules(skip=frozenset({"tpl_excluded_pkg"}))

    assert "tpl_excluded_pkg_other" in sys.modules


@pytest.mark.timeout(120)
def test_the_template_reports_an_excluded_module_that_another_import_loaded(
    tmp_path: Path, start_template: StartTemplate
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    write_module(directory, "tpl_excluded_dep", "")
    write_module(directory, "tpl_includes_excluded", "import tpl_excluded_dep\n")
    fake_distribution(
        directory,
        "uipath.preload",
        "tpl_includes_loader",
        names_returning("tpl_includes_excluded"),
    )

    started = start_template(
        {
            "PYTHONPATH": python_path_with(directory),
            NOT_FORK_SAFE_ENV: "tpl_excluded_dep,tpl_never_loaded",
        }
    )

    assert started.ready["excludedLoaded"] == ["tpl_excluded_dep"]


@pytest.mark.timeout(120)
def test_the_template_reports_no_excluded_module_when_none_was_loaded(
    start_template: StartTemplate,
) -> None:
    started = start_template({NOT_FORK_SAFE_ENV: "tpl_never_loaded"})

    assert started.ready["excludedLoaded"] == []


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
def test_the_helper_forgets_a_worker_whose_exit_it_has_read(
    template: TemplateProcess, pipe: str
) -> None:
    first = template.fork("w1", unique_pipe("uipath-template-test"))
    second = template.fork("w2", pipe)
    assert template.pids == [first["pid"], second["pid"]]

    end_process(first["pid"])
    template.next_event("exit")

    assert template.pids == [second["pid"]]


@pytest.mark.timeout(120)
async def test_a_forked_worker_leads_its_own_process_group(
    template: TemplateProcess, pipe: str
) -> None:
    forked = template.fork("w1", pipe)

    await until(lambda: group_of(forked["pid"]) == forked["pid"], 10)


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
async def test_a_worker_that_outlives_its_template_takes_its_group_with_it(
    template: TemplateProcess, pipe: str, tmp_path: Path
) -> None:
    project = make_project(tmp_path / "project")
    key = job_key(2)
    forked = template.fork("w1", pipe)

    client = RecordingClient(pipe)
    await client.__aenter__()
    pids: dict[str, int] = {}
    try:
        running = asyncio.ensure_future(
            client.proxy.RunJob(
                run_request(project, key, "block", seconds=8, stream=False)
            )
        )
        pids = await read_pids(project, key)
        assert pids["worker"] == forked["pid"]

        await client.aclose()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await asyncio.sleep(1.5)
        assert pid_alive(pids["worker"])

        template.process.kill()
        await asyncio.to_thread(template.process.wait, 30)
        assert pid_alive(pids["child"])

        assert await gone(pids["worker"], 30)
        assert await gone(pids["child"], 20)
    finally:
        with contextlib.suppress(Exception):
            await client.aclose()
        if pids:
            for pid in (pids["child"], pids["worker"]):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    end_group(pid)
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    kill_process(pid)


HELPER_MODULE = """
import os
import subprocess
import sys

HELPER = (
    "import os, subprocess, sys, time\\n"
    "member = subprocess.Popen(['sleep', '600'])\\n"
    "open(sys.argv[1] + '/member', 'w').write(str(member.pid))\\n"
    "open(sys.argv[1] + '/helper', 'w').write(str(os.getpid()))\\n"
    "while not os.path.exists(sys.argv[1] + '/go'):\\n"
    "    time.sleep(0.01)\\n"
)

subprocess.Popen(
    [sys.executable, "-c", HELPER, os.environ["HELPER_DIR"]], start_new_session=True
)
"""


@pytest.mark.timeout(120)
async def test_a_helper_started_by_the_preload_is_not_reaped_nor_its_group_ended(
    tmp_path: Path, start_template: StartTemplate, pipe: str
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    shared = tmp_path / "helper"
    shared.mkdir()
    write_module(directory, "tpl_helper_module", HELPER_MODULE)
    fake_distribution(
        directory,
        "uipath.preload",
        "tpl_helper_loader",
        names_returning("tpl_helper_module"),
    )
    started = start_template(
        {"PYTHONPATH": python_path_with(directory), "HELPER_DIR": str(shared)}
    )
    first = started.fork("w1", pipe)
    member = await read_pid(shared / "member")
    helper = await read_pid(shared / "helper")
    try:
        (shared / "go").write_text("")
        await gone(helper, 30)
        assert pid_alive(helper) is False

        started.fork("w2", unique_pipe("uipath-template-test"))
        end_process(first["pid"])

        assert started.next_event("exit") == {
            "event": "exit",
            "pid": first["pid"],
            "exitCode": 137,
        }
        assert pid_alive(member) is True
    finally:
        with contextlib.suppress(ProcessLookupError):
            end_process(member)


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
    started = start_template({"PYTHONPATH": python_path_with(directory)})

    failed = started.request_fork("w1", pipe)
    forked = started.fork("w2", pipe)

    assert failed["event"] == "forkFailed"
    assert failed["workerId"] == "w1"
    assert "Resource temporarily unavailable" in failed["error"]
    assert forked["workerId"] == "w2"
    assert pid_alive(forked["pid"])


@pytest.mark.timeout(120)
def test_the_template_forks_on_a_control_descriptor_of_1024_or_more(
    pipe: str, tmp_path: Path
) -> None:
    if sys.platform != "linux":
        pytest.skip("the fork template runs on Linux only")
    import resource

    wanted = 1100
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard <= wanted:
        pytest.skip("the hard limit on open descriptors is too low")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, wanted + 1), hard))
    parent_end, child_end = socket.socketpair()
    high_fd = os.dup2(child_end.fileno(), wanted)
    child_end.close()
    command, base_env = server_command("--fork-template", "--control-fd", str(high_fd))
    try:
        with (tmp_path / "template.log").open("wb") as log:
            process = subprocess.Popen(
                command,
                env=base_env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                pass_fds=[high_fd],
            )
        os.close(high_fd)
        template = TemplateProcess(process, parent_end)
        try:
            template.ready = template.next_event("ready", timeout=120)

            forked = template.fork("w1", pipe)

            assert forked["workerId"] == "w1"
            assert pid_alive(forked["pid"])
        finally:
            template.close()
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@pytest.mark.timeout(120)
def test_the_template_exits_when_the_control_socket_closes(
    template: TemplateProcess,
) -> None:
    template.control.close()

    assert template.process.wait(10) == 0


@pytest.mark.timeout(120)
def test_the_template_exits_cleanly_when_the_supervisor_goes_with_unread_events(
    template: TemplateProcess, pipe: str
) -> None:
    request = {"op": "fork", "workerId": "w1", "pipe": pipe}
    template.send(json.dumps(request).encode())
    readable, _, _ = select.select([template.control], [], [], 30)
    assert readable == [template.control]

    template.control.close()

    assert template.process.wait(10) == 0


@pytest.mark.timeout(120)
def test_template_ignores_a_stale_stop_request(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "linux":
        pytest.skip("Linux template only")
    signals: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: signals.append(pid))
    monkeypatch.setattr(_template, "_start_ticks", lambda pid: 123)
    _template._stop_child({45}, 46, 123)
    _template._stop_child({45}, 45, 122)
    assert not signals
    _template._stop_child({45}, 45, 123)
    assert signals == [45]


@pytest.mark.timeout(120)
def test_a_malformed_request_is_skipped_and_the_template_keeps_serving(
    template: TemplateProcess, pipe: str, tmp_path: Path
) -> None:
    template.send(b"this is not json")
    template.send(b"[1, 2]")
    template.send(json.dumps({"op": "fork", "workerId": "w1"}).encode())
    template.send(json.dumps({"op": "unknown"}).encode())

    forked = template.fork("w2", pipe)

    log = (tmp_path / "template-1.log").read_text()
    assert forked["workerId"] == "w2"
    assert pid_alive(forked["pid"])
    assert log.count("skipped a bad request") == 3


@pytest.mark.timeout(120)
def test_a_child_that_fails_after_the_fork_leaves_with_code_1(
    start_template: StartTemplate, pipe: str, tmp_path: Path
) -> None:
    started = start_template(None, "--output-socket", str(tmp_path / "nobody-listens"))

    first = started.fork("w1", pipe)
    exited = started.next_event("exit")
    second = started.request_fork("w2", pipe)

    assert exited == {"event": "exit", "pid": first["pid"], "exitCode": 1}
    assert second["event"] == "forked"
    assert second["workerId"] == "w2"


@pytest.mark.timeout(120)
async def test_a_forked_workers_output_reaches_the_hub_through_the_template(
    start_template: StartTemplate,
    hub: OutputHub,
    emitted: list[str],
    pipe: str,
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path / "project")
    key = job_key(1)
    path = await hub.listen()
    started = start_template(None, "--output-socket", path)
    forked = started.fork("w1", pipe)
    hub.expect(make_worker("w1", "job x", forked["pid"]))

    async with RecordingClient(pipe) as client:
        result = await client.proxy.RunJob(
            run_request(project, key, "print", stream=False)
        )

    assert result.reason == "completed"
    marker = f"[job x] marker-{key}"
    await until(lambda: marker in emitted, 10, str(emitted))
    assert all(line.startswith("[job x] ") for line in emitted)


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
    await until(lambda: len(emitted) >= count, 10, str(emitted))


def make_worker(worker_id: str, label: str, pid: int | None = None) -> Worker:
    tree = FakeTree(os.getpid() if pid is None else pid)
    return Worker(worker_id, f"pipe-{worker_id}", tree, label=label)


@pytest.mark.timeout(120)
async def test_output_arriving_before_the_template_confirms_the_pid_is_preserved(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    worker = make_worker("x1", "job x", 0)
    forked: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    hub.expect(worker, forked=forked)
    code = (
        "import sys\n"
        "from uipath._cli._supervisor._output import connect_output\n"
        f"connect_output({path!r}, 'x1')\n"
        "print('hello', flush=True)\n"
        "print('oops', file=sys.stderr, flush=True)\n"
    )

    child = await asyncio.create_subprocess_exec(sys.executable, "-c", code)
    await asyncio.wait_for(child.wait(), 60)
    assert emitted == []
    worker.tree.pid = child.pid
    forked.set_result(None)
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


async def test_the_hub_falls_back_to_tmp_when_the_temporary_directory_is_too_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, emitted: list[str]
) -> None:
    long_directory = tmp_path / ("d" * 90)
    long_directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(long_directory))
    hub = OutputHub(emitted.append)

    path = await hub.listen()
    try:
        hub.expect(make_worker("a1", "worker a1"))
        _, writer = await connect(path)
        writer.write(b"a1\nhi\n")
        await writer.drain()
        writer.close()
        await lines_emitted(emitted, 1)
    finally:
        await hub.aclose()

    assert path.startswith("/tmp/")
    assert len(path.encode()) < 100
    assert emitted == ["[worker a1] hi"]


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


async def assert_rejected(path: str, data: bytes) -> None:
    reader, writer = await connect(path)
    try:
        writer.write(data)
        await writer.drain()
        assert await asyncio.wait_for(reader.read(), 5) == b""
    finally:
        writer.close()
        await writer.wait_closed()


async def test_a_duplicate_cannot_change_the_connected_workers_label(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    worker = make_worker("a1", "worker a1")
    hub.expect(worker)

    writer = await send(path, b"a1\nfirst\n", close=False)
    await lines_emitted(emitted, 1)
    await assert_rejected(path, b"a1\nduplicate\n")
    worker.label = "job abc"
    writer.write(b"second\n")
    await writer.drain()
    await lines_emitted(emitted, 2)
    writer.close()
    await writer.wait_closed()

    assert emitted == ["[worker a1] first", "[job abc] second"]


async def test_an_unknown_worker_cannot_send_output(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()

    await assert_rejected(path, b"zz\nlost\n")
    await hub.aclose()

    assert emitted == []


@pytest.mark.parametrize("pid", [None, os.getpid() + 1])
async def test_an_unverified_peer_cannot_take_the_expected_workers_place(
    hub: OutputHub, emitted: list[str], monkeypatch: pytest.MonkeyPatch, pid: int | None
) -> None:
    path = await hub.listen()
    hub.expect(make_worker("a1", "job abc"))

    with monkeypatch.context() as patch:
        patch.setattr(_output, "peer_pid", lambda writer: pid)
        await assert_rejected(path, b"a1\nwrong peer\n")

    await send(path, b"a1\nright peer\n")
    await lines_emitted(emitted, 1)
    await hub.aclose()
    assert emitted == ["[job abc] right peer"]


@pytest.mark.parametrize("credentials", [b"", bytes(12), OSError()])
def test_invalid_peer_credentials_do_not_identify_a_worker(
    credentials: bytes | OSError,
) -> None:
    writer = Mock(spec=asyncio.StreamWriter)
    sock = writer.get_extra_info.return_value
    sock.family = socket.AddressFamily["AF_UNIX"]
    if isinstance(credentials, OSError):
        sock.getsockopt.side_effect = credentials
    else:
        sock.getsockopt.return_value = credentials
    assert peer_pid(writer) is None


async def test_only_one_reader_can_claim_a_worker_after_pid_confirmation(
    hub: OutputHub,
) -> None:
    worker = make_worker("a1", "job abc", 0)
    forked: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    hub.expect(worker, forked=forked)
    readers = [asyncio.create_task(hub._claim("a1", 42)) for _ in range(3)]
    await asyncio.sleep(0)
    readers[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await readers[0]
    assert not forked.done()

    worker.tree.pid = 42
    forked.set_result(None)
    results = await asyncio.gather(*readers[1:])
    (claimed,) = [item for item in results if item is not None]
    assert claimed.worker is worker
    assert results.count(None) == 1


async def test_a_cancelled_fork_cannot_claim_a_replacement_worker(
    hub: OutputHub,
) -> None:
    worker = make_worker("a1", "old")
    forked: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    hub.expect(worker, forked=forked)
    reader = asyncio.create_task(hub._claim("a1", os.getpid()))
    await asyncio.sleep(0)
    forked.cancel()
    hub.forget(worker)
    replacement = make_worker("a1", "new")
    hub.expect(replacement)

    assert await reader is None
    claimed = await hub._claim("a1", os.getpid())
    assert claimed is not None and claimed.worker is replacement


async def test_an_expectation_is_dropped_when_its_connection_ends(
    hub: OutputHub, emitted: list[str]
) -> None:
    path = await hub.listen()
    hub.expect(make_worker("a1", "job abc"))

    await send(path, b"a1\nfirst\n")
    await lines_emitted(emitted, 1)
    await assert_rejected(path, b"a1\nsecond\n")
    await hub.aclose()

    assert emitted == ["[job abc] first"]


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
    hub.expect(make_worker(worker_id, f"worker {worker_id}"))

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
    hub.expect(make_worker("a1", "worker a1"))
    writer = await send(path, b"a1\nhello\n", close=False)
    await lines_emitted(emitted, 1)

    await asyncio.wait_for(hub.aclose(), 10)
    writer.close()

    assert emitted == ["[worker a1] hello"]


FORK_ONE_WORKER_SCRIPT = """
import json
import os
import socket
import sys

from uipath._cli._supervisor import _template

seen = sys.argv[1]


def record(pipe, **options):
    with open(seen, "w") as stream:
        json.dump({"pipe": pipe, "actual_parent": os.getppid(), **options}, stream)


_template.run_worker = record
control, _ = socket.socketpair()
children = set()
_template._fork_worker(control, children, {"workerId": "w", "pipe": "p"}, None)
for pid in children:
    os.waitpid(pid, 0)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the fork template is Linux-only")
def test_a_forked_worker_is_single_use(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"

    result = subprocess.run(
        [sys.executable, "-c", FORK_ONE_WORKER_SCRIPT, str(seen)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    options = json.loads(seen.read_text())
    assert options["single_use"] is True
    assert options["parent_pid"] == options["actual_parent"]


FORK_WITH_SUPERVISOR_SCRIPT = FORK_ONE_WORKER_SCRIPT.replace(
    '{"workerId": "w", "pipe": "p"}, None)',
    '{"workerId": "w", "pipe": "p"}, None, 4242)',
)


@pytest.mark.skipif(sys.platform != "linux", reason="the fork template is Linux-only")
def test_a_forked_worker_is_told_its_supervisor(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"

    result = subprocess.run(
        [sys.executable, "-c", FORK_WITH_SUPERVISOR_SCRIPT, str(seen)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(seen.read_text())["supervisor_pid"] == 4242


@pytest.mark.skipif(sys.platform != "linux", reason="the fork template is Linux-only")
def test_the_template_takes_its_parent_for_the_supervisor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served: list[tuple[Any, ...]] = []
    monkeypatch.setattr(_template, "_preload", lambda: [])

    def serve(control: socket.socket, *args: Any) -> None:
        served.append(args)
        control.close()

    monkeypatch.setattr(_template, "_serve", serve)
    control, other = socket.socketpair()
    try:
        _template.run_template(os.dup(control.fileno()), None)
    finally:
        control.close()
        other.close()

    assert [args[-1] for args in served] == [os.getppid()]
