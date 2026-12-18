import asyncio
import base64
import contextlib
import inspect
import itertools
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Awaitable, Callable, TypeVar

import coverage
import pytest
from uipath_ipc import IpcClient, NamedPipeClientTransport

from uipath._cli._job_api import (
    _MAX_MESSAGE_BYTES,
    IPythonJobApi,
    PythonJobLogDto,
    PythonJobResultDto,
    PythonUserAccessTokenRequestDto,
)
from uipath._cli._server_contract import (
    IPythonRuntimeServer,
    PythonJobSettings,
    PythonServerRunRequest,
)
from uipath._cli._supervisor._linux_proc import (
    parse_start_ticks,
    read_stat,
    stat_fields,
)
from uipath._cli._supervisor._process_tree import server_command

T = TypeVar("T")

_PIPE_CHECK_LOGGERS = (
    "uipath._cli._supervisor._peers",
    "uipath._cli._supervisor._app",
)


@pytest.fixture(autouse=True)
def caplog_reaches_pipe_check_loggers(
    caplog: pytest.LogCaptureFixture,
) -> Iterator[None]:
    """Give caplog the records of the pipe check's loggers whatever ran before.

    The Click CLI leaves the ``uipath`` logger with ``propagate = False``, so
    records of the loggers below it never reach the root handler caplog uses.
    """
    loggers = [logging.getLogger(name) for name in _PIPE_CHECK_LOGGERS]
    saved = [logger.propagate for logger in loggers]
    for logger in loggers:
        logger.propagate = False
        logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        for logger, propagate in zip(loggers, saved, strict=True):
            logger.removeHandler(caplog.handler)
            logger.propagate = propagate


HEAVY = (
    "aiohttp",
    "uipath._cli._server_confinement",
    "uipath._cli._server_core",
    "uipath._cli.cli_server_ipc",
    "uipath._cli._telemetry",
    "uipath._cli.cli_run",
    "uipath._cli.cli_debug",
    "uipath._cli.cli_eval",
    "uipath._cli._job_token",
    "uipath.agent",
    "uipath.eval",
    "uipath.runtime",
    "uipath.tracing",
)

_pipe_counter = itertools.count(1)


def unique_pipe(prefix: str = "uipath-test") -> str:
    return f"{prefix}-{os.getpid()}-{next(_pipe_counter)}"


async def with_proxy(
    pipe_name: str, fn: Callable[[Any], Awaitable[T]], timeout: float = 30.0
) -> T:
    deadline = time.monotonic() + timeout
    while True:
        client = IpcClient(transport=NamedPipeClientTransport(pipe_name))
        try:
            proxy: Any = client.get_proxy(IPythonRuntimeServer)  # type: ignore[type-abstract]
            await asyncio.wait_for(
                proxy.Register(), max(deadline - time.monotonic(), 0.1)
            )
        except Exception:
            await client.aclose()
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.05)
            continue
        try:
            return await fn(proxy)
        finally:
            await client.aclose()


_first_seen: dict[int, float] = {}
_FILETIME_UNIX_EPOCH = 116444736000000000
_CLOCK_SLACK_SECONDS = 0.1


def note_pid(pid: int) -> int:
    """Remember when the helpers first met `pid`, so a recycled pid can be told apart."""
    _first_seen.setdefault(pid, time.time())
    return pid


def _windows_process_created_at(kernel32: Any, handle: int) -> float | None:
    from ctypes import byref, c_void_p, wintypes

    times = [wintypes.FILETIME() for _ in range(4)]
    if not kernel32.GetProcessTimes(c_void_p(handle), *(byref(t) for t in times)):
        return None
    ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    return (ticks - _FILETIME_UNIX_EPOCH) / 1e7


def pid_alive(pid: int) -> bool:
    note_pid(pid)
    seen = _first_seen[pid]
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_uint32()
        kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        created = _windows_process_created_at(kernel32, handle)
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        if created is not None and created > seen + _CLOCK_SLACK_SECONDS:
            return False
        return code.value == 259
    if sys.platform != "linux":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("State:"):
                    return "Z" not in line.split()[1]
    except OSError:
        return False
    return True


async def gone(pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while pid_alive(pid):
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


async def read_pid(path: Path, timeout: float = 10.0) -> int:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return note_pid(int(path.read_text()))
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"no pid in {path}") from None
            await asyncio.sleep(0.05)


