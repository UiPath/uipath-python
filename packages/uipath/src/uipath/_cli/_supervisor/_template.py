"""The fork template of the supervised server (Linux only).

It imports the preload once and then forks one worker per request from the supervisor.
It must stay a process that only imports: a thread or an open connection held here is
copied, broken, into every worker.
"""

import atexit
import contextlib
import gc
import json
import logging
import os
import select
import signal
import socket
import sys
import time
import traceback
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from ._linux_proc import parse_start_ticks, read_stat
from ._process_tree import normalize_exit_code
from ._worker import (
    WORKER_MODULES,
    import_worker_modules,
    run_worker,
    watch_parent_during_preload,
)

NOT_FORK_SAFE_GROUP = "uipath.preload.not_fork_safe"
NOT_FORK_SAFE_ENV = "UIPATH_SERVER_NOT_FORK_SAFE_MODULES"

_REAP_INTERVAL_SECONDS = 0.1


def not_fork_safe_modules(*, strict: bool = False) -> frozenset[str]:
    """Preload modules the template must not import.

    Args:
        strict: Fail the preload check if a provider cannot supply its exclusions.
            Template startup logs the failure and continues.

    Returns:
        The names returned by every `uipath.preload.not_fork_safe` entry point plus
        those in the comma-separated `UIPATH_SERVER_NOT_FORK_SAFE_MODULES`.
    """
    from ..cli_server import preload_provider_modules

    names = preload_provider_modules(NOT_FORK_SAFE_GROUP, strict=strict)
    raw = os.environ.get(NOT_FORK_SAFE_ENV, "")
    names.update(name.strip() for name in raw.split(",") if name.strip())
    return frozenset(names)


@dataclass(frozen=True)
class ForkBlocker:
    """One condition that stops the template from forking.

    Attributes:
        kind: "threads_and_sockets", "excluded_modules" or "sigchld".
        threads: The native threads the template holds.
        sockets: The open sockets, not counting the control socket.
        modules: The loaded modules marked not fork safe.
    """

    kind: Literal["threads_and_sockets", "excluded_modules", "sigchld"]
    threads: object = None
    sockets: object = None
    modules: list[str] = field(default_factory=list)

    @property
    def message(self) -> str:
        """The sentence that says what failed."""
        if self.kind == "sigchld":
            return "the preload changed the SIGCHLD handler"
        if self.kind == "threads_and_sockets":
            return (
                f"the fork template holds {self.threads} threads and "
                f"{self.sockets} open sockets after the preload"
            )
        return "the fork template loaded modules marked not fork safe: " + ", ".join(
            self.modules
        )


def can_reap_workers() -> bool:
    """The template must retain control of its workers' exit statuses."""
    return sys.platform != "linux" or signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL


def fork_blockers(
    threads: object,
    sockets: object,
    excluded_loaded: list[str],
    *,
    can_reap: bool = True,
) -> list[ForkBlocker]:
    """What stops the template from forking, from what it reports after the preload.

    Args:
        threads: The number of native threads the template holds.
        sockets: The number of open sockets, not counting the control socket.
        excluded_loaded: The modules marked not fork safe that are loaded.
        can_reap: Whether the template can wait for its own children.

    Returns:
        One blocker per failed condition; empty when the template may fork.
    """
    blockers: list[ForkBlocker] = []
    if not can_reap:
        blockers.append(ForkBlocker("sigchld"))
    if threads != 1 or sockets != 0:
        blockers.append(ForkBlocker("threads_and_sockets", threads, sockets))
    if excluded_loaded:
        blockers.append(ForkBlocker("excluded_modules", modules=list(excluded_loaded)))
    return blockers


def template_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """The environment the template runs with: `environ` plus its own defaults."""
    env = dict(environ)
    env.setdefault("OPENBLAS_NUM_THREADS", "1")
    return env


def loaded_excluded(excluded: frozenset[str]) -> list[str]:
    """The excluded modules that are loaded in this process, sorted."""
    return sorted(name for name in excluded if name in sys.modules)


def reseed_after_fork() -> None:
    """Give a forked worker its own numpy random stream, if numpy is loaded."""
    numpy = sys.modules.get("numpy")
    if numpy is not None:
        numpy.random.seed()


def _native_thread_count() -> int:
    return len(os.listdir("/proc/self/task"))


def _open_sockets(control_fd: int) -> int:
    count = 0
    for name in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            continue
        if target.startswith("socket:") and int(name) != control_fd:
            count += 1
    return count


def _start_ticks(pid: int) -> int:
    return parse_start_ticks(read_stat(pid))


def _send(control: socket.socket, event: dict[str, Any]) -> None:
    control.sendall(json.dumps(event).encode() + b"\n")


def _reap(control: socket.socket, children: set[int]) -> None:
    if sys.platform != "linux":
        raise RuntimeError("The fork template runs on Linux only")
    for pid in sorted(children):
        try:
            exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            children.discard(pid)
            continue
        if exited is None:
            continue
        # Until it is reaped the worker's pid, and so its group id, cannot be reused:
        # this is the last moment the group can be ended safely.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)
        _, status = os.waitpid(pid, 0)
        children.discard(pid)
        _send(
            control,
            {
                "event": "exit",
                "pid": pid,
                "exitCode": normalize_exit_code(os.waitstatus_to_exitcode(status)),
            },
        )


def _exit_worker(code: int, template_pid: int) -> None:
    # os._exit keeps the worker from unwinding into the template's loop; the exit
    # hooks are run by hand so telemetry and log handlers still flush.
    try:
        atexit._run_exitfuncs()
    except Exception:
        traceback.print_exc()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    # With the template gone nothing else ends what a job left in this group.
    if sys.platform == "linux" and os.getppid() != template_pid:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpid(), signal.SIGKILL)
    os._exit(code)


