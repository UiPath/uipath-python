"""The Python job-api IPC contract and the glue that routes a job's logs and result over it."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import threading
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future
from concurrent.futures import wait as _futures_wait
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, TypeGuard

logger = logging.getLogger(__name__)

# Generous on purpose, and a ceiling rather than a delay: a healthy peer acks in under a millisecond,
# so these only elapse when something is already wrong. Nothing throttles emit, so a chatty job can
# leave thousands of sends in flight at teardown -- a peer that is merely slow, not dead, still needs
# time to drain them, and the tail is the part of a log worth having.
_SET_RESULT_TIMEOUT_S = 120.0
_LOG_FLUSH_TIMEOUT_S = 120.0
_IPC_REQUEST_TIMEOUT_S = 120.0
# Inbound frame cap. uipath-ipc defaults to 2 MB, but every .NET server on this contract already
# accepts 30 (PythonJobApiServer, IpcServerDefaults), so matching keeps the pair symmetric.
_MAX_MESSAGE_BYTES = 30 * 1024 * 1024

_NO_IPC_LOGGERS = ("uipath_ipc", __name__)


class LogLevel(IntEnum):
    """Log-level wire values."""

    TRACE = 0
    DEBUG = 1
    INFORMATION = 2
    WARNING = 3
    ERROR = 4
    CRITICAL = 5
    NONE = 6


class ExecutorJobStatus(IntEnum):
    """Job-status wire values."""

    RUNNING = 1
    FAULTED = 2
    SUCCESSFUL = 3
    STOPPED = 4
    SUSPENDED = 5


@dataclass
class PythonJobLogDto:
    """A log entry; field names are the wire keys (do not rename)."""

    jobKey: str
    resumeVersion: int | None = None
    message: str = ""
    logLevel: int = LogLevel.INFORMATION.value


@dataclass
class PythonUserAccessTokenRequestDto:
    """A token request; field names are the wire keys (do not rename)."""

    jobKey: str
    resumeVersion: int | None = None
    scopes: str | None = None


@dataclass
class JobExecutorError:
    """A result error; field names are the wire keys (do not rename)."""

    code: str | None = None
    title: str | None = None
    detail: str | None = None
    category: str | None = None
    status: int | None = None


@dataclass
class PythonJobResultDto:
    """The final result; field names are the wire keys (do not rename)."""

    jobKey: str
    resumeVersion: int | None = None
    status: int = ExecutorJobStatus.SUCCESSFUL.value
    outputArguments: Any = None
    outputArgumentsFilePath: str | None = None
    info: str | None = None
    error: JobExecutorError | None = None


class IPythonJobApi(ABC):
    """The Python job-api contract: logs + the final result. The class name is the endpoint key."""

    @abstractmethod
    async def SendLog(self, log: PythonJobLogDto) -> None:
        """Forward one log entry."""

    @abstractmethod
    async def SetResult(self, result: PythonJobResultDto) -> bool:
        """Submit the final result."""

    # Not abstract, so existing implementers still instantiate; the IPC proxy never runs the body.
    async def GetUserAccessToken(self, request: PythonUserAccessTokenRequestDto) -> str:
        """Request a user access token for the job; empty scopes means the job's default scopes."""
        raise NotImplementedError


def _to_log_level(levelno: int) -> int:
    if levelno >= logging.CRITICAL:
        return LogLevel.CRITICAL
    if levelno >= logging.ERROR:
        return LogLevel.ERROR
    if levelno >= logging.WARNING:
        return LogLevel.WARNING
    if levelno >= logging.INFO:
        return LogLevel.INFORMATION
    if levelno >= logging.DEBUG:
        return LogLevel.DEBUG
    return LogLevel.TRACE


_EXECUTOR_STATUS: dict[str, int] = {
    "successful": ExecutorJobStatus.SUCCESSFUL.value,
    "faulted": ExecutorJobStatus.FAULTED.value,
    # Defensive only: the runtime delivers a result for SUCCESSFUL and FAULTED alone, and the peer
    # resolves a suspended job from output.json (resume triggers never cross the wire).
    "suspended": ExecutorJobStatus.SUSPENDED.value,
    "stopped": ExecutorJobStatus.STOPPED.value,
}


def _to_result_dto(
    job_key: str,
    resume_version: int | None,
    result: Any,
    output_arguments_file_path: str,
) -> PythonJobResultDto:
    error = None
    if result is not None and getattr(result, "error", None) is not None:
        category = result.error.category
        error = JobExecutorError(
            code=result.error.code,
            title=result.error.title,
            detail=result.error.detail,
            category=getattr(category, "value", category),
            status=result.error.status,
        )
    raw_status = getattr(result, "status", None)
    status_key = str(getattr(raw_status, "value", raw_status) or "successful").lower()
    return PythonJobResultDto(
        jobKey=job_key,
        resumeVersion=resume_version,
        # A status this build does not know must not be reported as a success.
        status=_EXECUTOR_STATUS.get(status_key, ExecutorJobStatus.FAULTED.value),
        outputArgumentsFilePath=output_arguments_file_path,
        error=error,
    )