class FakeTree:
    """A `ProcessTree` without a process: it "exits" when told to."""

    def __init__(self, pid: int = 4242, survives_kill: bool = False) -> None:
        self.pid = pid
        self.survives_kill = survives_kill
        self.killed = False
        self.closed = False
        self.members: list[int] | None = None
        self._code: int | None = None
        self._exited = asyncio.Event()

    def alive(self) -> bool:
        return self._code is None

    def pids(self) -> list[int]:
        if self._code is not None:
            return []
        return [self.pid] if self.members is None else list(self.members)

    def kill(self) -> None:
        self.killed = True
        if not self.survives_kill:
            self.exit(137)

    def exit(self, code: int) -> None:
        if self._code is None:
            self._code = code
        self._exited.set()

    async def wait(self, timeout: float) -> int | None:
        try:
            await asyncio.wait_for(self._exited.wait(), timeout)
        except asyncio.TimeoutError:
            return None
        return self._code

    def close(self) -> None:
        self.closed = True


class ScanClock:
    """A clock a test moves by hand, in place of the one that ages the kept scan."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def end_group(pid: int) -> None:
    if sys.platform == "win32":
        raise RuntimeError("process groups are a Linux matter here")
    os.killpg(pid, signal.SIGKILL)


def python_path_with(directory: Path) -> str:
    """`PYTHONPATH` that finds modules in `directory` and keeps what is inherited."""
    inherited = os.environ.get("PYTHONPATH")
    return os.pathsep.join(part for part in (str(directory), inherited) if part)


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
    return parse_start_ticks(read_stat(pid))


class TemplateProcess:
    """A running fork template and the supervisor's end of its control socket."""

    def __init__(self, process: subprocess.Popen[bytes], control: socket.socket):
        self.process = process
        self.control = control
        self.ready: dict[str, Any] = {}
        self.pids: list[int] = []
        self._pending: list[dict[str, Any]] = []
        self._buffer = b""

    def _read_event(self, timeout: float) -> dict[str, Any]:
        self.control.settimeout(timeout)
        while b"\n" not in self._buffer:
            chunk = self.control.recv(65536)
            if not chunk:
                raise EOFError("the template closed the control socket")
            self._buffer += chunk
        line, self._buffer = self._buffer.split(b"\n", 1)
        event: dict[str, Any] = json.loads(line)
        if event["event"] == "exit" and event["pid"] in self.pids:
            self.pids.remove(event["pid"])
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

    def send(self, line: bytes) -> None:
        self.control.sendall(line + b"\n")

    def request_fork(self, worker_id: str, pipe: str) -> dict[str, Any]:
        request = {"op": "fork", "workerId": worker_id, "pipe": pipe}
        self.send(json.dumps(request).encode())
        event = self.next_event("forked", "forkFailed")
        if event["event"] == "forked":
            self.pids.append(event["pid"])
        return event

    def fork(self, worker_id: str, pipe: str) -> dict[str, Any]:
        event = self.request_fork(worker_id, pipe)
        assert event["event"] == "forked", event
        return event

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


@contextlib.contextmanager
def running_template(
    log_path: Path,
    env: dict[str, str] | None = None,
    *server_args: str,
    cwd: Path | None = None,
) -> Iterator[TemplateProcess]:
    """Start `uipath server --fork-template` and wait until it reports ready.

    On the way out it closes the control socket, ends the template if it has not
    exited, and ends the process group of every worker it forked.
    """
    parent_end, child_end = socket.socketpair()
    command, tree_env = server_command(
        "--fork-template", "--control-fd", str(child_end.fileno()), *server_args
    )
    process_env = dict(tree_env if tree_env is not None else os.environ)
    process_env.update(env or {})
    with log_path.open("wb") as log:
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
        try:
            template.ready = template.next_event("ready", timeout=120)
            yield template
        finally:
            template.close()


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

HANG_MODULE = """
import time

time.sleep(3600)
"""


def end_process(pid: int) -> None:
    if sys.platform == "win32":
        raise RuntimeError("signals are a Linux matter here")
    os.kill(pid, signal.SIGKILL)


def kill_process(pid: int) -> None:
    if sys.platform == "win32":
        os.kill(pid, signal.SIGTERM)
    else:
        os.kill(pid, signal.SIGKILL)


