"""A pool of warm worker processes: hand one to each job, then retire or reuse it."""

import asyncio
import contextlib
import logging
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Protocol

from uipath._cli._job_api import _MAX_MESSAGE_BYTES, IPythonJobApi
from uipath._cli._server_contract import IPythonRuntimeServer

from ._process_tree import ProcessTree, remove_stale_pipe

logger = logging.getLogger(__name__)

WORKER_START_TIMEOUT_SECONDS = 300.0
RETIRE_GRACE_SECONDS = 10.0
_KILL_CONFIRM_SECONDS = 5.0
_ATTEMPT_TIMEOUT_SECONDS = 10.0
_ATTACH_RETRY_SECONDS = 0.05


class JobApiRelay:
    """Hosts `IPythonJobApi` towards one worker and forwards to the job's client.

    Attributes:
        target: The client's `IPythonJobApi` callback, or None between jobs.
    """

    def __init__(self) -> None:
        """Create a relay without a target."""
        self.target: Any = None

    async def SendLog(self, log: Any) -> None:
        """Forward a log record; dropped when there is no target."""
        target = self.target
        if target is not None:
            await target.SendLog(log)

    async def SetResult(self, result: Any) -> bool:
        """Forward the job result; False when there is no target."""
        target = self.target
        if target is None:
            return False
        return bool(await target.SetResult(result))

    async def GetUserAccessToken(self, request: Any) -> str:
        """Forward a token request.

        Raises:
            RuntimeError: When there is no target.
        """
        target = self.target
        if target is None:
            raise RuntimeError("No client is attached to this job")
        return str(await target.GetUserAccessToken(request))


@dataclass
class Worker:
    """One worker process and the supervisor's connection to it."""

    worker_id: str
    pipe_name: str
    tree: ProcessTree
    relay: JobApiRelay = field(default_factory=JobApiRelay)
    client: Any = None
    proxy: Any = None
    jobs_run: int = 0
    label: str = ""
    single_use: bool = False


class WorkerUnavailable(RuntimeError):
    """No worker could be provided."""


class WorkerFactory(Protocol):
    """Makes workers for a pool.

    Attributes:
        model: "fork" or "spawn".
        reusable: Whether a worker may run a second job.
    """

    model: str
    reusable: bool

    async def start(self) -> None:
        """Prepare to create workers."""
        ...

    async def create(self) -> Worker:
        """Create a new, attached worker; raises when that fails."""
        ...

    async def aclose(self) -> None:
        """Release whatever the factory holds."""
        ...


def new_worker_identity() -> tuple[str, str]:
    """Return a new worker id and the private pipe name for it."""
    worker_id = uuid.uuid4().hex[:12]
    return worker_id, f"uipath-worker-{os.getpid()}-{worker_id}"


async def attach(worker: Worker, timeout: float = WORKER_START_TIMEOUT_SECONDS) -> None:
    """Connect to a worker's private pipe, waiting for it to start serving.

    Args:
        worker: The worker to connect to.
        timeout: Seconds to wait for the worker to answer.

    Raises:
        RuntimeError: When the worker's process exits while waiting.
        TimeoutError: When the worker does not answer within `timeout`.
    """
    from uipath_ipc import IpcClient, NamedPipeClientTransport

    client = IpcClient(
        transport=NamedPipeClientTransport(worker.pipe_name),
        callbacks={IPythonJobApi: worker.relay},
        request_timeout=None,
        max_message_size=_MAX_MESSAGE_BYTES,
    )
    proxy: Any = client.get_proxy(IPythonRuntimeServer)  # type: ignore[type-abstract]
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    try:
        while True:
            if not worker.tree.alive():
                raise RuntimeError(
                    f"Worker {worker.worker_id} exited before it started serving"
                ) from last_error
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Worker {worker.worker_id} did not start serving within "
                    f"{timeout:g}s"
                ) from last_error
            try:
                await asyncio.wait_for(
                    proxy.Register(), min(_ATTEMPT_TIMEOUT_SECONDS, remaining)
                )
                break
            except Exception as e:
                last_error = e
                await asyncio.sleep(_ATTACH_RETRY_SECONDS)
    except BaseException:
        with contextlib.suppress(Exception):
            await client.aclose()
        raise
    worker.client, worker.proxy = client, proxy
    worker.label = f"worker {worker.worker_id}"


async def detach(worker: Worker) -> None:
    """Close the connection to a worker, which is its cue to exit. Never raises."""
    client = worker.client
    worker.client = worker.proxy = None
    if client is not None:
        with contextlib.suppress(Exception):
            await client.aclose()


