"""The service the supervisor exposes: it runs each job on a worker of its own."""

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from uipath._cli._job_api import IPythonJobApi
from uipath._cli._server_admission import Admission
from uipath._cli._server_contract import (
    EARLY_STOP_TTL_SECONDS,
    EXIT_CODE_BUSY,
    EXIT_CODE_MEMORY_LIMIT,
    EXIT_CODE_STOPPED,
    PROTOCOL_VERSION,
    Capability,
    IPythonRuntimeServer,
    JobEndReason,
    PythonJobUsage,
    PythonServerInfo,
    PythonServerRunJobResult,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
    reason_for_exit_code,
    run_id,
    runtime_version,
)
from uipath._cli._server_job_settings import malformed_job

from ._config import COOPERATIVE_STOP_TIMEOUT_SECONDS, KILL_CONFIRM_SECONDS
from ._pool import Worker
from ._process_tree import forget_process_scan
from ._resources import MEMORY_POLL_SECONDS

logger = logging.getLogger(__name__)

CRASH_EXIT_WAIT_SECONDS = 5.0

_JobKey = tuple[str, int | None]
_MIB = 1024 * 1024


class WorkerSource(Protocol):
    """Where the service gets its workers; `WorkerPool` satisfies it."""

    @property
    def model(self) -> str:
        """The worker model, "fork" or "spawn"."""
        ...

    @property
    def ready_count(self) -> int:
        """The number of idle, ready workers."""
        ...

    async def acquire(self) -> Worker:
        """Hand out a worker."""
        ...

    def release(self, worker: Worker, clean: bool) -> None:
        """Take a worker back."""
        ...


@dataclass
class _Job:
    request: PythonServerRunRequest
    table_key: _JobKey
    worker: Worker | None = None
    acquiring: "asyncio.Future[Worker] | None" = None
    call: "asyncio.Future[PythonServerRunJobResult] | None" = None
    stop_requested: bool = False
    killed: bool = False
    released: bool = False
    started_at: float | None = None
    peak_bytes: int | None = None
    over_limit: str | None = None
    ending: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)


def _read_outcome(call: "asyncio.Future[Any]") -> None:
    if not call.cancelled():
        call.exception()


def _stopped() -> PythonServerRunJobResult:
    return PythonServerRunJobResult(
        EXIT_CODE_STOPPED, "Stopped on request", JobEndReason.STOPPED
    )


def _killed() -> PythonServerRunJobResult:
    return PythonServerRunJobResult(
        EXIT_CODE_STOPPED, "Killed on request", JobEndReason.KILLED
    )


def _failed(error: str) -> PythonServerRunJobResult:
    return PythonServerRunJobResult(1, error, JobEndReason.FAILED)