def group_of(pid: int) -> int:
    if sys.platform == "win32":
        raise RuntimeError("process groups are a Linux matter here")
    return os.getpgid(pid)


async def connect(path: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    if sys.platform == "win32":
        raise RuntimeError("Unix sockets are a Linux matter here")
    return await asyncio.open_unix_connection(path)


async def serve_unix(
    handler: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
    path: str,
) -> asyncio.Server:
    if sys.platform == "win32":
        raise RuntimeError("Unix sockets are a Linux matter here")
    return await asyncio.start_unix_server(handler, path)


@pytest.fixture(autouse=True, scope="session")
def no_default_event_loop() -> None:
    # pytest-asyncio creates the main thread's default loop on demand when none was
    # ever set and never closes it; the next asyncio.run drops it unclosed.
    asyncio.set_event_loop(None)


@pytest.fixture
def fresh_server_state(monkeypatch: pytest.MonkeyPatch) -> None:
    from uipath._cli import _server_core, cli_server_ipc
    from uipath._cli._server_core import _ServerState

    state = _ServerState()
    monkeypatch.setattr(_server_core, "_state", state)
    monkeypatch.setattr(cli_server_ipc, "_state", state)


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def wait_without_yielding(condition: Callable[[], bool], timeout: float = 30.0) -> None:
    """Poll `condition()` on this thread, never yielding to the event loop."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        time.sleep(0.001)


async def until(
    condition: Callable[[], bool | Awaitable[bool]],
    timeout: float = 30.0,
    message: str = "",
) -> None:
    """Wait until `condition()` holds; fail with `message` once `timeout` passes.

    The condition may be a plain function or a coroutine function.
    """
    deadline = time.monotonic() + timeout
    while True:
        holds = condition()
        if inspect.isawaitable(holds):
            holds = await holds
        if holds:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(
                message or f"the condition did not hold within {timeout} seconds"
            )
        await asyncio.sleep(0.01)


JOB_SCRIPT = """
import asyncio
import base64
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass

logger = logging.getLogger("e2e-job")


def outcome_of(action):
    try:
        action()
    except OSError as error:
        return type(error).__name__
    return "ok"


@dataclass
class Input:
    key: str
    mode: str
    seconds: float = 0.0
    lines: int = 0
    mib: int = 0
    name: str = ""
    value: str = ""
    set: bool = False
    names: str = ""
    directory: str = ""
    count: int = 0
    path: str = ""
    pid: int = 0
    method: str = ""


async def sleep(input: Input) -> dict:
    logger.info("%s start pid=%s", input.key, os.getpid())
    await asyncio.sleep(input.seconds)
    logger.info("%s end", input.key)
    return {"pid": os.getpid()}


async def hold(input: Input) -> dict:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)"]
    )
    path = "pids-" + input.key + ".json"
    with open(path + ".tmp", "w") as f:
        json.dump({"worker": os.getpid(), "child": child.pid}, f)
    os.replace(path + ".tmp", path)
    logger.info("%s start pid=%s", input.key, os.getpid())
    try:
        await asyncio.sleep(input.seconds or 600)
    finally:
        child.kill()
    return {"pid": os.getpid()}


def call_pipe(pipe, method, seconds):
    import threading

    from uipath_ipc import IpcClient, NamedPipeClientTransport

    from uipath._cli._server_contract import IPythonRuntimeServer

    async def call():
        client = IpcClient(transport=NamedPipeClientTransport(pipe))
        try:
            proxy = client.get_proxy(IPythonRuntimeServer)
            await asyncio.wait_for(getattr(proxy, method)(), seconds)
            return "answered"
        except Exception as error:
            return type(error).__name__
        finally:
            await client.aclose()

    outcome = []
    thread = threading.Thread(target=lambda: outcome.append(asyncio.run(call())))
    thread.start()
    thread.join()
    return outcome[0]


def reach(pipe):
    import socket

    path = os.path.join(os.environ.get("TMPDIR") or "/tmp", "CoreFxPipe_" + pipe)
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.connect(path)
        return "connected"
    except OSError as error:
        return type(error).__name__
    finally:
        sock.close()


