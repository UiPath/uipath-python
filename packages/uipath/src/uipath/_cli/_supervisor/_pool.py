"""A pool of warm worker processes: hand one to each job, then retire or reuse it."""

import asyncio
import contextlib
import logging
import os
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Protocol

from uipath._cli._job_api import _MAX_MESSAGE_BYTES, IPythonJobApi
from uipath._cli._server_contract import Capability, IPythonRuntimeServer

from ._process_tree import ProcessTree, remove_stale_pipe

logger = logging.getLogger(__name__)

WORKER_START_TIMEOUT_SECONDS = 300.0
PROCESS_READS_PER_WORKER = 2
RETIRE_GRACE_SECONDS = 10.0
IDLE_WORKER_SECONDS = 60.0
OUTPUT_DRAIN_SECONDS = 1.0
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

    async def GetUserAccessToken(self, request: Any) -> Any:
        """Forward a token request and return the client's reply as it is.

        Raises:
            RuntimeError: When there is no target.
        """
        target = self.target
        if target is None:
            raise RuntimeError("No client is attached to this job")
        return await target.GetUserAccessToken(request)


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
    ready_since: float = 0.0
    capabilities: frozenset[str] = frozenset()
    # A slow probe can outlive an assignment, including across worker reuse.
    read_slots: threading.BoundedSemaphore = field(
        default_factory=lambda: threading.BoundedSemaphore(PROCESS_READS_PER_WORKER),
        init=False,
        repr=False,
        compare=False,
    )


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