def _write_original_stderr(text: str) -> None:
    stream = sys.__stderr__
    if stream is None:
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except Exception:
        pass


def _to_original_stderr(handler: logging.Handler, record: logging.LogRecord) -> None:
    _write_original_stderr(handler.format(record))


class _IpcLogHandler(logging.Handler):
    """Forwards each log record to the callback."""

    def __init__(
        self,
        job_key: str,
        resume_version: int | None,
        callback: Any,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        super().__init__()
        self._job_key = job_key
        self._resume_version = resume_version
        self._callback = callback
        self._loop = loop
        self._pending: set[Future[object]] = set()
        self._pending_lock = threading.Lock()
        self._reported_failure = False

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(_NO_IPC_LOGGERS):
            _to_original_stderr(self, record)
            return
        try:
            dto = PythonJobLogDto(
                jobKey=self._job_key,
                resumeVersion=self._resume_version,
                message=self.format(record),
                logLevel=_to_log_level(record.levelno),
            )
            future = asyncio.run_coroutine_threadsafe(
                self._callback.SendLog(dto), self._loop
            )
            with self._pending_lock:
                self._pending.add(future)
            future.add_done_callback(self._settled)
        except Exception:
            self.handleError(record)

    def _settled(self, future: "Future[object]") -> None:
        with self._pending_lock:
            self._pending.discard(future)
        try:
            error: BaseException | None = future.exception()
        except BaseException as e:  # cancelled
            error = e
        if error is None:
            return
        with self._pending_lock:
            first = not self._reported_failure
            self._reported_failure = True
        if first:
            # Once per handler: a broken channel fails every later send too.
            _write_original_stderr(
                f"uipath: job logs are no longer reaching the handler ({error!r}); "
                "further log-delivery errors for this job are suppressed."
            )

    def _snapshot(self) -> "list[Future[object]]":
        with self._pending_lock:
            return list(self._pending)

    def flush_pending(self, timeout: float = _LOG_FLUSH_TIMEOUT_S) -> None:
        # Blocks; only safe off the sink loop's own thread.
        pending = self._snapshot()
        if pending:
            _futures_wait(pending, timeout=timeout)

    async def aflush_pending(self, timeout: float = _LOG_FLUSH_TIMEOUT_S) -> None:
        pending = self._snapshot()
        if not pending:
            return
        await asyncio.wait([asyncio.wrap_future(f) for f in pending], timeout=timeout)


def install_runtime_sinks(
    job_key: str,
    resume_version: int | None,
    callback: Any,
    loop: asyncio.AbstractEventLoop,
) -> "_IpcLogHandler | None":
    """Install the log + result sinks, forwarding to ``callback`` on ``loop``.

    ``loop`` must run on a different thread than the one the sinks are invoked on, or the result ack
    deadlocks. Raises if this runtime has no sinks to install into.
    """
    try:
        from uipath.runtime.output_sinks import (
            set_log_handler,
            set_result_sink,
        )
    except ImportError as e:
        # The caller has already stopped watching execution.log on our promise, so falling back to
        # it would lose the whole job's output in silence.
        raise RuntimeError(
            "This uipath-runtime has no output sinks, so job logs cannot be streamed over IPC. "
            "Install uipath-runtime>=0.13.5."
        ) from e

    handler = _IpcLogHandler(job_key, resume_version, callback, loop)
    handler.setFormatter(logging.Formatter("%(message)s"))

    def _result_sink(result: Any, output_arguments_file_path: str) -> None:
        dto = _to_result_dto(
            job_key, resume_version, result, output_arguments_file_path
        )
        try:
            future = asyncio.run_coroutine_threadsafe(callback.SetResult(dto), loop)
            if future.result(timeout=_SET_RESULT_TIMEOUT_S) is False:
                logger.error(
                    "The handler rejected the job result (SetResult returned false)"
                )
        except Exception:
            logger.exception("Failed to deliver job result over IPC (SetResult)")

    set_log_handler(handler)
    set_result_sink(_result_sink)
    return handler


def clear_runtime_sinks() -> None:
    """Clear the installed sinks."""
    try:
        from uipath.runtime.output_sinks import set_log_handler, set_result_sink
    except ImportError:
        return
    set_log_handler(None)
    set_result_sink(None)


def _stop_loop_thread(
    loop: asyncio.AbstractEventLoop, thread: threading.Thread, timeout: float
) -> None:
    # Never raise here: a wedged thread leaves the loop running, and close() would mask the job's outcome.
    try:
        loop.call_soon_threadsafe(loop.stop)
    except Exception:
        pass
    thread.join(timeout=timeout)
    if thread.is_alive():
        return
    try:
        loop.close()
    except Exception:
        pass


def _new_ipc_event_loop() -> asyncio.AbstractEventLoop:
    """A fresh event loop for the connection's thread (Proactor on Windows, required for named pipes)."""
    if sys.platform == "win32":
        return asyncio.ProactorEventLoop()
    return asyncio.new_event_loop()


class _HandlerIpcConnection:
    """An IPC client on its own loop/thread, so the synchronous result ack can't deadlock the job's loop."""

    def __init__(
        self,
        client: Any,
        loop: asyncio.AbstractEventLoop,
        thread: threading.Thread,
        log_handler: "_IpcLogHandler | None" = None,
        uninstall_access_token: Callable[[], None] | None = None,
    ) -> None:
        self._client = client
        self._loop = loop
        self._thread = thread
        self._log_handler = log_handler
        self._uninstall_access_token = uninstall_access_token

    def _shutdown(self) -> None:
        """Close the client and stop its loop/thread."""
        if self._uninstall_access_token is not None:
            self._uninstall_access_token()
        if self._log_handler is not None:
            self._log_handler.flush_pending()
        try:
            asyncio.run_coroutine_threadsafe(self._client.aclose(), self._loop).result(
                timeout=_SET_RESULT_TIMEOUT_S
            )
        except Exception:
            pass
        _stop_loop_thread(self._loop, self._thread, _SET_RESULT_TIMEOUT_S)


def install_access_token_requests(
    job_key: str,
    resume_version: int | None,
    callback: Any,
    loop: asyncio.AbstractEventLoop,
) -> Callable[[], None]:
    """Answer the job's access token requests over ``callback`` on ``loop``; returns the uninstall function."""
    from uipath.platform.common._job_access_token import install_job_access_token

    def request(scopes: str | None) -> "Future[Any]":
        if _runs_on(loop):
            raise RuntimeError(
                "An access token was requested on the thread that runs the job's IPC "
                "connection, where it would block the host's answer. Request it from "
                "another thread, or await the async version of the call."
            )
        dto = PythonUserAccessTokenRequestDto(
            jobKey=job_key, resumeVersion=resume_version, scopes=scopes
        )
        return asyncio.run_coroutine_threadsafe(callback.GetUserAccessToken(dto), loop)

    return install_job_access_token(job_key, request)


def _runs_on(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


def is_wire_job_key(job_key: str | None) -> TypeGuard[str]:
    """The peer types the job key as a Guid, and routes nothing for one it can't match."""
    try:
        parsed = uuid.UUID(str(job_key))
    except ValueError:
        return False
    # All-zeros is Guid's default, so it is the one unusable value a caller reaches by omission.
    return parsed.int != 0


def connect_handler_ipc(
    pipe: str,
    job_key: str | None,
    resume_version: int | None,
) -> _HandlerIpcConnection:
    """Dial ``pipe`` on a dedicated loop/thread and install the sinks (see ``_HandlerIpcConnection``).

    The job's code gets its access token over the same connection.
    """
    if not is_wire_job_key(job_key):
        raise RuntimeError(
            f"--handler-ipc-pipe needs UIPATH_JOB_KEY to be a job key; got {job_key!r}."
        )

    from uipath_ipc import IpcClient, NamedPipeClientTransport

    loop = _new_ipc_event_loop()
    thread = threading.Thread(
        target=loop.run_forever, name="uipath-handler-ipc", daemon=True
    )
    thread.start()

    async def _build() -> Any:
        transport = NamedPipeClientTransport(pipe)
        # Dial now: execution.log is already suppressed, so a dead pipe would lose every line in silence.
        try:
            _, writer = await transport.connect()
        except Exception as e:
            raise RuntimeError(
                f"Could not reach the handler IPC pipe {pipe!r}: {e}"
            ) from e
        writer.close()
        client = IpcClient(
            transport=transport,
            request_timeout=_IPC_REQUEST_TIMEOUT_S,
            max_message_size=_MAX_MESSAGE_BYTES,
        )
        proxy = client.get_proxy(IPythonJobApi)  # type: ignore[type-abstract]
        return client, proxy

    try:
        client, proxy = asyncio.run_coroutine_threadsafe(_build(), loop).result(
            timeout=_SET_RESULT_TIMEOUT_S
        )
    except BaseException:
        _stop_loop_thread(loop, thread, _SET_RESULT_TIMEOUT_S)
        raise
    # Install in the caller's context: the sinks are contextvars, read in the job's own context at teardown.
    handler = install_runtime_sinks(job_key, resume_version, proxy, loop)
    uninstall_access_token = install_access_token_requests(
        job_key, resume_version, proxy, loop
    )
    return _HandlerIpcConnection(client, loop, thread, handler, uninstall_access_token)


async def disconnect_handler_ipc(conn: _HandlerIpcConnection) -> None:
    """Clear the sinks and tear down the connection."""
    clear_runtime_sinks()
    await asyncio.to_thread(conn._shutdown)


@contextlib.asynccontextmanager
async def handler_ipc_connection(
    pipe: str | None,
    job_key: str | None,
    resume_version: int | None,
) -> AsyncIterator[Any]:
    """Connect (if ``pipe`` is set) and always disconnect on exit; yields the connection or None."""
    conn = (
        connect_handler_ipc(pipe, job_key, resume_version) if pipe is not None else None
    )
    try:
        yield conn
    finally:
        if conn is not None:
            await disconnect_handler_ipc(conn)