def detach_and_call(pipe, method, seconds, path):
    if os.fork() == 0:
        os.setsid()
        parent = os.getpid()
        if os.fork() == 0:
            deadline = time.monotonic() + 10
            while os.getppid() == parent and time.monotonic() < deadline:
                time.sleep(0.01)
            adopted_by = os.getppid()
            outcome = call_pipe(pipe, method, seconds)
            with open(path + ".tmp", "w") as f:
                json.dump({"outcome": outcome, "pid": os.getpid(), "parent": adopted_by}, f)
            os.replace(path + ".tmp", path)
        os._exit(0)
    os._exit(0)


def keep_socket(socket_path, result):
    import socket

    sock = socket.socket(socket.AF_UNIX)
    sock.connect(socket_path)
    parent = os.getpid()
    if os.fork() != 0:
        os._exit(0)
    while os.getppid() == parent:
        time.sleep(0.01)
    outcome = "silent"
    sock.settimeout(5)
    try:
        sock.sendall(b"x")
        outcome = "reply" if sock.recv(1) else "closed"
    except ConnectionError:
        outcome = "closed"
    except OSError:
        pass
    with open(result + ".tmp", "w") as f:
        f.write(outcome)
    os.replace(result + ".tmp", result)


def main(input: Input) -> dict:
    if input.mode == "ipc_kept":
        result = "kept-" + input.key + ".txt"
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import main; main.keep_socket(%r, %r)" % (input.path, result),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).wait()
        deadline = time.time() + 30
        while not os.path.exists(result):
            if time.time() > deadline:
                raise RuntimeError("the child never reported")
            time.sleep(0.02)
        with open(result) as f:
            return {"outcome": f.read()}
    if input.mode == "ipc":
        reachable = reach(input.name)
        outcome = call_pipe(input.name, input.method, input.seconds or 5)
        return {"reachable": reachable, "outcome": outcome, "pid": os.getpid()}
    if input.mode == "ipc_detached":
        path = "detached-" + input.key + ".txt"
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import main; main.detach_and_call(%r, %r, %r, %r)"
                % (input.name, input.method, input.seconds or 5, path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).wait()
        deadline = time.time() + (input.seconds or 5) + 25
        while not os.path.exists(path):
            if time.time() > deadline:
                raise RuntimeError("the detached process never answered")
            time.sleep(0.02)
        with open(path) as f:
            return json.load(f)
    if input.mode == "own_pipe":
        with open("/proc/self/cmdline", "rb") as f:
            words = f.read().decode().split(chr(0))
        path = "pipe-" + input.key + ".txt"
        with open(path + ".tmp", "w") as f:
            f.write(words[words.index("--ipc-pipe") + 1])
        os.replace(path + ".tmp", path)
        deadline = time.time() + (input.seconds or 120)
        while not os.path.exists("release-" + input.key):
            if time.time() > deadline:
                raise RuntimeError("the job was never released")
            time.sleep(0.02)
        return {"pid": os.getpid()}
    if input.mode == "barrier":
        open(os.path.join(input.directory, input.key), "w").close()
        logger.info("%s start pid=%s", input.key, os.getpid())
        deadline = time.time() + (input.seconds or 60)
        while len(os.listdir(input.directory)) < input.count:
            if time.time() > deadline:
                raise RuntimeError(
                    "%d of %d jobs ran at once"
                    % (len(os.listdir(input.directory)), input.count)
                )
            time.sleep(0.02)
        return {"pid": os.getpid()}
    if input.mode == "gate":
        logger.info("%s start pid=%s", input.key, os.getpid())
        deadline = time.time() + (input.seconds or 120)
        while not os.path.exists("release-" + input.key):
            if time.time() > deadline:
                raise RuntimeError("the job was never released")
            time.sleep(0.02)
        return {"pid": os.getpid()}
    if input.mode == "hook":
        import atexit

        marker = os.path.join(input.directory, "hook-" + input.key)
        atexit.register(lambda: open(marker, "w").write("ran"))
        open(os.path.join(input.directory, "started-" + input.key), "w").close()
        deadline = time.time() + (input.seconds or 120)
        while not os.path.exists("release-" + input.key):
            if time.time() > deadline:
                raise RuntimeError("the job was never released")
            time.sleep(0.02)
        sys.stdout.write("last-" + input.key)
        return {"pid": os.getpid()}
    if input.mode == "buffered":
        from logging.handlers import MemoryHandler

        target = logging.FileHandler("buffered.log")
        buffered = logging.getLogger("e2e-buffered")
        buffered.propagate = False
        buffered.addHandler(MemoryHandler(10, target=target))
        buffered.warning("flushed on worker exit")
        return {"pid": os.getpid()}
    if input.mode == "hold_output":
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=True,
        )
        with open("helper.pid", "w") as f:
            f.write(str(child.pid))
        print("last worker line", flush=True)
        return {"pid": os.getpid()}
    if input.mode == "block":
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(600)"]
        )
        path = "pids-" + input.key + ".json"
        with open(path + ".tmp", "w") as f:
            json.dump({"worker": os.getpid(), "child": child.pid}, f)
        os.replace(path + ".tmp", path)
        logger.info("%s start pid=%s", input.key, os.getpid())
        time.sleep(input.seconds or 600)
        return {"pid": os.getpid()}
    if input.mode == "read":
        return {"outcome": outcome_of(lambda: open(input.path).read())}
    if input.mode == "write":
        return {"outcome": outcome_of(lambda: open(input.path, "w").write("written"))}
    if input.mode == "list":
        return {"outcome": outcome_of(lambda: os.listdir(input.path))}
    if input.mode == "tempfile":
        with tempfile.NamedTemporaryFile(delete=False) as made:
            made.write(b"temporary")
        return {"path": made.name}
    if input.mode == "announce":
        path = "pids-" + input.key + ".json"
        with open(path + ".tmp", "w") as f:
            json.dump({"worker": os.getpid()}, f)
        os.replace(path + ".tmp", path)
        deadline = time.time() + (input.seconds or 120)
        while not os.path.exists("release-" + input.key):
            if time.time() > deadline:
                raise RuntimeError("the job was never released")
            time.sleep(0.02)
        return {"pid": os.getpid()}
    if input.mode == "proc":
        pid = input.pid or os.getppid()
        return {
            "outcome": outcome_of(
                lambda: open("/proc/%d/%s" % (pid, input.name), "rb").read(1)
            ),
            "parent": os.getppid(),
        }
    if input.mode == "signal":
        return {"outcome": outcome_of(lambda: os.kill(input.pid, 0))}
    if input.mode == "exit":
        os._exit(7)
    if input.mode == "chatty":
        for i in range(input.lines):
            logger.info("%s line %d", input.key, i)
        return {"pid": os.getpid()}
    if input.mode == "env":
        if input.set:
            os.environ[input.name] = input.value
            os.makedirs("elsewhere", exist_ok=True)
            os.chdir("elsewhere")
        return {
            "variable": os.environ.get(input.name),
            "cwd": os.getcwd(),
            "pid": os.getpid(),
        }
    if input.mode == "envs":
        return {"variables": {n: os.environ.get(n) for n in input.names.split(",")}}
    if input.mode == "alloc":
        block = bytearray(input.mib * 1024 * 1024)
        for offset in range(0, len(block), 4096):
            block[offset] = 1
        time.sleep(input.seconds)
        return {"size": len(block)}
    if input.mode == "alloc_child":
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, time; "
                "block = bytearray(int(sys.argv[1]) * 1024 * 1024); "
                "[block.__setitem__(i, 1) for i in range(0, len(block), 4096)]; "
                "time.sleep(float(sys.argv[2]))",
                str(input.mib),
                str(input.seconds),
            ]
        )
        path = "pids-" + input.key + ".json"
        with open(path + ".tmp", "w") as f:
            json.dump({"worker": os.getpid(), "child": child.pid}, f)
        os.replace(path + ".tmp", path)
        child.wait()
        return {"pid": os.getpid()}
    if input.mode == "big":
        return {"data": "x" * (input.mib * 1024 * 1024)}
    if input.mode == "token":
        deadline = time.time() + (input.seconds or 60)
        while True:
            payload = os.environ["UNATTENDED_USER_ACCESS_TOKEN"].split(".")[1]
            claims = json.loads(
                base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
            )
            if claims["sub"].startswith("renewed-for-") or time.time() > deadline:
                return {"subject": claims["sub"]}
            time.sleep(0.05)
    if input.mode == "print":
        print("marker-" + input.key, flush=True)
        return {"pid": os.getpid()}
    raise ValueError(input.mode)
