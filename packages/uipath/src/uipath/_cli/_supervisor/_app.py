"""The supervisor process: owns the pipe and the job table, never runs job code."""

import asyncio
import contextlib
import functools
import logging
import os
import signal
import sys
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from uipath_ipc.transport.base import ServerTransport

from uipath._cli._job_api import _MAX_MESSAGE_BYTES
from uipath._cli._server_admission import Admission
from uipath._cli._server_contract import (
    RUNTIME_VERSION_ENV,
    IPythonRuntimeServer,
    runtime_version,
)
from uipath._cli._utils._console import ConsoleLogger

from ._config import SupervisorConfig
from ._fork import ForkFactory, TemplateGone, TemplateNotForkSafe
from ._output import OutputHub
from ._peers import (
    PeerCheckedTransport,
    become_subreaper,
    reap_adopted,
    trace_ancestry,
)
from ._pool import Worker, WorkerFactory, WorkerPool
from ._process_tree import is_own_process
from ._resources import memory_supported, private_bytes
from ._service import SupervisorService
from ._spawn import SpawnFactory

console = ConsoleLogger()
logger = logging.getLogger(__name__)

_LOGGER_NAME = "uipath._cli._supervisor"
_REAP_INTERVAL_SECONDS = 5.0
_INSIDE = "it runs inside this server"
_UNTRACED = "its process could not be traced"
_UNIDENTIFIED = "its process could not be identified"


class PipeUnavailable(RuntimeError):
    """The pipe could not be served."""


def fork_supported() -> bool:
    """Whether this platform can fork workers from a template."""
    return sys.platform == "linux"


class _ForkOrSpawnFactory:
    """Forks workers from a template, and spawns them once the template is unusable."""

    def __init__(
        self, output: OutputHub, worker_environment: Mapping[str, str] | None = None
    ) -> None:
        self._fork = ForkFactory(output, worker_environment)
        self._spawn = SpawnFactory(output, worker_environment)
        self._active: WorkerFactory = self._fork
        self._spawn_start: asyncio.Future[None] | None = None
        self.model = self._fork.model
        self.reusable = self._fork.reusable

    async def start(self) -> None:
        try:
            await self._fork.start()
        except (TemplateNotForkSafe, TemplateGone) as error:
            await self._fall_back(str(error))
        if self._active is self._spawn:
            await self._start_spawn()

    async def create(self) -> Worker:
        if self._active is self._fork:
            try:
                return await self._fork.create()
            except TemplateGone as error:
                await self._fall_back(str(error))
        await self._start_spawn()
        return await self._spawn.create()

    async def aclose(self) -> None:
        await _close_all(self._fork.aclose, self._spawn.aclose)

    async def _fall_back(self, reason: str) -> None:
        if self._active is self._spawn:
            return
        self._active = self._spawn
        self.model = self._spawn.model
        self.reusable = self._spawn.reusable
        logger.warning(
            "Forked workers are unavailable (%s); using spare workers", reason
        )
        try:
            await self._fork.aclose()
        except Exception:
            logger.warning("Closing the fork factory failed", exc_info=True)

    async def _start_spawn(self) -> None:
        if self._spawn_start is None:
            self._spawn_start = asyncio.ensure_future(self._spawn.start())
        await asyncio.shield(self._spawn_start)


async def create_source(config: SupervisorConfig, output: OutputHub) -> WorkerPool:
    """Create the pool the service takes its workers from.

    Args:
        config: The supervisor's settings.
        output: Where the workers' output goes.

    Returns:
        A pool whose workers are forked from a template or spawned, according to the
        platform and `config.worker_model`; not yet started.
    """
    factory: WorkerFactory
    if fork_supported() and config.worker_model in ("auto", "fork"):
        factory = _ForkOrSpawnFactory(output, config.worker_environment)
    else:
        if config.worker_model == "fork":
            console.warning(
                "Forked workers need Linux, so the server is using spare workers."
            )
        factory = SpawnFactory(output, config.worker_environment)
    return WorkerPool(factory, config.spares, config.reuse_limit)


class _SupervisorPipeRule:
    """Serves the supervisor and the processes it can show to be outside the server."""

    def __init__(self) -> None:
        self._refusal = _UNTRACED

    def __call__(self, pid: int | None) -> bool:
        me = os.getpid()
        if pid == me:
            return True
        # The kernel reports pid 0 for a peer in a pid namespace this process cannot see.
        if pid is None or pid <= 0:
            self._refusal = _UNIDENTIFIED
            return False
        # pid 1 roots the process tree, so it is inside the server only as the server itself.
        if pid == 1:
            return True
        verdict = trace_ancestry(pid, me)
        if verdict == "outside":
            return True
        self._refusal = _INSIDE if verdict == "inside" else _UNTRACED
        return False

    def describe(self, pid: int | None) -> str:
        return self._refusal


def _guard_pipe(transport: ServerTransport) -> ServerTransport:
    rule = _SupervisorPipeRule()
    return PeerCheckedTransport(transport, rule, rule.describe)


