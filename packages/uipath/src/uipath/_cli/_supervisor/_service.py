"""The service the supervisor exposes: it runs each job on a worker of its own."""

import asyncio
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from uipath._cli._job_api import IPythonJobApi, is_wire_job_key
from uipath._cli._server_admission import WORKER_START_FAILED, Admission
from uipath._cli._server_contract import (
    EARLY_STOP_TTL_SECONDS,
    EXIT_CODE_BUSY,
    EXIT_CODE_MEMORY_LIMIT,
    EXIT_CODE_REFUSED,
    EXIT_CODE_STOPPED,
    PROTOCOL_VERSION,
    SERVER_COMMANDS,
    Capability,
    IPythonRuntimeServer,
    JobEndReason,
    PythonJobUsage,
    PythonServerInfo,
    PythonServerRunJobResult,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
    attempt_error,
    canonical_job_key,
    reason_for_exit_code,
    run_id,
    runtime_version,
)
from uipath._cli._server_job_settings import malformed_job

from ._config import COOPERATIVE_STOP_TIMEOUT_SECONDS, KILL_CONFIRM_SECONDS
from ._pool import PROCESS_READS_PER_WORKER, Worker
from ._process_tree import forget_process_scan
from ._resources import MEMORY_POLL_SECONDS

logger = logging.getLogger(__name__)

CRASH_EXIT_WAIT_SECONDS = 5.0
_EXIT_RETRY_SECONDS = 1.0
_TREE_READ_TIMEOUT_SECONDS = 2.0

_JobKey = tuple[str, int | None]
_MIB = 1024 * 1024
_Read = TypeVar("_Read")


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

    @property
    def worker_capabilities(self) -> frozenset[str]:
        """The capabilities of the workers the source creates."""
        ...

    async def acquire(self) -> Worker:
        """Hand out a worker."""
        ...

    def release(self, worker: Worker, clean: bool) -> None:
        """Take a worker back."""
        ...


def _table_key(request: PythonServerRunRequest | PythonServerStopJobRequest) -> _JobKey:
    return (canonical_job_key(request.jobKey), request.resumeVersion)


def _display_name(request: PythonServerRunRequest | PythonServerStopJobRequest) -> str:
    # Only the display form is bounded. Lookup and IPC use the original key.
    key = str(request.jobKey)[:128]
    if not key.isprintable() or "[" in key or "]" in key:
        key = "".join(c if c.isprintable() and c not in "[]" else "?" for c in key)
    return run_id(key, request.resumeVersion)


@dataclass
class _Job:
    request: PythonServerRunRequest
    table_key: _JobKey
    worker: Worker | None = None
    acquiring: "asyncio.Future[Worker] | None" = None
    call: "asyncio.Future[PythonServerRunJobResult] | None" = None
    refused_before_start: bool = False
    stopping: asyncio.Task[None] | None = None
    stop_requested: bool = False
    killed: bool = False
    exit_unconfirmed: bool = False
    released: bool = False
    duration_seconds: float | None = None
    peak_bytes: int | None = None
    over_limit: str | None = None
    ending: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)


def _confines(request: PythonServerRunRequest) -> bool:
    return request.job is not None and request.job.confineFileAccess is True