"""

TOKEN_ENV = "UNATTENDED_USER_ACCESS_TOKEN"

_ASYNC_MODES = {"sleep", "hold"}


def job_key(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def make_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(JOB_SCRIPT)
    (root / "uipath.json").write_text(
        json.dumps(
            {
                "functions": {
                    "main": "main.py:main",
                    "sleep": "main.py:sleep",
                    "hold": "main.py:hold",
                }
            }
        )
    )
    return root


def release_job(project: Path, key: str) -> None:
    (project / f"release-{key}").write_text("")


def output_path(project: Path, key: str) -> Path:
    return project / f"output-{key}.json"


async def read_pids(project: Path, key: str, timeout: float = 30.0) -> dict[str, int]:
    deadline = time.monotonic() + timeout
    path = project / f"pids-{key}.json"
    while True:
        try:
            return {
                k: note_pid(int(v)) for k, v in json.loads(path.read_text()).items()
            }
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"no pids in {path}") from None
            await asyncio.sleep(0.05)


def coverage_directories() -> list[str]:
    measuring = coverage.Coverage.current()
    if measuring is None:
        return []
    return [os.path.dirname(os.path.abspath(measuring.config.data_file))]


def confined_job(**fields: Any) -> PythonJobSettings:
    writable = [*fields.pop("writablePaths", []), *coverage_directories()]
    return PythonJobSettings(
        confineFileAccess=True, writablePaths=writable or None, **fields
    )


def run_request(
    project: Path,
    key: str,
    mode: str,
    *,
    seconds: float = 0.0,
    stream: bool = True,
    resume_version: int | None = None,
    env: dict[str, str] | None = None,
    job: PythonJobSettings | None = None,
    userVariables: dict[str, str] | None = None,
    **extra: Any,
) -> PythonServerRunRequest:
    input_file = project / f"input-{key}.json"
    input_file.write_text(
        json.dumps({"key": key, "mode": mode, "seconds": seconds, **extra})
    )
    entry = mode if mode in _ASYNC_MODES else "main"
    return PythonServerRunRequest(
        jobKey=key,
        resumeVersion=resume_version,
        command="run",
        args=[
            entry,
            "--input-file",
            str(input_file),
            "--output-file",
            str(output_path(project, key)),
        ],
        workingDirectory=str(project),
        environmentVariables=dict(env or {}),
        streamOutputOverIpc=stream,
        job=job,
        userVariables=dict(userVariables or {}),
    )


def fake_token(subject: str, issued_ago: float, expires_in: float) -> str:
    now = time.time()
    claims = {
        "sub": subject,
        "iat": int(now - issued_ago),
        "exp": int(now + expires_in),
    }

    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}."


class _Callback(IPythonJobApi):
    def __init__(self) -> None:
        self.logs: dict[str, list[str]] = defaultdict(list)
        self.results: dict[str, Any] = {}
        self.token_requests: list[str] = []

    async def SendLog(self, log: PythonJobLogDto) -> None:
        self.logs[log.jobKey].append(log.message)

    async def SetResult(self, result: PythonJobResultDto) -> bool:
        path = result.outputArgumentsFilePath
        if result.outputArguments is None and path and os.path.exists(path):
            with open(path) as f:
                result.outputArguments = json.load(f)
        self.results[result.jobKey] = result
        return True

    async def GetUserAccessToken(self, request: PythonUserAccessTokenRequestDto) -> str:
        self.token_requests.append(request.jobKey)
        return fake_token(f"renewed-for-{request.jobKey}", 0, 3600)


class RecordingClient:
    """What a job executor hosts: it records every job's logs, results and token requests."""

    def __init__(self, pipe_name: str, contract: Any = IPythonRuntimeServer) -> None:
        self._pipe_name = pipe_name
        self._contract = contract
        self._callback = _Callback()
        self._client: IpcClient | None = None
        self.proxy: Any = None

    @property
    def logs(self) -> dict[str, list[str]]:
        return self._callback.logs

    @property
    def results(self) -> dict[str, Any]:
        return self._callback.results

    @property
    def token_requests(self) -> list[str]:
        return self._callback.token_requests

    async def __aenter__(self) -> "RecordingClient":
        deadline = time.monotonic() + 30.0
        while True:
            client = IpcClient(
                transport=NamedPipeClientTransport(self._pipe_name),
                callbacks={IPythonJobApi: self._callback},
                max_message_size=_MAX_MESSAGE_BYTES,
            )
            try:
                proxy: Any = client.get_proxy(self._contract)
                await asyncio.wait_for(
                    proxy.Register(), max(deadline - time.monotonic(), 0.1)
                )
            except Exception:
                await client.aclose()
                if time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.05)
                continue
            self._client = client
            self.proxy = proxy
            return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            await client.aclose()


