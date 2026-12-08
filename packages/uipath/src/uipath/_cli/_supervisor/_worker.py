import asyncio
import os
import signal
import sys
import threading
from typing import Callable

from uipath._cli._server_contract import EXIT_CODE_STOPPED, STOP_GRACE_SECONDS

ATTACH_TIMEOUT_SECONDS = 300.0
_POLL_SECONDS = 0.1
_EXIT_GRACE_SECONDS = STOP_GRACE_SECONDS


async def serve_worker(
    pipe_name: str,
    attach_timeout: float = ATTACH_TIMEOUT_SECONDS,
    on_detach: Callable[[], None] | None = None,
) -> None:
    """Serve the job contract on a private pipe until the supervisor is gone.

    The supervisor's first call attaches the worker. If none arrives within
    ``attach_timeout`` the worker returns; after it, the worker returns when the
    supervisor's connection closes.

    Args:
        pipe_name: The pipe to serve on.
        attach_timeout: Seconds to wait for the supervisor's first call.
        on_detach: Called when the supervisor's connection has closed, before the
            server shuts down (shutdown waits for a running job).
    """
    from uipath_ipc import IpcServer, NamedPipeServerTransport

    from uipath._cli._job_api import _MAX_MESSAGE_BYTES
    from uipath._cli._server_core import _state
    from uipath._cli.cli_server_ipc import IPythonRuntimeServer, PythonRuntimeService

    _state.init()

    # Attachment is the first call, not the connection count: a supervisor that
    # dies right after connecting would otherwise go unnoticed.
    attached = asyncio.Event()

    server = IpcServer(
        transport=NamedPipeServerTransport(pipe_name),
        services={IPythonRuntimeServer: PythonRuntimeService()},
        request_timeout=None,
        before_call=lambda call: attached.set(),
        max_message_size=_MAX_MESSAGE_BYTES,
    )
    async with server:
        try:
            await asyncio.wait_for(attached.wait(), attach_timeout)
        except asyncio.TimeoutError:
            return
        while server.connection_count > 0:
            await asyncio.sleep(_POLL_SECONDS)
        if on_detach is not None:
            on_detach()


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


def run_worker(pipe_name: str) -> None:
    """Run ``serve_worker`` on the event loop the platform needs.

    Args:
        pipe_name: The pipe to serve on.
    """
    coro = serve_worker(pipe_name, on_detach=_exit_even_if_a_job_is_stuck)
    if sys.platform == "win32":
        with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
            runner.run(coro)
    else:
        asyncio.run(coro)