class SupervisorService(IPythonRuntimeServer):
    """`IPythonRuntimeServer` that runs every job on a worker process of its own."""

    def __init__(
        self,
        source: WorkerSource,
        max_jobs: int,
        *,
        stop_timeout: float = COOPERATIVE_STOP_TIMEOUT_SECONDS,
        kill_confirm: float = KILL_CONFIRM_SECONDS,
        admission: Admission | None = None,
        memory: Callable[[Iterable[int]], int | None] | None = None,
        memory_poll_seconds: float = MEMORY_POLL_SECONDS,
    ) -> None:
        """Create the service.

        Args:
            source: Where workers come from.
            max_jobs: How many jobs may run at once.
            stop_timeout: Seconds a worker has to answer a graceful stop.
            kill_confirm: Seconds a killed worker has to be seen exiting.
            admission: The check applied to every request; None checks nothing.
            memory: Measures the private bytes of a set of processes; None means
                memory is neither sampled nor limited.
            memory_poll_seconds: Seconds between two samples of a running job.
        """
        self._memory = memory
        self._memory_poll_seconds = memory_poll_seconds
        self._admission = admission
        self._source = source
        self._max_jobs = max_jobs
        self._stop_timeout = stop_timeout
        self._kill_confirm = kill_confirm
        self._jobs: dict[_JobKey, _Job] = {}
        self._early_stops: dict[_JobKey, float] = {}
        self._sequences: set[asyncio.Task[None]] = set()
        self._closing = False

    async def Register(self, message: Any = None) -> bool:
        """Prove the connection is up."""
        return True

    async def GetServerInfo(self) -> PythonServerInfo:
        """Describe the server, its capacity and what it runs now."""
        running = len(self._jobs)
        return PythonServerInfo(
            protocolVersion=PROTOCOL_VERSION,
            runtimeVersion=runtime_version(),
            workerModel=self._source.model,
            maxConcurrentJobs=self._max_jobs,
            runningJobs=running,
            readyWorkers=min(self._source.ready_count, self._max_jobs - running),
            capabilities=[
                Capability.COMPLETION_REASON,
                Capability.CONCURRENT_JOBS,
                Capability.FORCE_STOP,
                Capability.TYPED_JOB,
                *([Capability.MEMORY_LIMIT] if self._memory is not None else []),
                Capability.USAGE,
            ],
        )

    async def RunJob(
        self, request: PythonServerRunRequest, *, message: Any = None
    ) -> PythonServerRunJobResult:
        """Run a job on a worker and report how it ended."""
        malformed = malformed_job(request)
        if malformed is not None:
            return malformed
        if self._admission is not None:
            refusal = self._admission.refusal(request)
            if refusal is not None:
                logger.warning(
                    "Refused job %s: %s",
                    run_id(request.jobKey, request.resumeVersion),
                    refusal.reason,
                )
                return refusal
        if self._closing:
            return _failed("The server is shutting down")
        key = (request.jobKey, request.resumeVersion)
        name = run_id(request.jobKey, request.resumeVersion)
        if request.jobKey and self._take_early_stop(key):
            return _stopped()
        if request.jobKey and key in self._jobs:
            return _failed(f"Job {name} is already running")
        if len(self._jobs) >= self._max_jobs:
            return PythonServerRunJobResult(
                EXIT_CODE_BUSY,
                f"The server is at capacity ({self._max_jobs} jobs)",
                JobEndReason.BUSY,
            )
        if self._admission is not None:
            self._admission.admit(request)
        table_key = key if request.jobKey else (uuid.uuid4().hex, None)
        job = _Job(request, table_key)
        self._jobs[table_key] = job
        try:
            try:
                acquired = await self._acquire(job, name)
                if isinstance(acquired, PythonServerRunJobResult):
                    self._finish(job, clean=True)
                    return acquired
                return await self._run(job, acquired, name, message)
            except Exception as error:
                failure = await self._fail_unexpectedly(job, name, error)
                return self._with_usage(job, failure)
        except asyncio.CancelledError:
            if job.worker is None:
                self._finish(job, clean=True)
                raise
            await self._hand_off(job)
            raise

    async def StopJob(self, request: PythonServerStopJobRequest) -> bool:
        """Stop a job; True once it has ended or is known to be stopping."""
        key = (request.jobKey, request.resumeVersion)
        logger.debug(
            "StopJob for %s (force=%s)",
            run_id(request.jobKey, request.resumeVersion),
            request.forceStop,
        )
        job = self._jobs.get(key)
        if job is None:
            now = time.monotonic()
            self._early_stops = {
                k: expiry for k, expiry in self._early_stops.items() if expiry > now
            }
            self._early_stops[key] = now + EARLY_STOP_TTL_SECONDS
            return True
        job.stop_requested = True
        worker = job.worker
        if worker is None:
            if job.acquiring is not None:
                job.acquiring.cancel()
            return True
        if not request.forceStop and await self._stop_gracefully(job, worker):
            return True
        if job.finished.is_set():
            return True
        return await self._kill(job, worker)

    async def aclose(self) -> None:
        """Refuse new jobs, kill every job at once and wait until all have ended."""
        self._closing = True
        jobs = list(self._jobs.values())
        for job in jobs:
            job.stop_requested = True
            if job.acquiring is not None:
                job.acquiring.cancel()
            elif job.worker is not None:
                self._kill_now(job, job.worker)
        await asyncio.gather(*(job.finished.wait() for job in jobs))
        await asyncio.gather(*list(self._sequences), return_exceptions=True)

    def _take_early_stop(self, key: _JobKey) -> bool:
        expiry = self._early_stops.pop(key, None)
        return expiry is not None and expiry > time.monotonic()

    async def _acquire(self, job: _Job, name: str) -> Worker | PythonServerRunJobResult:
        pending = asyncio.ensure_future(self._source.acquire())
        job.acquiring = pending
        try:
            await asyncio.wait({pending})
        except asyncio.CancelledError:
            if (
                pending.done()
                and not pending.cancelled()
                and pending.exception() is None
            ):
                job.worker = pending.result()
            else:
                pending.cancel()
            raise
        finally:
            job.acquiring = None
        if pending.cancelled():
            if job.stop_requested and not self._closing:
                return _stopped()
            return _failed("The server is shutting down")
        error = pending.exception()
        if error is not None:
            return _failed(f"Could not start a worker for job {name}: {error}")
        job.worker = pending.result()
        return job.worker

    async def _run(
        self, job: _Job, worker: Worker, name: str, message: Any
    ) -> PythonServerRunJobResult:
        if job.stop_requested:
            self._finish(job, clean=True)
            return _stopped()
        worker.label = f"job {name}"
        if message is not None and message.client is not None:
            worker.relay.target = message.client.get_callback(IPythonJobApi)
        before = None if worker.single_use else await self._read_tree(worker, name)
        job.started_at = time.perf_counter()
        call = asyncio.ensure_future(worker.proxy.RunJob(job.request))
        job.call = call
        sampling = asyncio.Event()
        sampler = (
            asyncio.ensure_future(self._sample(job, worker, name, call, sampling))
            if self._memory is not None
            else None
        )
        try:
            await asyncio.wait({call})
        finally:
            sampling.set()
            if sampler is not None:
                (ended,) = await asyncio.gather(sampler, return_exceptions=True)
                if isinstance(ended, Exception):
                    logger.warning(
                        "Memory sampling of job %s ended with an error",
                        name,
                        exc_info=ended,
                    )
        result, clean = await self._outcome(job, worker, call, name)
        result = self._with_usage(job, result)
        if job.killed:
            await self._confirm_exit(worker, name)
        elif clean and not worker.single_use:
            clean = not await self._left_processes(worker, before, name)
        self._finish(job, clean=clean and not job.killed)
        return result

    async def _read_tree(self, worker: Worker, name: str) -> frozenset[int] | None:
        try:
            return frozenset(await asyncio.to_thread(worker.tree.pids))
        except Exception:
            logger.warning(
                "Reading the processes of the worker of job %s failed",
                name,
                exc_info=True,
            )
            return None

    async def _left_processes(
        self, worker: Worker, before: frozenset[int] | None, name: str
    ) -> bool:
        if before is None:
            return True
        # The memory samplers' kept scan can predate a process the job started last.
        forget_process_scan()
        after = await self._read_tree(worker, name)
        if after is None:
            return True
        left = after - before
        if left:
            logger.info(
                "Job %s left %d %s behind",
                name,
                len(left),
                "process" if len(left) == 1 else "processes",
            )
        return bool(left)

    def _with_usage(
        self, job: _Job, result: PythonServerRunJobResult
    ) -> PythonServerRunJobResult:
        if job.started_at is None:
            return result
        peak = None if job.peak_bytes is None else math.ceil(job.peak_bytes / _MIB)
        result.usage = PythonJobUsage(peak, time.perf_counter() - job.started_at)
        return result

    async def _sample(
        self,
        job: _Job,
        worker: Worker,
        name: str,
        call: "asyncio.Future[PythonServerRunJobResult]",
        ended: asyncio.Event,
    ) -> None:
        memory = self._memory
        assert memory is not None

        def read() -> int | None:
            pids = list(worker.tree.pids())
            return memory(pids) if pids else None

        settings = job.request.job
        limit = settings.memoryLimitMb if settings is not None else None
        while True:
            try:
                used = await asyncio.to_thread(read)
            except Exception:
                logger.warning(
                    "Sampling the memory of job %s failed; it is no longer sampled",
                    name,
                    exc_info=True,
                )
                return
            if used is not None:
                job.peak_bytes = max(job.peak_bytes or 0, used)
                if (
                    limit is not None
                    and limit > 0
                    and used > limit * _MIB
                    and not ended.is_set()
                    and not call.done()
                    and not job.killed
                    and not job.finished.is_set()
                ):
                    job.over_limit = (
                        f"Job {name} used {math.ceil(used / _MIB)} MiB of memory, "
                        f"over its limit of {limit} MiB"
                    )
                    self._kill_now(job, worker)
                    return
            try:
                await asyncio.wait_for(ended.wait(), self._memory_poll_seconds)
            except asyncio.TimeoutError:
                continue
            return

    async def _outcome(
        self,
        job: _Job,
        worker: Worker,
        call: "asyncio.Future[PythonServerRunJobResult]",
        name: str,
    ) -> tuple[PythonServerRunJobResult, bool]:
        error: BaseException | None = (
            asyncio.CancelledError() if call.cancelled() else call.exception()
        )
        if error is None:
            reported = call.result()
            reason = reported.reason or reason_for_exit_code(reported.exitCode)
            result = PythonServerRunJobResult(reported.exitCode, reported.error, reason)
            return result, reason in (JobEndReason.COMPLETED, JobEndReason.FAILED)
        if job.over_limit is not None:
            return (
                PythonServerRunJobResult(
                    EXIT_CODE_MEMORY_LIMIT, job.over_limit, JobEndReason.MEMORY_LIMIT
                ),
                False,
            )
        if job.killed:
            return _killed(), False
        if isinstance(error, (OSError, EOFError)):
            code = await worker.tree.wait(CRASH_EXIT_WAIT_SECONDS)
            if code is None:
                await self._end_worker(worker, name)
            return (
                PythonServerRunJobResult(
                    code or 1,
                    f"The worker process ended unexpectedly (exit code {code}): "
                    f"{error}",
                    JobEndReason.CRASHED,
                ),
                False,
            )
        logger.warning("Job %s failed on its worker: %r", name, error)
        await self._end_worker(worker, name)
        return (
            _failed(
                f"Job {name} failed on its worker: {type(error).__name__}: {error}"
            ),
            False,
        )

    async def _end_worker(self, worker: Worker, name: str) -> None:
        if worker.tree.alive():
            worker.tree.kill()
        await self._confirm_exit(worker, name)

    async def _fail_unexpectedly(
        self, job: _Job, name: str, error: Exception
    ) -> PythonServerRunJobResult:
        logger.exception("Job %s failed in the supervisor", name)
        self._discard_call(job)
        try:
            if job.worker is not None and not job.released:
                await self._end_worker(job.worker, name)
        except Exception:
            logger.exception("Ending the worker of job %s failed", name)
        finally:
            self._finish(job, clean=False)
        return _failed(f"Job {name} failed: {type(error).__name__}: {error}")

    async def _confirm_exit(self, worker: Worker, name: str) -> None:
        if await worker.tree.wait(self._kill_confirm) is None:
            logger.warning(
                "Worker %s of job %s did not exit within %gs of being killed",
                worker.worker_id,
                name,
                self._kill_confirm,
            )

    def _finish(self, job: _Job, clean: bool) -> None:
        if self._jobs.get(job.table_key) is job:
            del self._jobs[job.table_key]
        worker = job.worker
        if worker is not None and not job.released:
            job.released = True
            worker.relay.target = None
            worker.label = f"worker {worker.worker_id}"
            self._source.release(worker, clean)
        job.ending.set()
        job.finished.set()

    async def _stop_gracefully(self, job: _Job, worker: Worker) -> bool:
        if not job.request.jobKey:
            return False
        stop = PythonServerStopJobRequest(
            jobKey=job.request.jobKey,
            resumeVersion=job.request.resumeVersion,
            forceStop=False,
        )
        answer = asyncio.ensure_future(
            asyncio.wait_for(worker.proxy.StopJob(stop), self._stop_timeout)
        )
        ended = asyncio.ensure_future(job.ending.wait())
        try:
            await asyncio.wait({answer, ended}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ended.cancel()
            if not answer.done():
                answer.cancel()
        if not answer.done() or answer.cancelled():
            return False
        error = answer.exception()
        if error is not None:
            logger.info("Worker %s did not stop its job: %r", worker.worker_id, error)
            return False
        return bool(answer.result())

    def _kill_now(self, job: _Job, worker: Worker) -> None:
        if job.finished.is_set():
            return
        job.killed = True
        job.ending.set()
        try:
            worker.tree.kill()
        except Exception:
            logger.warning(
                "Killing the worker of job %s failed",
                run_id(job.request.jobKey, job.request.resumeVersion),
                exc_info=True,
            )
        finally:
            self._discard_call(job)

    def _discard_call(self, job: _Job) -> None:
        call = job.call
        if call is None:
            return
        call.cancel()
        call.add_done_callback(_read_outcome)

    async def _kill(self, job: _Job, worker: Worker) -> bool:
        self._kill_now(job, worker)
        try:
            await asyncio.wait_for(job.finished.wait(), self._kill_confirm)
        except asyncio.TimeoutError:
            return False
        return True

    async def _hand_off(self, job: _Job) -> None:
        worker = job.worker
        assert worker is not None
        worker.relay.target = None
        self._discard_call(job)
        task = asyncio.ensure_future(self._end_vanished(job, worker))
        self._sequences.add(task)
        task.add_done_callback(self._sequences.discard)
        await asyncio.shield(task)

    async def _end_vanished(self, job: _Job, worker: Worker) -> None:
        name = run_id(job.request.jobKey, job.request.resumeVersion)
        try:
            job.stop_requested = True
            await self._stop_gracefully(job, worker)
            self._kill_now(job, worker)
            await self._confirm_exit(worker, name)
        except Exception:
            logger.exception("Ending job %s after its client left failed", name)
        finally:
            self._finish(job, clean=False)