@dataclass
class SupervisorProcess:
    pipe_name: str
    process: subprocess.Popen[bytes]
    _buffer: list[str]
    _lock: threading.Lock

    def output(self) -> str:
        with self._lock:
            return "".join(self._buffer)


LISTENING_TIMEOUT_SECONDS = 90.0


@contextlib.contextmanager
def running_supervisor(
    *,
    max_jobs: int = 4,
    spares: int = 2,
    env: dict[str, str] | None = None,
    runtime_version: str | None = None,
) -> Iterator[SupervisorProcess]:
    pipe_name = unique_pipe("uipath-e2e")
    command, tree_env = server_command(
        "--ipc-pipe",
        pipe_name,
        "--supervisor",
        "--max-jobs",
        str(max_jobs),
        "--spares",
        str(spares),
    )
    if runtime_version is not None:
        command.extend(["--runtime-version", runtime_version])
    process_env = dict(tree_env if tree_env is not None else os.environ)
    process_env.update(env or {})
    process = subprocess.Popen(
        command,
        env=process_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    buffer: list[str] = []
    lock = threading.Lock()
    listening = threading.Event()
    marker = f"Supervisor listening on pipe '{pipe_name}'"

    def pump() -> None:
        assert process.stdout is not None
        for raw in iter(process.stdout.readline, b""):
            line = raw.decode(errors="replace")
            with lock:
                buffer.append(line)
            if marker in line:
                listening.set()

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    supervisor = SupervisorProcess(pipe_name, process, buffer, lock)
    try:
        deadline = time.monotonic() + LISTENING_TIMEOUT_SECONDS
        while not listening.wait(0.1):
            if process.poll() is not None:
                reader.join(5)
                raise RuntimeError(
                    f"the supervisor exited with {process.returncode} before it "
                    f"listened:\n{supervisor.output()}"
                )
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"the supervisor did not listen within "
                    f"{LISTENING_TIMEOUT_SECONDS}s:\n{supervisor.output()}"
                )
        yield supervisor
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()
        process.wait()
        reader.join(10)
        if not reader.is_alive() and process.stdout is not None:
            process.stdout.close()