def _adopt_orphans() -> "asyncio.Task[None] | None":
    if sys.platform != "linux":
        return None
    if not become_subreaper():
        logger.warning(
            "The server cannot adopt orphaned processes: a process whose parents "
            "inside the server have ended is adopted elsewhere and is served as one "
            "outside it"
        )
        return None
    return asyncio.create_task(_reap_orphans())


def _new_pipe_server(pipe_name: str, service: SupervisorService) -> Any:
    from uipath_ipc import IpcServer, NamedPipeServerTransport

    transport: ServerTransport = NamedPipeServerTransport(pipe_name)
    if sys.platform == "linux":
        transport = _guard_pipe(transport)
    return IpcServer(
        transport=transport,
        services={IPythonRuntimeServer: service},
        request_timeout=None,
        max_message_size=_MAX_MESSAGE_BYTES,
    )


async def _reap_orphans() -> None:
    while True:
        await asyncio.sleep(_REAP_INTERVAL_SECONDS)
        try:
            reap_adopted(is_own_process)
        except Exception:
            logger.warning("Reaping adopted processes failed", exc_info=True)


async def _close_all(*steps: Any) -> None:
    failure: BaseException | None = None
    for step in steps:
        if step is None:
            continue
        try:
            await step()
        except BaseException as error:
            if failure is None:
                failure = error
    if failure is not None:
        raise failure


@contextlib.contextmanager
def _cancel_on_sigterm() -> Iterator[Callable[[], bool]]:
    """Cancel the running task on the first SIGTERM, outside Windows.

    Yields:
        A function telling whether SIGTERM was what cancelled the task.
    """
    fired = False
    if sys.platform == "win32":  # pragma: no cover
        yield lambda: fired
        return
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    def on_sigterm() -> None:
        # Cleanup runs under the cancellation, so a repeated signal must not cut it short.
        nonlocal fired
        if fired or task is None:
            return
        fired = True
        task.cancel()

    previous = signal.getsignal(signal.SIGTERM)
    try:
        loop.add_signal_handler(signal.SIGTERM, on_sigterm)
    except (NotImplementedError, RuntimeError, ValueError):
        yield lambda: fired
        return
    try:
        yield lambda: fired
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        if previous not in (None, signal.SIG_DFL):
            signal.signal(signal.SIGTERM, previous)


async def start_supervisor(config: SupervisorConfig) -> None:
    """Serve the runtime contract on the pipe, running each job on a worker.

    Returns normally after a SIGTERM, once everything it started is closed.

    Args:
        config: The supervisor's settings.

    Raises:
        WorkerUnavailable: When the pool cannot create its spare workers.
        PipeUnavailable: When the pipe cannot be served.
    """
    with _cancel_on_sigterm() as terminated:
        try:
            await _serve(config)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if not terminated() or task is None:
                raise
            task.uncancel()
            console.info("Shutting down")


async def _serve(config: SupervisorConfig) -> None:
    from dataclasses import replace

    if config.worker_environment:
        logging.getLogger(_LOGGER_NAME).info(
            "Worker-only settings: %s", ", ".join(sorted(config.worker_environment))
        )
    version = runtime_version()
    config = replace(
        config,
        worker_environment={**config.worker_environment, RUNTIME_VERSION_ENV: version},
    )
    hub = OutputHub()
    pool: WorkerPool | None = None
    service: SupervisorService | None = None
    server: Any = None
    reaper: asyncio.Task[None] | None = None
    try:
        reaper = _adopt_orphans()
        pool = await create_source(config, hub)
        await pool.start()
        service = SupervisorService(
            pool,
            config.max_jobs,
            stop_timeout=config.stop_timeout,
            admission=Admission(version),
            memory=private_bytes if memory_supported() else None,
        )
        server = _new_pipe_server(config.pipe_name, service)
        try:
            await server.start()
        except Exception as error:
            raise PipeUnavailable(
                f"Cannot serve pipe '{config.pipe_name}': {error}"
            ) from error
        print(
            f"Supervisor listening on pipe '{config.pipe_name}' "
            f"({pool.model} workers, up to {config.max_jobs} jobs at once)",
            flush=True,
        )
        await server.serve_forever()
    finally:
        await _close_all(
            server and server.aclose,
            service and service.aclose,
            pool and pool.aclose,
            hub.aclose,
            reaper and functools.partial(_stop, reaper),
        )


async def _stop(task: "asyncio.Task[None]") -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _show_supervisor_logs() -> None:
    logger = logging.getLogger(_LOGGER_NAME)
    if logger.hasHandlers():
        if logger.getEffectiveLevel() > logging.INFO:
            logger.setLevel(logging.INFO)
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def run_supervisor(config: SupervisorConfig) -> None:
    """Drive ``start_supervisor`` on the event loop the platform needs.

    Args:
        config: The supervisor's settings.
    """
    _show_supervisor_logs()
    coro = start_supervisor(config)
    try:
        if sys.platform == "win32":  # pragma: no cover
            with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
                runner.run(coro)
        else:
            asyncio.run(coro)
    except KeyboardInterrupt:
        console.info("Shutting down")