class WorkerPool:
    """Keeps idle workers ready, hands one to each caller and takes it back."""

    def __init__(self, factory: WorkerFactory, spares: int, reuse_limit: int) -> None:
        """Create a pool.

        Args:
            factory: Where workers come from.
            spares: How many idle workers to keep ready.
            reuse_limit: Jobs after which a reusable worker is retired.
        """
        self._factory = factory
        self._spares = spares
        self._reuse_limit = reuse_limit
        self._ready: deque[Worker] = deque()
        self._waiters: deque[asyncio.Future[Worker]] = deque()
        self._creating: set[asyncio.Task[None]] = set()
        self._retiring: set[asyncio.Task[None]] = set()
        self._starting: asyncio.Future[None] | None = None
        self._closed = False

    @property
    def model(self) -> str:
        """The factory's worker model, read at each access."""
        return self._factory.model

    @property
    def ready_count(self) -> int:
        """The number of idle, ready workers."""
        return len(self._ready)

    async def start(self) -> None:
        """Start the factory and wait until the spares are ready.

        Raises:
            WorkerUnavailable: When a spare cannot be created.
        """
        await self._factory.start()
        if self._spares <= 0:
            return
        self._starting = asyncio.get_running_loop().create_future()
        self._balance()
        await self._starting

    async def acquire(self) -> Worker:
        """Hand out a ready worker, waiting for the first one that becomes ready.

        Returns:
            An attached worker whose `jobs_run` has been incremented.

        Raises:
            WorkerUnavailable: When the pool is closed or a creation failed.
        """
        if self._closed:
            raise WorkerUnavailable("the worker pool is closed")
        worker = self._take_ready()
        if worker is None:
            waiter: asyncio.Future[Worker] = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            self._balance()
            try:
                worker = await waiter
            except asyncio.CancelledError:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                if (
                    waiter.done()
                    and not waiter.cancelled()
                    and waiter.exception() is None
                ):
                    self._give_back(waiter.result())
                raise
        worker.jobs_run += 1
        self._balance()
        return worker

    def release(self, worker: Worker, clean: bool) -> None:
        """Take a worker back after its job. Never blocks.

        Args:
            worker: The worker that was handed out.
            clean: Whether the job left the worker fit for another job.
        """
        worker.relay.target = None
        if (
            clean
            and not self._closed
            and self._factory.reusable
            and not worker.single_use
            and worker.tree.alive()
            and worker.jobs_run < self._reuse_limit
        ):
            worker.label = f"worker {worker.worker_id}"
            self._offer(worker)
        else:
            self._retire(worker)
        self._balance()

    async def aclose(self) -> None:
        """End every worker, fail the waiting callers and close the factory."""
        if self._closed:
            return
        self._closed = True
        closed = WorkerUnavailable("the worker pool is closed")
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_exception(closed)
        if self._starting is not None and not self._starting.done():
            self._starting.set_exception(closed)
        creating = list(self._creating)
        for task in creating:
            task.cancel()
        await asyncio.gather(*creating, return_exceptions=True)
        while self._ready:
            self._retire(self._ready.popleft())
        while self._retiring:
            await asyncio.gather(*list(self._retiring), return_exceptions=True)
        await self._factory.aclose()

    def _take_ready(self) -> Worker | None:
        while self._ready:
            worker = self._ready.popleft()
            if worker.tree.alive():
                return worker
            self._retire(worker)
        return None

    def _give_back(self, worker: Worker) -> None:
        if self._closed:
            self._retire(worker)
        else:
            self._offer(worker)

    def _offer(self, worker: Worker) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(worker)
                return
        self._ready.append(worker)
        self._check_started()

    def _check_started(self) -> None:
        if (
            self._starting is not None
            and not self._starting.done()
            and len(self._ready) >= self._spares
        ):
            self._starting.set_result(None)

    def _balance(self) -> None:
        if self._closed:
            return
        missing = (
            self._spares + len(self._waiters) - len(self._ready) - len(self._creating)
        )
        for _ in range(missing):
            task = asyncio.ensure_future(self._create())
            self._creating.add(task)

    async def _create(self) -> None:
        task = asyncio.current_task()
        try:
            worker = await self._factory.create()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._creating.discard(task)  # type: ignore[arg-type]
            self._creation_failed(error)
            return
        self._creating.discard(task)  # type: ignore[arg-type]
        if self._closed:
            self._retire(worker)
            return
        if not worker.tree.alive():
            self._retire(worker)
            self._creation_failed(
                RuntimeError(f"Worker {worker.worker_id} exited right after it started")
            )
            return
        self._offer(worker)
        self._balance()

    def _creation_failed(self, error: Exception) -> None:
        unavailable = WorkerUnavailable(f"could not create a worker: {error}")
        unavailable.__cause__ = error
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_exception(unavailable)
                return
        logger.warning("Could not create a spare worker: %s", error)
        if self._starting is not None and not self._starting.done():
            self._starting.set_exception(unavailable)

    def _retire(self, worker: Worker) -> None:
        task = asyncio.ensure_future(self._retire_worker(worker))
        self._retiring.add(task)
        task.add_done_callback(self._retiring.discard)

    async def _retire_worker(self, worker: Worker) -> None:
        tree = worker.tree
        try:
            await detach(worker)
            if await tree.wait(RETIRE_GRACE_SECONDS) is None:
                tree.kill()
                await tree.wait(_KILL_CONFIRM_SECONDS)
        except Exception:
            logger.warning(
                "Failed to retire worker %s", worker.worker_id, exc_info=True
            )
        finally:
            try:
                tree.close()
                remove_stale_pipe(worker.pipe_name)
            except Exception:
                logger.warning(
                    "Failed to clean up worker %s", worker.worker_id, exc_info=True
                )
            worker.relay.target = None