def _reset_exit_handlers() -> None:
    # The template owns callbacks installed during preload. Only run worker
    # callbacks, including shutdown for logging handlers created after fork.
    atexit._clear()
    logging._handlerList.clear()  # type: ignore[attr-defined]
    atexit.register(logging.shutdown)


def _fork_worker(
    control: socket.socket,
    children: set[int],
    request: dict[str, Any],
    output_socket: str | None,
    supervisor_pid: int | None = None,
) -> None:
    if sys.platform != "linux":
        raise RuntimeError("The fork template runs on Linux only")
    worker_id = request["workerId"]
    template_pid = os.getpid()
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        pid = os.fork()
    except OSError as error:
        _send(
            control, {"event": "forkFailed", "workerId": worker_id, "error": str(error)}
        )
        return
    if pid == 0:
        code = 1
        try:
            _reset_exit_handlers()
            control.close()
            os.setsid()
            if output_socket is not None:
                from ._output import connect_output

                connect_output(output_socket, worker_id)
            reseed_after_fork()
            run_worker(
                request["pipe"],
                parent_pid=template_pid,
                single_use=True,
                supervisor_pid=supervisor_pid,
            )
            code = 0
        except SystemExit as exit_request:
            if exit_request.code is None:
                code = 0
            elif isinstance(exit_request.code, int):
                code = exit_request.code
        except BaseException:
            traceback.print_exc()
        finally:
            _exit_worker(code, template_pid)
    children.add(pid)
    _send(
        control,
        {
            "event": "forked",
            "workerId": worker_id,
            "pid": pid,
            "startTicks": _start_ticks(pid),
        },
    )


def run_template(
    control_fd: int, output_socket: str | None, parent_pid: int | None = None
) -> None:
    """Preload, report readiness, then fork a worker for each request on ``control_fd``.

    Args:
        control_fd: A connected socket to the supervisor; the template ends when it
            closes.
        output_socket: The hub's output socket that forked workers send their output
            to; None leaves their output where it is.
        parent_pid: Supervisor to watch until the control socket is served.
    """
    if sys.platform != "linux":
        raise RuntimeError("The fork template runs on Linux only")
    supervisor_pid = os.getppid()
    with socket.socket(fileno=control_fd) as control:
        # pass_fds made this inheritable for the launch. Keep it out of helpers
        # started by runtime initialization and preload providers.
        control.set_inheritable(False)
        with watch_parent_during_preload(parent_pid):
            from uipath._cli import _ensure_runtime_initialized

            _ensure_runtime_initialized()
            started = time.perf_counter()
            excluded_loaded = _preload()
            preload_seconds = round(time.perf_counter() - started, 2)
        try:
            _serve(
                control,
                control_fd,
                output_socket,
                preload_seconds,
                excluded_loaded,
                supervisor_pid,
            )
        except ConnectionError:
            return


def _preload() -> list[str]:
    from uipath._cli.cli_server import preload_modules

    excluded = not_fork_safe_modules()
    preload_modules(skip=excluded)
    import_worker_modules()
    gc.collect()
    # Keeps the preloaded objects out of the collector, so workers do not copy their pages.
    gc.freeze()
    return loaded_excluded(excluded)


def _serve(
    control: socket.socket,
    control_fd: int,
    output_socket: str | None,
    preload_seconds: float,
    excluded_loaded: list[str],
    supervisor_pid: int,
) -> None:
    if sys.platform != "linux":
        raise RuntimeError("The fork template runs on Linux only")
    _send(
        control,
        {
            "event": "ready",
            "pid": os.getpid(),
            "canReap": can_reap_workers(),
            "threads": _native_thread_count(),
            "sockets": _open_sockets(control_fd),
            "preloadSeconds": preload_seconds,
            "excludedLoaded": excluded_loaded,
            "workerModulesLoaded": all(name in sys.modules for name in WORKER_MODULES),
        },
    )

    children: set[int] = set()
    buffer = b""
    poller = select.poll()
    poller.register(control, select.POLLIN)
    while True:
        readable = poller.poll(_REAP_INTERVAL_SECONDS * 1000)
        _reap(control, children)
        if not readable:
            continue
        chunk = control.recv(65536)
        if not chunk:
            return
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            request = _parse_request(line)
            if request is None:
                continue
            if request["op"] == "stop":
                _stop_child(children, request["pid"], request["startTicks"])
            else:
                _fork_worker(control, children, request, output_socket, supervisor_pid)


def _stop_child(children: set[int], pid: int, start_ticks: int) -> None:
    # This loop is the only waiter. No PID can be reused between the identity
    # check and the signal, even if the child has just exited.
    if sys.platform != "linux" or pid not in children:
        return
    with contextlib.suppress(OSError, ValueError, IndexError):
        if _start_ticks(pid) == start_ticks:
            # _reap ends the whole group before collecting the exit status.
            os.kill(pid, signal.SIGKILL)


def _parse_request(line: bytes) -> dict[str, Any] | None:
    try:
        request = json.loads(line)
        if not isinstance(request, dict):
            raise ValueError("the request is not an object")
        if request.get("op") == "stop":
            if any(type(request.get(key)) is not int for key in ("pid", "startTicks")):
                raise ValueError("the stop request has no worker identity")
            return request
        if request.get("op") != "fork":
            return None
        for key in ("workerId", "pipe"):
            if not isinstance(request.get(key), str):
                raise ValueError(f"the request has no {key}")
    except ValueError as error:
        print(f"fork template: skipped a bad request ({error})", file=sys.stderr)
        sys.stderr.flush()
        return None
    return request
