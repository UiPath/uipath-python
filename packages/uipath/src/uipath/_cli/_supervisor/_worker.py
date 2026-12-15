import asyncio
import contextlib
import importlib
import os
import signal
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Callable

from uipath._cli._server_contract import EXIT_CODE_STOPPED, STOP_GRACE_SECONDS

from ._process_tree import pipe_socket_path

if TYPE_CHECKING:
    from uipath_ipc.transport.base import ServerTransport

ATTACH_TIMEOUT_SECONDS = 300.0
_POLL_SECONDS = 0.1
_PARENT_POLL_SECONDS = 0.5
_EXIT_GRACE_SECONDS = STOP_GRACE_SECONDS

WORKER_MODULES = (
    "uipath_ipc",
    "uipath._cli._job_api",
    "uipath._cli._server_core",
    "uipath._cli.cli_server_ipc",
    "uipath._cli._supervisor._output",
    "uipath._cli._supervisor._peers",
)


@contextmanager
def watch_parent_during_preload(parent_pid: int | None) -> Iterator[None]:
    """Cover a Linux worker or template until it can monitor its supervisor.

    Restore the previous signal before serving so the disconnect handler can
    shut down the whole group, including helpers.
    """
    if sys.platform != "linux" or parent_pid is None:
        yield
        return
    import ctypes

    set_death_signal, get_death_signal = 1, 2
    previous = ctypes.c_int()
    libc = ctypes.CDLL(None, use_errno=True)
    armed = (
        libc.prctl(get_death_signal, ctypes.byref(previous), 0, 0, 0) == 0
        and libc.prctl(set_death_signal, signal.SIGKILL, 0, 0, 0) == 0
    )
    try:
        # A parent that exited before registration produces no notification.
        if os.getppid() != parent_pid:
            raise SystemExit(EXIT_CODE_STOPPED)
        yield
    finally:
        if armed and libc.prctl(set_death_signal, previous.value, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Cannot restore parent death signal")


def import_worker_modules() -> None:
    """Import every module a worker needs to serve.

    The fork template calls this once, so a forked worker imports nothing between the
    fork and serving. A module that `serve_worker` or the template's fork step imports
    must be named in `WORKER_MODULES`.
    """
    for name in WORKER_MODULES:
        importlib.import_module(name)


async def _wait_for_attach(
    attached: asyncio.Event, timeout: float, parent: int
) -> bool:
    deadline = time.monotonic() + timeout
    while not attached.is_set():
        # A Windows job object ends an unattached worker with its supervisor; elsewhere
        # nothing else would.
        if sys.platform != "win32" and os.getppid() != parent:
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            await asyncio.wait_for(
                attached.wait(), min(_PARENT_POLL_SECONDS, remaining)
            )
        except asyncio.TimeoutError:
            pass
    return True


def _worker_pipe_rule(supervisor_pid: int) -> Callable[[int | None], str | None]:
    def refusal(pid: int | None) -> str | None:
        if pid is not None and pid > 0 and pid == supervisor_pid:
            return None
        return "only the supervisor may use a worker's pipe"

    return refusal


async def serve_worker(
    pipe_name: str,
    attach_timeout: float = ATTACH_TIMEOUT_SECONDS,
    on_detach: Callable[[], None] | None = None,
    parent_pid: int | None = None,
    single_use: bool = False,
    supervisor_pid: int | None = None,
) -> None:
    """Serve the job contract on a private pipe until the supervisor is gone.

    The supervisor's first call attaches the worker. If none arrives within
    ``attach_timeout``, or its process ends first, the worker returns; after it, the
    worker returns when the supervisor's connection closes. On POSIX, when the
    supervisor's process is gone by then, the worker ends its own process group
    instead, so that nothing a job left there outlives the supervisor. A single-use
    worker always returns: its caller runs the exit hooks, flushes the streams and
    then ends the process and its group.

    Args:
        pipe_name: The pipe to serve on.
        attach_timeout: Seconds to wait for the supervisor's first call.
        on_detach: Called when the supervisor's connection has closed, before the
            server shuts down (shutdown waits for a running job).
        parent_pid: The process whose end ends an unattached worker; None means
            the parent at the time of the call.
        single_use: Whether the worker runs one job only. Its caller ends the
            process and its group after the exit hooks have run, so the worker does
            not end the group itself at detach; and it can confine that job's file
            access.
        supervisor_pid: The only process allowed to connect, on Linux; None allows
            every process of the user. A peer whose pid cannot be read is refused.
    """
    parent = os.getppid() if parent_pid is None else parent_pid

    from uipath_ipc import IpcServer, NamedPipeServerTransport

    from uipath._cli._job_api import _MAX_MESSAGE_BYTES
    from uipath._cli._server_core import _state
    from uipath._cli.cli_server_ipc import IPythonRuntimeServer, PythonRuntimeService

    _state.init()

    socket_path = pipe_socket_path(pipe_name) if single_use else None

    # Attachment is the first call, not the connection count: a count polled
    # between a connect and its drop never sees it, and a probe that only connects
    # must not attach the worker.
    attached = asyncio.Event()

    transport: ServerTransport = NamedPipeServerTransport(pipe_name)
    if supervisor_pid is not None and sys.platform == "linux":
        from ._peers import PeerCheckedTransport

        transport = PeerCheckedTransport(transport, _worker_pipe_rule(supervisor_pid))
    server = IpcServer(
        transport=transport,
        services={
            IPythonRuntimeServer: PythonRuntimeService(
                report_start_failure=True,
                single_use=single_use,
                before_confine=(
                    None if socket_path is None else lambda: _unlink(socket_path)
                ),
            )
        },
        request_timeout=None,
        before_call=lambda call: attached.set(),
        max_message_size=_MAX_MESSAGE_BYTES,
    )
    async with server:
        if not await _wait_for_attach(attached, attach_timeout, parent):
            return
        while server.connection_count > 0:
            await asyncio.sleep(_POLL_SECONDS)
        if on_detach is not None:
            on_detach()
        if not single_use and sys.platform != "win32" and os.getppid() != parent:
            _end_own_tree()


def _unlink(path: str) -> None:
    # A confined worker may not remove files outside its rule set, and closing the
    # listener unlinks its socket file. Removed in advance, the later unlinks find
    # nothing to do; the supervisor's open connection is not affected.
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


def _end_own_tree() -> None:
    if sys.platform != "win32" and os.getpgid(0) == os.getpid():
        os.killpg(os.getpid(), signal.SIGKILL)
    os._exit(EXIT_CODE_STOPPED)


def _exit_even_if_a_job_is_stuck() -> None:
    # Interpreter shutdown joins the job's thread, so a job blocked in a call that
    # cannot be interrupted would otherwise outlive the supervisor.
    timer = threading.Timer(_EXIT_GRACE_SECONDS, _end_own_tree)
    timer.daemon = True
    timer.start()


def run_worker(
    pipe_name: str,
    parent_pid: int | None = None,
    single_use: bool = False,
    supervisor_pid: int | None = None,
) -> None:
    """Run ``serve_worker`` on the event loop the platform needs.

    Args:
        pipe_name: The pipe to serve on.
        parent_pid: The supervisor's pid; None means the current parent.
        single_use: Whether the worker runs one job only, as a forked worker does.
        supervisor_pid: The only process allowed to connect, on Linux; None allows
            every process of the user.
    """
    coro = serve_worker(
        pipe_name,
        on_detach=_exit_even_if_a_job_is_stuck,
        parent_pid=parent_pid,
        single_use=single_use,
        supervisor_pid=supervisor_pid,
    )
    if sys.platform == "win32":  # pragma: no cover
        with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
            runner.run(coro)
    else:
        asyncio.run(coro)