def worker_pids_of(supervisor_pid: int) -> list[int]:
    needle = f"uipath-worker-{supervisor_pid}-"
    if sys.platform == "win32":
        query = (
            "Get-CimInstance Win32_Process | Where-Object "
            "{ $_.CommandLine -like ('*uipath-worker-' + '%d' + '-*') } "
            "| ForEach-Object { $_.ProcessId }" % supervisor_pid
        )
        shown = subprocess.run(
            ["powershell", "-NoProfile", "-Command", query],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return [int(line) for line in shown.split()]
    if sys.platform != "linux":
        processes = subprocess.check_output(
            ["ps", "-axww", "-o", "pid=,command="], text=True
        )
        return [int(row.split()[0]) for row in processes.splitlines() if needle in row]
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (
                (entry / "cmdline")
                .read_bytes()
                .replace(b"\x00", b" ")
                .decode(errors="replace")
            )
        except OSError:
            continue
        if needle in command:
            found.append(int(entry.name))
    return found


async def no_workers_of(supervisor_pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while worker_pids_of(supervisor_pid):
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.5)
    return True


def descendants_of(pid: int) -> list[int]:
    parents: dict[int, int] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = stat_fields(read_stat(int(entry.name)))
        except OSError:
            continue
        parents[int(entry.name)] = int(fields[1])
    found: list[int] = []
    frontier = [pid]
    while frontier:
        parent = frontier.pop()
        for child, its_parent in parents.items():
            if its_parent == parent and child not in found:
                found.append(child)
                frontier.append(child)
    return found


def zombie_children_of(pid: int) -> list[int]:
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = stat_fields(read_stat(int(entry.name)))
        except OSError:
            continue
        if fields[0] == "Z" and int(fields[1]) == pid:
            found.append(int(entry.name))
    return found


def template_pids(supervisor: SupervisorProcess) -> list[int]:
    return [
        int(found)
        for found in re.findall(r"fork template ready: pid=(\d+)", supervisor.output())
    ]