async def _register_and_describe(proxy: Any) -> frozenset[str]:
    await proxy.Register()
    info = await proxy.GetServerInfo()
    return frozenset(info.capabilities or ())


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
                capabilities = await asyncio.wait_for(
                    _register_and_describe(proxy),
                    min(_ATTEMPT_TIMEOUT_SECONDS, remaining),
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
    worker.capabilities = capabilities
    worker.label = f"worker {worker.worker_id}"


async def read_output_to_end(tree: ProcessTree) -> None:
    """Give a spawned tree's output up to `OUTPUT_DRAIN_SECONDS` to be read to its end.

    Closing the tree discards whatever was not read yet, which would lose the last lines
    of a worker that died. A tree without an `output` of its own returns at once.
    """
    output = getattr(tree, "output", None)
    if not isinstance(output, asyncio.StreamReader):
        return

    async def reached_end() -> None:
        while not output.at_eof():
            await asyncio.sleep(0.01)

    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(reached_end(), OUTPUT_DRAIN_SECONDS)


async def detach(worker: Worker) -> None:
    """Close the connection to a worker, which is its cue to exit. Never raises."""
    client = worker.client
    worker.client = worker.proxy = None
    if client is not None:
        with contextlib.suppress(Exception):
            await client.aclose()


class WorkerPool:
    """Keeps idle workers ready, hands one to each caller and takes it back."""

    def __init__(
        self,
        factory: WorkerFactory,
        spares: int,
        reuse_limit: int,
        *,
        idle_seconds: float = IDLE_WORKER_SECONDS,
    ) -> None:
        """Create a pool.

        Args:
            factory: Where workers come from.
            spares: How many idle workers to keep ready.
            reuse_limit: Jobs after which a reusable worker is retired.
            idle_seconds: How long a ready worker may sit idle before it is retired,
                when more than `spares` workers are ready. The workers kept are the
                most recently used ones.
        """
        self._factory = factory
        self._spares = spares
        self._reuse_limit = reuse_limit
        self._idle_seconds = idle_seconds
        self._trim_timer: asyncio.TimerHandle | None = None
        self._ready: deque[Worker] = deque()
        self._waiters: deque[asyncio.Future[Worker]] = deque()
        self._creating: set[asyncio.Task[None]] = set()
        self._retiring: set[asyncio.Task[None]] = set()
        self._starting: asyncio.Future[None] | None = None
        self._closed = False
        self._worker_capabilities: frozenset[str] = frozenset()

    @property
    def model(self) -> str:
        """The factory's worker model, read at each access."""
        return self._factory.model

    @property
    def ready_count(self) -> int:
        """The number of idle, ready workers whose process is alive."""
        return sum(1 for worker in self._ready if worker.tree.alive())

    @property
    def worker_capabilities(self) -> frozenset[str]:
        """The capabilities that the newest worker and every ready worker list.

        A capability that only some of the workers able to take a job list is not
        reported. With no worker created yet the set is empty.
        """
        capabilities = self._worker_capabilities
        # The factory switches models before the first spawned worker attaches.
        # The last fork's capabilities can outlive that switch.
        if self.model != "fork":
            capabilities = capabilities - {Capability.FILE_CONFINEMENT}
        for worker in self._ready:
            if worker.tree.alive():
                capabilities = capabilities & worker.capabilities
        return capabilities

    async def start(self) -> None:
        """Start the factory and wait until the spares are ready.

        With no spares one worker is still created, so that its capabilities are
        known when this returns; it is retired like any ready worker above the
        spares once it has been idle for `idle_seconds`.

        Raises:
            WorkerUnavailable: When a spare cannot be created.
        """
        await self._factory.start()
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
        # A worker on its final assignment needs no before/after reuse checks.
        if not self._factory.reusable or worker.jobs_run >= self._reuse_limit:
            worker.single_use = True
        self._balance()
        return worker

    def release(self, worker: Worker, clean: bool) -> None:
        """Take a worker back after its job. Never blocks.

        Args:
            worker: The worker that was handed out.
            clean: Whether the job left the worker fit for another job.
        """
        worker.relay.target = None
        if clean and not self._closed and not worker.single_use and worker.tree.alive():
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
        self._cancel_trim_timer()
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
            worker = self._ready.pop()
            if worker.tree.alive():
                return worker
            self._retire(worker)
        return None

    def _give_back(self, worker: Worker) -> None:
        if self._closed:
            self._retire(worker)
        else:
            self._offer(worker)
            self._schedule_trim()

    def _offer(self, worker: Worker) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(worker)
                return
        worker.ready_since = asyncio.get_running_loop().time()
        self._ready.append(worker)

    def _cancel_trim_timer(self) -> None:
        if self._trim_timer is not None:
            self._trim_timer.cancel()
            self._trim_timer = None

    def _trim_idle(self) -> None:
        self._trim_timer = None
        now = asyncio.get_running_loop().time()
        while (
            len(self._ready) > self._spares
            and now - self._ready[0].ready_since >= self._idle_seconds
        ):
            self._retire(self._ready.popleft())
        self._schedule_trim()

    def _schedule_trim(self) -> None:
        self._cancel_trim_timer()
        if self._closed or len(self._ready) <= self._spares:
            return
        loop = asyncio.get_running_loop()
        expiry = self._ready[0].ready_since + self._idle_seconds
        self._trim_timer = loop.call_at(expiry, self._trim_idle)

    def _balance(self) -> None:
        if self._closed:
            return
        # _take_ready stops at the newest live worker. Older spares may have
        # exited since we last checked, even if every acquisition succeeds.
        for _ in range(len(self._ready)):
            worker = self._ready.popleft()
            if worker.tree.alive():
                self._ready.append(worker)
            else:
                self._retire(worker)
        # Even with no spares, startup needs a live worker to report capabilities.
        target = self._spares
        if self._starting is not None and not self._starting.done():
            target = max(target, 1)
            if len(self._ready) >= target:
                self._starting.set_result(None)
        self._schedule_trim()
        missing = target + len(self._waiters) - len(self._ready) - len(self._creating)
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
        self._worker_capabilities = worker.capabilities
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
        waiting = [waiter for waiter in self._waiters if not waiter.done()]
        if len(self._creating) < len(waiting):
            self._waiters.remove(waiting[0])
            waiting[0].set_exception(unavailable)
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
            code = await tree.wait(RETIRE_GRACE_SECONDS)
            if code is None:
                tree.kill()
                await tree.wait(_KILL_CONFIRM_SECONDS)
            else:
                logger.info(
                    "Worker %s (pid %s) exited with code %s",
                    worker.worker_id,
                    tree.pid,
                    code,
                )
        except Exception:
            logger.warning(
                "Failed to retire worker %s", worker.worker_id, exc_info=True
            )
        finally:
            try:
                await read_output_to_end(tree)
            finally:
                try:
                    tree.close()
                    remove_stale_pipe(worker.pipe_name)
                except Exception:
                    logger.warning(
                        "Failed to clean up worker %s", worker.worker_id, exc_info=True
                    )
                worker.relay.target = None
