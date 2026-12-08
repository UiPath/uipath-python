"""The supervisor process: owns the pipe and the job table, never runs job code."""

import asyncio
import logging
import sys
from typing import Any

from uipath._cli._job_api import _MAX_MESSAGE_BYTES
from uipath._cli._server_contract import IPythonRuntimeServer
from uipath._cli._utils._console import ConsoleLogger

from ._config import SupervisorConfig
from ._output import OutputHub
from ._pool import WorkerPool
from ._service import SupervisorService
from ._spawn import SpawnFactory

console = ConsoleLogger()

_LOGGER_NAME = "uipath._cli._supervisor"


class PipeUnavailable(RuntimeError):
    """The pipe could not be served."""


async def create_source(config: SupervisorConfig, output: OutputHub) -> WorkerPool:
    """Create the pool the service takes its workers from.

    Args:
        config: The supervisor's settings.
        output: Where the workers' output goes.

    Returns:
        A pool of spawned workers, not yet started.
    """
    return WorkerPool(SpawnFactory(output), config.spares, config.reuse_limit)


def _new_pipe_server(pipe_name: str, service: SupervisorService) -> Any:
    from uipath_ipc import IpcServer, NamedPipeServerTransport

    return IpcServer(
        transport=NamedPipeServerTransport(pipe_name),
        services={IPythonRuntimeServer: service},
        request_timeout=None,
        max_message_size=_MAX_MESSAGE_BYTES,
    )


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


async def start_supervisor(config: SupervisorConfig) -> None:
    """Serve the runtime contract on the pipe, running each job on a worker.

    Args:
        config: The supervisor's settings.

    Raises:
        WorkerUnavailable: When the pool cannot create its spare workers.
        PipeUnavailable: When the pipe cannot be served.
    """
    hub = OutputHub()
    pool: WorkerPool | None = None
    service: SupervisorService | None = None
    server: Any = None
    try:
        pool = await create_source(config, hub)
        await pool.start()
        service = SupervisorService(
            pool, config.max_jobs, stop_timeout=config.stop_timeout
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
        )


def _show_supervisor_logs() -> None:
    logger = logging.getLogger(_LOGGER_NAME)
    if logger.handlers or logging.getLogger().handlers:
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
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
                runner.run(coro)
        else:
            asyncio.run(coro)
    except KeyboardInterrupt:
        console.info("Shutting down")