def _confinement_unavailable() -> PythonServerRunJobResult:
    return PythonServerRunJobResult(
        EXIT_CODE_REFUSED,
        "File confinement is not available on this server",
        JobEndReason.CONFINEMENT_UNAVAILABLE,
    )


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
            kill_confirm: Seconds to wait for exit before reporting a failed stop
                and pausing admission. The job still holds its slot until exit.
            admission: The check applied to every request, by default an
                ``Admission`` for this process's runtime version.
            memory: Measures the private bytes of a set of processes; None means
                memory is neither sampled nor limited.
            memory_poll_seconds: Seconds between two samples of a running job.
        """
        self._memory = memory
        self._memory_poll_seconds = memory_poll_seconds
        # A timed-out OS read cannot be cancelled. Allow one spare read per
        # job slot, with a hard cap even when every subsequent read stalls.
        self._read_slots = threading.BoundedSemaphore(
            PROCESS_READS_PER_WORKER * max_jobs
        )
        self._admission = (
            admission if admission is not None else Admission(runtime_version())
        )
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

    @property
    def _healthy(self) -> bool:
        return not self._closing and not any(
            job.exit_unconfirmed for job in self._jobs.values()
        )

    async def GetServerInfo(self) -> PythonServerInfo:
        """Describe the server, its capacity and what it runs now."""
        healthy = self._healthy
        running = len(self._jobs)
        ready = (
            min(self._source.ready_count, self._max_jobs - running) if healthy else 0
        )
        capabilities = [
            Capability.COMPLETION_REASON,
            Capability.CONCURRENT_JOBS,
            Capability.FORCE_STOP,
            Capability.TYPED_JOB,
            *([Capability.MEMORY_LIMIT] if self._memory is not None else []),
            Capability.USAGE,
        ]
        if Capability.JOB_SCOPE in self._source.worker_capabilities:
            capabilities.append(Capability.JOB_SCOPE)
        if Capability.FILE_CONFINEMENT in self._source.worker_capabilities:
            capabilities.append(Capability.FILE_CONFINEMENT)
        return PythonServerInfo(
            protocolVersion=PROTOCOL_VERSION,
            runtimeVersion=self._admission.runtime_version,
            workerModel=self._source.model,
            maxConcurrentJobs=self._max_jobs,
            runningJobs=running,
            readyWorkers=ready,
            capabilities=capabilities,
            healthy=healthy,
        )

    def _run_refusal(
        self, request: PythonServerRunRequest
    ) -> PythonServerRunJobResult | None:
        """Check the request and server before consuming a stop or reserving a slot."""
        validation_error = attempt_error(request)
        if validation_error is not None:
            return _failed(validation_error)
        malformed = malformed_job(request)
        if malformed is not None:
            return malformed
        refusal = self._admission.refusal(
            request,
            pending=(job.request for job in self._jobs.values()),
        )
        if refusal is not None:
            logger.warning(
                "Refused job %s: %s",
                _display_name(request),
                refusal.reason,
            )
            return refusal
        if not isinstance(request.command, str) or not request.command:
            return _failed("Missing or invalid field: 'command'")
        if request.command not in SERVER_COMMANDS:
            return _failed(f"Unknown command: {request.command}")
        if request.streamOutputOverIpc and not is_wire_job_key(request.jobKey):
            return _failed("streamOutputOverIpc needs a valid jobKey (Guid)")
        if self._closing:
            return _failed("The server is shutting down")
        if (
            _confines(request)
            and Capability.FILE_CONFINEMENT not in self._source.worker_capabilities
        ):
            return _confinement_unavailable()
        if not self._healthy:
            return PythonServerRunJobResult(
                EXIT_CODE_BUSY,
                "The server is waiting for a worker to exit",
                JobEndReason.BUSY,
            )
        return None

    async def RunJob(
        self, request: PythonServerRunRequest, *, message: Any = None
    ) -> PythonServerRunJobResult:
        """Run a job on a worker and report how it ended."""
        refusal = self._run_refusal(request)
        if refusal is not None:
            return refusal
        key = _table_key(request)
        name = _display_name(request)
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
        """Acknowledge a stop. A forced stop needs a confirmed worker exit."""
        validation_error = attempt_error(request)
        if validation_error is not None:
            logger.warning("Rejected StopJob: %s", validation_error)
            return False
        key = _table_key(request)
        logger.debug(
            "StopJob for %s (force=%s)",
            _display_name(request),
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
        if job.exit_unconfirmed:
            return False
        job.stop_requested = True
        worker = job.worker
        if worker is None:
            if job.acquiring is not None:
                job.acquiring.cancel()
            return True
        if request.forceStop:
            self._kill_now(job, worker)
        else:
            await self._request_stop(job, worker)
        if not job.killed or job.finished.is_set():
            return not job.exit_unconfirmed
        return await self._wait_for_kill(job, worker)

    async def aclose(self) -> None:
        """Close admission permanently and hand all workers back for retirement."""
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
        # Acquisition can race with a switch from fork to spawn. Check the
        # actual worker before dispatch commits a tenant to this supervisor.
        if (
            _confines(job.request)
            and Capability.FILE_CONFINEMENT not in worker.capabilities
        ):
            self._finish(job, clean=True)
            return _confinement_unavailable()
        worker.label = f"job {name}"
        if message is not None and message.client is not None:
            worker.relay.target = message.client.get_callback(IPythonJobApi)
        before = None if worker.single_use else await self._read_tree(worker, name)
        if job.killed:
            await self._confirm_exit(job, worker, name)
            self._finish(job, clean=False)
            if job.exit_unconfirmed:
                return _failed(f"Shutdown could not confirm worker exit for job {name}")
            return _killed()
        if job.stop_requested:
            self._finish(job, clean=False)
            return _stopped()
        result, clean = await self._dispatch(job, worker, name)
        if clean and not worker.single_use and not job.killed:
            clean = not await self._left_processes(worker, before, name)
        # A forced stop can also arrive during the final process scan.
        if job.killed:
            await self._confirm_exit(job, worker, name)
            if job.exit_unconfirmed:
                result = _failed(
                    f"Shutdown could not confirm worker exit for job {name}"
                )
        self._finish(job, clean=clean and not job.killed and not _confines(job.request))
        return self._with_usage(job, result)

    async def _dispatch(
        self, job: _Job, worker: Worker, name: str
    ) -> tuple[PythonServerRunJobResult, bool]:
        started_at = time.perf_counter()
        call = asyncio.ensure_future(worker.proxy.RunJob(job.request))
        job.call = call
        # A detached client can leave a late exception on the worker RPC.
        call.add_done_callback(_read_outcome)
        sampling = asyncio.Event()
        sampler = (
            asyncio.ensure_future(self._sample(job, worker, name, call, sampling))
            if self._memory is not None
            else None
        )
        try:
            await asyncio.wait({call})
        finally:
            job.duration_seconds = time.perf_counter() - started_at
            sampling.set()
            if sampler is not None:
                try:
                    # Keep an in-flight sample, but never let a stalled read hold a slot.
                    await asyncio.wait_for(sampler, timeout=MEMORY_POLL_SECONDS)
                except Exception:
                    logger.warning(
                        "Could not finish memory sampling for job %s",
                        name,
                        exc_info=True,
                    )
        return await self._outcome(job, worker, call, name)

    async def _read_processes(self, worker: Worker, read: Callable[[], _Read]) -> _Read:
        # The default executor joins all its threads at process exit. Do not
        # put an uninterruptible process read on the supervisor shutdown path.
        slots = self._read_slots
        if not slots.acquire(blocking=False):
            raise TimeoutError("All process readers are still busy")
        # Permit a retry after one timeout, without letting a single worker
        # fill the service-wide budget. Both slots belong to the OS read.
        if not worker.read_slots.acquire(blocking=False):
            slots.release()
            raise TimeoutError("This worker's process readers are still busy")
        result: Future[_Read] = Future()

        def run() -> None:
            try:
                if result.set_running_or_notify_cancel():
                    try:
                        result.set_result(read())
                    except BaseException as error:
                        result.set_exception(error)
            finally:
                worker.read_slots.release()
                slots.release()

        try:
            threading.Thread(
                target=run, name="uipath-process-read", daemon=True
            ).start()
        except BaseException:
            worker.read_slots.release()
            slots.release()
            raise
        return await asyncio.wait_for(
            asyncio.wrap_future(result), timeout=_TREE_READ_TIMEOUT_SECONDS
        )

    async def _read_tree(
        self, worker: Worker, name: str, fresh: bool = False
    ) -> frozenset[int] | None:
        def read() -> frozenset[int]:
            if fresh:
                forget_process_scan()
            return frozenset(worker.tree.pids())

        try:
            pids = await self._read_processes(worker, read)
            return pids or None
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
        after = await self._read_tree(worker, name, fresh=True)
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
        if job.duration_seconds is None:
            return result
        peak = None if job.peak_bytes is None else math.ceil(job.peak_bytes / _MIB)
        result.usage = PythonJobUsage(peak, job.duration_seconds)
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
        warned = False
        while not ended.is_set():
            next_poll = time.monotonic() + self._memory_poll_seconds
            try:
                used = await self._read_processes(worker, read)
            except Exception:
                used = None
                if not warned:
                    logger.warning(
                        "Could not sample memory for job %s. Will retry.",
                        name,
                        exc_info=True,
                    )
                    warned = True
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
                await asyncio.wait_for(ended.wait(), next_poll - time.monotonic())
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
        if job.over_limit is not None:
            return (
                PythonServerRunJobResult(
                    EXIT_CODE_MEMORY_LIMIT, job.over_limit, JobEndReason.MEMORY_LIMIT
                ),
                False,
            )
        if error is None:
            reported = call.result()
            if (
                _confines(job.request)
                and reported.exitCode == EXIT_CODE_REFUSED
                and reported.reason == JobEndReason.CONFINEMENT_UNAVAILABLE
            ):
                job.refused_before_start = True
                return reported, False
            if reported.reason == WORKER_START_FAILED and reported.exitCode == 1:
                job.refused_before_start = True
                return PythonServerRunJobResult(
                    1, reported.error, JobEndReason.FAILED
                ), False
            if (
                reported.reason == WORKER_START_FAILED
                and reported.exitCode == EXIT_CODE_STOPPED
            ):
                job.refused_before_start = True
                return _stopped(), False
            reason = reported.reason or reason_for_exit_code(
                reported.exitCode, stopped=None
            )
            result = PythonServerRunJobResult(reported.exitCode, reported.error, reason)
            return result, reason in (JobEndReason.COMPLETED, JobEndReason.FAILED)
        if job.killed:
            return _killed(), False
        if isinstance(error, (OSError, EOFError)):
            code = await worker.tree.wait(CRASH_EXIT_WAIT_SECONDS)
            if code is None:
                self._kill_now(job, worker)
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
        self._kill_now(job, worker)
        return (
            _failed(
                f"Job {name} failed on its worker: {type(error).__name__}: {error}"
            ),
            False,
        )

    async def _fail_unexpectedly(
        self, job: _Job, name: str, error: Exception
    ) -> PythonServerRunJobResult:
        logger.exception("Job %s failed in the supervisor", name)
        if job.worker is not None and not job.released:
            self._kill_now(job, job.worker)
            await self._confirm_exit(job, job.worker, name)
        self._finish(job, clean=False)
        return _failed(f"Job {name} failed: {type(error).__name__}: {error}")

    def _mark_unconfirmed(self, job: _Job, worker: Worker) -> None:
        if job.exit_unconfirmed or job.finished.is_set():
            return
        job.exit_unconfirmed = True
        logger.error(
            "Cannot confirm exit of worker %s for job %s. Pausing admission.",
            worker.worker_id,
            _display_name(job.request),
        )

    async def _confirm_exit(self, job: _Job, worker: Worker, name: str) -> None:
        """Hold the attempt and worker until exit, even after StopJob times out.

        Only shutdown can hand an unconfirmed worker to the pool for final
        retirement. Admission is permanently closed by then.
        """
        timeout = self._kill_confirm
        while True:
            retry_at = time.monotonic() + _EXIT_RETRY_SECONDS
            try:
                code = await worker.tree.wait(timeout)
            except Exception:
                if not job.exit_unconfirmed:
                    logger.exception("Waiting for the worker of job %s failed", name)
                code = None
            if code is not None:
                if job.exit_unconfirmed:
                    logger.info(
                        "Confirmed exit of worker %s for job %s", worker.worker_id, name
                    )
                    job.exit_unconfirmed = False
                return

            self._mark_unconfirmed(job, worker)
            if self._closing:
                return
            # Rate-limit repeated signals even if waiting failed immediately.
            await asyncio.sleep(max(0, retry_at - time.monotonic()))
            self._kill_now(job, worker)
            timeout = _EXIT_RETRY_SECONDS

    def _finish(self, job: _Job, clean: bool) -> None:
        if self._jobs.get(job.table_key) is job:
            # Until now the table reserved this identity. A lost response or a
            # killed worker cannot prove that the command never started.
            if job.call is not None and not job.refused_before_start:
                self._admission.admit(job.request)
            del self._jobs[job.table_key]
        worker = job.worker
        if worker is not None and not job.released:
            job.released = True
            worker.relay.target = None
            worker.label = f"worker {worker.worker_id}"
            # A dispatched command may catch cancellation and return normally.
            # An acquired worker that never received the job is still clean.
            if job.stop_requested and job.call is not None:
                clean = False
            self._source.release(worker, clean)
        job.ending.set()
        job.finished.set()

    async def _request_stop(self, job: _Job, worker: Worker) -> None:
        # The job owns the deadline. Losing a StopJob caller must neither cancel
        # escalation nor restart the timer if the RunJob client also leaves.
        if job.stopping is None:
            task = asyncio.create_task(self._stop_or_escalate(job, worker))
            job.stopping = task
            self._sequences.add(task)
            task.add_done_callback(self._sequences.discard)
        await asyncio.shield(job.stopping)

    async def _stop_or_escalate(self, job: _Job, worker: Worker) -> None:
        if job.ending.is_set():
            return
        if not await self._stop_gracefully(job, worker) and not job.ending.is_set():
            self._kill_now(job, worker)

    async def _stop_gracefully(self, job: _Job, worker: Worker) -> bool:
        if not job.request.jobKey:
            return False
        stop = PythonServerStopJobRequest(
            jobKey=job.request.jobKey,
            resumeVersion=job.request.resumeVersion,
            forceStop=False,
        )

        async def stop_and_wait() -> bool:
            if not await worker.proxy.StopJob(stop):
                return False
            # The worker acknowledges cancellation before its job scope exits.
            # Share the stop deadline with teardown, without cancelling RunJob
            # if this wait is interrupted by a concurrent stop.
            if job.call is not None:
                await asyncio.wait({job.call})
            return True

        answer = asyncio.ensure_future(
            asyncio.wait_for(stop_and_wait(), self._stop_timeout)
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
        worker.relay.target = None
        try:
            worker.tree.kill()
        except Exception:
            if not job.exit_unconfirmed:
                logger.exception(
                    "Killing the worker of job %s failed",
                    _display_name(job.request),
                )
            self._mark_unconfirmed(job, worker)
        if job.call is not None:
            job.call.cancel()

    async def _wait_for_kill(self, job: _Job, worker: Worker) -> bool:
        try:
            await asyncio.wait_for(job.finished.wait(), self._kill_confirm)
        except asyncio.TimeoutError:
            self._mark_unconfirmed(job, worker)
            return False
        return not job.exit_unconfirmed

    async def _hand_off(self, job: _Job) -> None:
        worker = job.worker
        assert worker is not None
        worker.relay.target = None
        # Keep the worker RPC alive so the stop can wait for job-scope teardown.
        task = asyncio.ensure_future(self._end_vanished(job, worker))
        self._sequences.add(task)
        task.add_done_callback(self._sequences.discard)
        await asyncio.shield(task)

    async def _end_vanished(self, job: _Job, worker: Worker) -> None:
        name = _display_name(job.request)
        try:
            job.stop_requested = True
            if not job.killed:
                await self._request_stop(job, worker)
        except Exception:
            logger.exception("Ending job %s after its client left failed", name)
        if not job.killed:
            self._kill_now(job, worker)
        await self._confirm_exit(job, worker, name)
        self._finish(job, clean=False)
