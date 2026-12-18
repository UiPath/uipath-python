import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.cli.utils.supervisor import (  # noqa: F401
    FakeTree,
    no_default_event_loop,
    settle,
    until,
)
from uipath._cli._server_admission import WORKER_START_FAILED, Admission
from uipath._cli._server_contract import (
    PROTOCOL_VERSION,
    PythonJobSettings,
    PythonServerRunJobResult,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
    runtime_version,
)
from uipath._cli._supervisor import _service
from uipath._cli._supervisor._config import (
    COOPERATIVE_STOP_TIMEOUT_SECONDS,
    KILL_CONFIRM_SECONDS,
)
from uipath._cli._supervisor._pool import Worker, WorkerUnavailable
from uipath._cli._supervisor._service import SupervisorService

WAIT = 5.0


def request(
    key: str = "a", resume: int | None = None, stream: bool = False
) -> PythonServerRunRequest:
    return PythonServerRunRequest(
        jobKey=key, resumeVersion=resume, command="run", streamOutputOverIpc=stream
    )


def stop(
    key: str = "a", force: bool = False, resume: int | None = None
) -> PythonServerStopJobRequest:
    return PythonServerStopJobRequest(jobKey=key, resumeVersion=resume, forceStop=force)


class FakeWorkerProxy:
    def __init__(self) -> None:
        self.run_started = asyncio.Event()
        self.run_gate = asyncio.Event()
        self.run_result = PythonServerRunJobResult(0)
        self.run_error: BaseException | None = None
        self.run_requests: list[PythonServerRunRequest] = []
        self.stop_entered = asyncio.Event()
        self.stop_gate: asyncio.Event | None = None
        self.stop_hangs = False
        self.stop_answer = True
        self.stop_error: BaseException | None = None
        self.stop_requests: list[PythonServerStopJobRequest] = []
        self.error_after_cancel: BaseException | None = None
        self.cancelled = False

    def finish(
        self, exit_code: int = 0, error: str | None = None, reason: str | None = None
    ) -> None:
        self.run_result = PythonServerRunJobResult(exit_code, error, reason)
        self.run_gate.set()

    async def RunJob(self, request: PythonServerRunRequest) -> PythonServerRunJobResult:
        self.run_requests.append(request)
        self.run_started.set()
        await self.run_gate.wait()
        if self.run_error is not None:
            raise self.run_error
        return self.run_result

    async def StopJob(self, request: PythonServerStopJobRequest) -> bool:
        self.stop_requests.append(request)
        self.stop_entered.set()
        if self.stop_hangs:
            await asyncio.Event().wait()
        if self.stop_gate is not None:
            await self.stop_gate.wait()
        if self.stop_error is not None:
            raise self.stop_error
        return self.stop_answer


class FakeSource:
    model = "spawn"
    ready_count = 0
    worker_capabilities: frozenset[str] = frozenset()

    def __init__(self, survives_kill: bool = False) -> None:
        self.survives_kill = survives_kill
        self.acquire_count = 0
        self.acquire_gate: asyncio.Event | None = None
        self.acquire_error: Exception | None = None
        self.acquire_started = asyncio.Event()
        self.acquire_cancelled = 0
        self.workers: list[Worker] = []
        self.handed_out: asyncio.Queue[Worker] = asyncio.Queue()
        self.released: list[tuple[Worker, bool]] = []
        self.single_use = False
        self.make_tree: Callable[[], FakeTree] | None = None

    async def acquire(self) -> Worker:
        self.acquire_count += 1
        self.acquire_started.set()
        if self.acquire_gate is not None:
            try:
                await self.acquire_gate.wait()
            except asyncio.CancelledError:
                self.acquire_cancelled += 1
                raise
        if self.acquire_error is not None:
            raise self.acquire_error
        worker = Worker(
            worker_id=f"w{len(self.workers) + 1}",
            pipe_name="pipe",
            tree=cast(Any, FakeTree(survives_kill=self.survives_kill)),
            proxy=FakeWorkerProxy(),
            label=f"worker w{len(self.workers) + 1}",
        )
        self.workers.append(worker)
        self.handed_out.put_nowait(worker)
        return worker

    def release(self, worker: Worker, clean: bool) -> None:
        self.released.append((worker, clean))


@pytest.fixture
async def source(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeSource]:
    monkeypatch.setattr(_service, "_EXIT_RETRY_SECONDS", 0.02)
    fake = FakeSource()
    yield fake
    released = [worker for worker, _ in fake.released]
    assert len(released) == len(fake.workers)
    assert {id(worker) for worker in released} == {id(w) for w in fake.workers}


@pytest.fixture
def service(source: FakeSource) -> SupervisorService:
    return SupervisorService(source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2)


def client_message(callback: object) -> Any:
    client = SimpleNamespace(get_callback=lambda api: callback)
    return SimpleNamespace(client=client)


async def start_job(
    service: SupervisorService,
    source: FakeSource,
    key: str = "a",
    resume: int | None = None,
    message: Any = None,
) -> tuple["asyncio.Future[PythonServerRunJobResult]", Worker]:
    run = asyncio.ensure_future(service.RunJob(request(key, resume), message=message))
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    await asyncio.wait_for(worker.proxy.run_started.wait(), WAIT)
    return run, worker


async def outcome(run: "asyncio.Future[PythonServerRunJobResult]") -> Any:
    return await asyncio.wait_for(run, WAIT)


async def running_jobs(service: SupervisorService) -> int:
    return (await service.GetServerInfo()).runningJobs


def last_release(source: FakeSource) -> tuple[Worker, bool]:
    return source.released[-1]


@pytest.mark.parametrize(
    ("exit_code", "reason"), [(0, "completed"), (143, "stopped"), (3, "failed")]
)
async def test_a_workers_exit_code_decides_the_reason_and_its_error_is_kept(
    service: SupervisorService, source: FakeSource, exit_code: int, reason: str
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.finish(exit_code, "from the worker")
    result = await outcome(run)
    assert (result.exitCode, result.reason, result.error) == (
        exit_code,
        reason,
        "from the worker",
    )
    assert await running_jobs(service) == 0


@pytest.mark.parametrize(
    ("exit_code", "reason"),
    [(78, "runtime_mismatch"), (75, "busy"), (137, "memory_limit")],
)
async def test_a_workers_own_reason_is_passed_on(
    service: SupervisorService, source: FakeSource, exit_code: int, reason: str
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.finish(exit_code, "from the worker", reason)
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (exit_code, reason)
    assert source.released == [(worker, False)]


@pytest.mark.parametrize(("exit_code", "clean"), [(0, True), (1, True), (143, False)])
async def test_a_worker_is_released_clean_only_after_a_completed_or_failed_job(
    service: SupervisorService, source: FakeSource, exit_code: int, clean: bool
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.finish(exit_code)
    await outcome(run)
    assert source.released == [(worker, clean)]


async def test_a_job_beyond_capacity_is_refused_as_busy(
    source: FakeSource,
) -> None:
    service = SupervisorService(source, max_jobs=1, stop_timeout=0.2, kill_confirm=0.2)
    first, worker = await start_job(service, source, "a")
    result = await service.RunJob(request("b"))
    assert (result.exitCode, result.reason) == (75, "busy")
    assert source.acquire_count == 1
    worker.proxy.finish()
    await outcome(first)


async def test_a_burst_of_jobs_asks_for_exactly_max_jobs_workers_and_refuses_the_rest(
    source: FakeSource,
) -> None:
    max_jobs = 3
    service = SupervisorService(
        source, max_jobs=max_jobs, stop_timeout=0.2, kill_confirm=0.2
    )
    source.acquire_gate = asyncio.Event()
    runs = [
        asyncio.ensure_future(service.RunJob(request(f"k{n}")))
        for n in range(max_jobs + 3)
    ]

    await until(lambda: sum(run.done() for run in runs) == 3, WAIT)
    await until(lambda: source.acquire_count == max_jobs, WAIT)

    refused = [run.result() for run in runs if run.done()]
    assert [(r.exitCode, r.reason) for r in refused] == [(75, "busy")] * 3
    assert source.acquire_count == max_jobs
    source.acquire_gate.set()
    workers = [await asyncio.wait_for(source.handed_out.get(), WAIT) for _ in range(3)]
    for worker in workers:
        await asyncio.wait_for(worker.proxy.run_started.wait(), WAIT)
        worker.proxy.finish()
    results = [await outcome(run) for run in runs]
    assert sorted(r.reason for r in results) == ["busy"] * 3 + ["completed"] * 3
    assert source.acquire_count == max_jobs


async def test_two_simultaneous_requests_with_one_job_key_start_one_job(
    service: SupervisorService, source: FakeSource
) -> None:
    first = asyncio.ensure_future(service.RunJob(request("a")))
    second = asyncio.ensure_future(service.RunJob(request("a")))

    duplicate = await outcome(second)
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    await asyncio.wait_for(worker.proxy.run_started.wait(), WAIT)

    assert duplicate.error is not None and "already running" in duplicate.error
    assert source.acquire_count == 1
    worker.proxy.finish()
    assert (await outcome(first)).reason == "completed"


async def test_the_same_job_key_and_resume_version_is_refused_while_it_runs(
    service: SupervisorService, source: FakeSource
) -> None:
    first, worker = await start_job(service, source, "a", 2)
    duplicate = await service.RunJob(request("a", 2))
    assert (duplicate.exitCode, duplicate.reason) == (1, "failed")
    assert duplicate.error is not None and "already running" in duplicate.error
    assert source.acquire_count == 1
    other_version, other_worker = await start_job(service, source, "a", 3)
    worker.proxy.finish()
    other_worker.proxy.finish()
    await outcome(first)
    await outcome(other_version)


async def test_a_stop_that_arrived_first_ends_the_job_without_a_worker(
    service: SupervisorService, source: FakeSource
) -> None:
    assert await service.StopJob(stop("a")) is True
    result = await service.RunJob(request("a"))
    assert (result.exitCode, result.reason) == (143, "stopped")
    assert source.acquire_count == 0
    assert await running_jobs(service) == 0


async def test_a_stop_for_an_unknown_key_is_remembered_only_for_that_key(
    service: SupervisorService, source: FakeSource
) -> None:
    assert await service.StopJob(stop("a", resume=1)) is True
    run, worker = await start_job(service, source, "a", 2)
    assert worker.proxy.run_requests[0].resumeVersion == 2
    worker.proxy.finish()
    assert (await outcome(run)).reason == "completed"
    stopped = await service.RunJob(request("a", 1))
    assert (stopped.exitCode, stopped.reason) == (143, "stopped")
    assert source.acquire_count == 1


async def test_an_early_stop_is_forgotten_after_its_time_to_live(
    service: SupervisorService,
    source: FakeSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_service, "EARLY_STOP_TTL_SECONDS", -1.0)
    assert await service.StopJob(stop("a")) is True
    run, worker = await start_job(service, source, "a")
    worker.proxy.finish()
    assert (await outcome(run)).reason == "completed"


async def test_an_early_stop_of_an_empty_key_never_matches_a_job(
    service: SupervisorService, source: FakeSource
) -> None:
    assert await service.StopJob(stop("")) is True
    run, worker = await start_job(service, source, "")
    worker.proxy.finish()
    assert (await outcome(run)).reason == "completed"


async def test_a_pool_that_has_no_worker_fails_the_job_and_names_the_cause(
    service: SupervisorService, source: FakeSource
) -> None:
    source.acquire_error = WorkerUnavailable("the worker pool is closed")
    result = await service.RunJob(request("a"))
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error is not None and "the worker pool is closed" in result.error
    assert await running_jobs(service) == 0


@pytest.mark.parametrize("error", [ConnectionResetError("pipe"), EOFError("pipe")])
async def test_a_broken_pipe_without_a_kill_is_a_crash_with_the_workers_exit_code(
    service: SupervisorService, source: FakeSource, error: BaseException
) -> None:
    run, worker = await start_job(service, source)
    cast(FakeTree, worker.tree).exit(9)
    worker.proxy.run_error = error
    worker.proxy.run_gate.set()
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (9, "crashed")
    assert result.error is not None and "exit code 9" in result.error
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


async def test_a_crashed_worker_whose_exit_is_not_seen_reports_exit_code_1(
    service: SupervisorService,
    source: FakeSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_service, "CRASH_EXIT_WAIT_SECONDS", 0.05)
    run, worker = await start_job(service, source)
    worker.proxy.run_error = ConnectionResetError("pipe")
    worker.proxy.run_gate.set()
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (1, "crashed")
    assert source.released == [(worker, False)]


async def test_a_force_stop_kills_the_worker_and_reports_killed(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source)
    assert await service.StopJob(stop("a", force=True)) is True
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (143, "killed")
    assert cast(FakeTree, worker.tree).killed is True
    assert worker.proxy.stop_requests == []
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


GUID = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
GUID_IN_BRACES = "{3F2504E0-4F89-11D3-9A0C-0305E82C3301}"


async def test_malformed_stop_cannot_kill_a_running_attempt(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source, GUID, resume=1)
    assert not await service.StopJob(stop(GUID, force=True, resume=True))
    assert not await service.StopJob(stop(GUID, force=cast(Any, "false"), resume=1))
    assert not cast(FakeTree, worker.tree).killed
    assert worker.proxy.stop_requests == []
    worker.proxy.finish()
    assert (await outcome(run)).reason == "completed"


async def test_malformed_start_cannot_claim_a_pending_stop(
    service: SupervisorService, source: FakeSource
) -> None:
    assert await service.StopJob(stop(GUID_IN_BRACES, resume=1))
    invalid = await service.RunJob(request(GUID, resume=True))
    assert invalid.reason == "failed"
    assert invalid.error is not None and "resumeVersion" in invalid.error
    assert (await service.RunJob(request(GUID, resume=1))).reason == "stopped"
    assert source.acquire_count == 0


async def test_a_stop_finds_a_job_under_another_spelling_of_its_key(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source, GUID)

    assert await service.StopJob(stop(GUID_IN_BRACES, force=True)) is True

    result = await outcome(run)
    assert (result.exitCode, result.reason) == (143, "killed")
    assert cast(FakeTree, worker.tree).killed is True
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


async def test_an_early_stop_under_one_spelling_is_taken_by_a_run_under_another(
    service: SupervisorService, source: FakeSource
) -> None:
    assert await service.StopJob(stop(GUID_IN_BRACES)) is True

    result = await service.RunJob(request(GUID.upper()))

    assert (result.exitCode, result.reason) == (143, "stopped")
    assert source.acquire_count == 0


async def test_a_second_run_under_another_spelling_is_a_duplicate(
    service: SupervisorService, source: FakeSource
) -> None:
    first, worker = await start_job(service, source, GUID)

    duplicate = await service.RunJob(request(GUID.upper()))

    assert (duplicate.exitCode, duplicate.reason) == (1, "failed")
    assert duplicate.error is not None and "already running" in duplicate.error
    assert source.acquire_count == 1
    worker.proxy.finish()
    await outcome(first)


async def test_a_key_that_is_not_a_guid_is_compared_as_text(
    service: SupervisorService, source: FakeSource
) -> None:
    upper, upper_worker = await start_job(service, source, "Job-A")
    lower, lower_worker = await start_job(service, source, "job-a")

    assert await running_jobs(service) == 2
    assert source.acquire_count == 2
    upper_worker.proxy.finish()
    lower_worker.proxy.finish()
    await outcome(upper)
    await outcome(lower)


@pytest.mark.parametrize(
    ("exit_code", "reason"), [(143, "stopped"), (0, "completed"), (1, "failed")]
)
async def test_a_graceful_stop_waits_for_the_result_and_retires_the_worker(
    service: SupervisorService, source: FakeSource, exit_code: int, reason: str
) -> None:
    run, worker = await start_job(service, source, "a", 4)
    stopping = asyncio.ensure_future(service.StopJob(stop("a", resume=4)))
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    await settle()
    assert not stopping.done()
    sent = worker.proxy.stop_requests[0]
    assert (sent.jobKey, sent.resumeVersion, sent.forceStop) == ("a", 4, False)
    # A command can catch cancellation and return a normal result.
    worker.proxy.finish(exit_code)
    assert await asyncio.wait_for(stopping, WAIT) is True
    assert cast(FakeTree, worker.tree).killed is False
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (exit_code, reason)
    assert source.released == [(worker, False)]


async def test_a_graceful_stop_escalates_when_job_teardown_never_finishes(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source)
    # StopJob acknowledges cancellation, but RunJob never leaves its scope.
    assert await asyncio.wait_for(service.StopJob(stop("a")), WAIT) is True
    assert cast(FakeTree, worker.tree).killed is True
    assert (await outcome(run)).reason == "killed"
    assert await running_jobs(service) == 0
    assert source.released == [(worker, False)]


async def test_a_graceful_stop_the_worker_cannot_honour_ends_in_a_kill(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.stop_answer = False
    assert await service.StopJob(stop("a")) is True
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (143, "killed")
    assert cast(FakeTree, worker.tree).killed is True
    assert source.released == [(worker, False)]


async def test_a_graceful_stop_the_worker_fails_to_answer_ends_in_a_kill(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.stop_error = ConnectionResetError("pipe")
    assert await service.StopJob(stop("a")) is True
    result = await outcome(run)
    assert result.reason == "killed"
    assert cast(FakeTree, worker.tree).killed is True
    assert source.released == [(worker, False)]


async def test_a_graceful_stop_that_gets_no_answer_in_time_ends_in_a_kill(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.stop_hangs = True
    assert await service.StopJob(stop("a")) is True
    result = await outcome(run)
    assert result.reason == "killed"
    assert cast(FakeTree, worker.tree).killed is True
    assert source.released == [(worker, False)]


async def test_stop_escalates_after_the_stop_caller_disconnects(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.stop_hangs = True
    caller = asyncio.create_task(service.StopJob(stop("a")))
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    try:
        await until(run.done, WAIT)
        assert (await outcome(run)).reason == "killed"
        assert cast(FakeTree, worker.tree).killed
    finally:
        await service.aclose()


async def test_a_dropped_client_stops_its_job_before_the_key_is_free(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=2, stop_timeout=5.0, kill_confirm=5.0)
    run, worker = await start_job(service, source)
    tree = cast(FakeTree, worker.tree)
    worker.proxy.stop_gate = asyncio.Event()
    run.cancel()
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    assert tree.killed is False
    second = await service.RunJob(request("a"))
    assert second.reason == "failed"
    assert second.error is not None and "already running" in second.error
    worker.proxy.stop_gate.set()
    await settle()
    # StopJob acknowledged cancellation, but the worker is still in scope exit.
    assert not tree.killed
    worker.proxy.finish(143)
    await until(lambda: tree.killed, WAIT)
    assert await running_jobs(service) == 1
    assert source.released == []
    tree.exit(137)
    await settle()
    assert await running_jobs(service) == 0
    assert source.released == [(worker, False)]
    with pytest.raises(asyncio.CancelledError):
        await run


async def test_a_dropped_client_clears_the_relay_before_anything_else(
    service: SupervisorService, source: FakeSource
) -> None:
    sentinel = object()
    run, worker = await start_job(service, source, message=client_message(sentinel))
    assert worker.relay.target is sentinel
    worker.proxy.stop_gate = asyncio.Event()
    run.cancel()
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    assert worker.relay.target is None
    worker.proxy.stop_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await run


async def test_a_second_cancellation_does_not_cut_the_stop_sequence_short(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=2, stop_timeout=5.0, kill_confirm=5.0)
    run, worker = await start_job(service, source)
    tree = cast(FakeTree, worker.tree)
    worker.proxy.stop_gate = asyncio.Event()
    run.cancel()
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert source.released == []
    worker.proxy.stop_gate.set()
    worker.proxy.finish(143)
    await until(lambda: tree.killed, WAIT)
    assert source.released == []
    tree.exit(137)
    await settle()
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


async def test_a_dropped_client_of_a_job_without_a_key_has_its_worker_killed_without_a_stop_request(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source, "")
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await settle()
    assert worker.proxy.stop_requests == []
    assert cast(FakeTree, worker.tree).killed is True
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


async def test_a_call_cancelled_while_acquiring_leaves_the_giving_back_to_the_pool(
    service: SupervisorService, source: FakeSource
) -> None:
    source.acquire_gate = asyncio.Event()
    run = asyncio.ensure_future(service.RunJob(request("a")))
    await asyncio.wait_for(source.acquire_started.wait(), WAIT)
    assert await running_jobs(service) == 1
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await settle()
    assert source.acquire_cancelled == 1
    assert source.released == []
    assert source.workers == []
    assert await running_jobs(service) == 0


async def test_unconfirmed_exit_holds_the_attempt_and_pauses_admission(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    source.ready_count = 3
    service = SupervisorService(source, max_jobs=3, kill_confirm=0.05)
    run, worker = await start_job(service, source, GUID, 1, client_message(object()))
    neighbour, other = await start_job(service, source, "b")
    tree = cast(FakeTree, worker.tree)
    try:
        assert not await service.StopJob(stop(GUID, force=True, resume=1))
        info = await service.GetServerInfo()
        assert (info.healthy, info.runningJobs, info.readyWorkers) == (False, 2, 0)
        assert tree.killed and tree.alive()
        assert not run.done()
        assert worker.relay.target is None
        assert source.released == []
        assert not await service.StopJob(stop(GUID_IN_BRACES, resume=1))
        for retry in (request(GUID_IN_BRACES, 1), request(GUID, 2), request("c")):
            result = await asyncio.wait_for(service.RunJob(retry), WAIT)
            assert (result.exitCode, result.reason) == (75, "busy")
        assert source.acquire_count == 2
        other.proxy.finish()
        assert (await outcome(neighbour)).reason == "completed"
        assert not (await service.GetServerInfo()).healthy
    finally:
        if not neighbour.done():
            other.proxy.finish()
        tree.exit(137)
        await asyncio.wait_for(asyncio.gather(run, neighbour), WAIT)

    assert (await outcome(run)).reason == "killed"
    assert source.released == [(other, True), (worker, False)]
    info = await service.GetServerInfo()
    assert (info.healthy, info.runningJobs, info.readyWorkers) == (True, 0, 3)
    retry_run, retry_worker = await start_job(service, source, GUID, 1)
    retry_worker.proxy.finish()
    assert (await outcome(retry_run)).reason == "completed"


async def test_recovery_requires_all_unconfirmed_workers_to_exit(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=3, kill_confirm=0.05)
    first, a = await start_job(service, source, "a")
    second, b = await start_job(service, source, "b")
    assert await asyncio.gather(
        service.StopJob(stop("a", force=True)), service.StopJob(stop("b", force=True))
    ) == [False, False]
    cast(FakeTree, a.tree).exit(137)
    assert (await outcome(first)).reason == "killed"
    info = await service.GetServerInfo()
    assert not info.healthy and info.runningJobs == 1
    cast(FakeTree, b.tree).exit(137)
    assert (await outcome(second)).reason == "killed"
    assert (await service.GetServerInfo()).healthy


async def test_shutdown_retires_an_unconfirmed_worker_without_claiming_a_kill(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=1, kill_confirm=0.05)
    run, worker = await start_job(service, source)
    assert not await service.StopJob(stop("a", force=True))
    await asyncio.wait_for(service.aclose(), WAIT)
    result = await outcome(run)
    assert result.reason == "failed"
    assert result.error and "confirm" in result.error
    assert not (await service.GetServerInfo()).healthy
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


@pytest.mark.parametrize("disconnect", [True, False])
async def test_cleanup_without_a_stop_request_waits_for_confirmed_exit(
    source: FakeSource, disconnect: bool
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=2, kill_confirm=0.05)
    run, worker = await start_job(service, source)
    if disconnect:
        run.cancel()
        await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
        worker.proxy.finish(143)
    else:
        worker.proxy.run_error = ValueError("worker failed")
        worker.proxy.run_gate.set()

    async def unhealthy() -> bool:
        return not (await service.GetServerInfo()).healthy

    await until(unhealthy, WAIT)
    assert source.released == []
    assert await running_jobs(service) == 1
    assert (await service.RunJob(request("b"))).reason == "busy"
    cast(FakeTree, worker.tree).exit(137)
    if disconnect:
        with pytest.raises(asyncio.CancelledError):
            await outcome(run)
    else:
        assert (await outcome(run)).reason == "failed"
    assert (await service.GetServerInfo()).healthy
    assert source.released == [(worker, False)]


@pytest.mark.parametrize("operation", ["kill", "wait"])
async def test_a_transient_process_error_pauses_admission_until_recovery(
    source: FakeSource, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    service = SupervisorService(source, max_jobs=2, kill_confirm=0.05)
    run, worker = await start_job(service, source)
    tree = cast(FakeTree, worker.tree)

    def fail(*args: Any) -> None:
        raise OSError("transient process error")

    with monkeypatch.context() as errors:
        errors.setattr(tree, operation, fail)
        assert not await service.StopJob(stop("a", force=True))
        assert not (await service.GetServerInfo()).healthy
    assert (await outcome(run)).reason == "killed"
    assert not tree.alive()
    assert (await service.GetServerInfo()).healthy
    assert source.released == [(worker, False)]


async def test_after_a_kill_the_key_stays_until_the_exit_is_confirmed(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=2, stop_timeout=5.0, kill_confirm=5.0)
    run, worker = await start_job(service, source)
    tree = cast(FakeTree, worker.tree)
    stopping = asyncio.ensure_future(service.StopJob(stop("a", force=True)))
    await settle()
    assert tree.killed is True
    assert await running_jobs(service) == 1
    assert run.done() is False
    assert source.released == []
    tree.exit(137)
    assert await asyncio.wait_for(stopping, WAIT) is True
    assert (await outcome(run)).reason == "killed"
    assert await running_jobs(service) == 0
    assert source.released == [(worker, False)]


async def test_any_job_with_a_client_gets_the_clients_callbacks_even_without_streaming(
    service: SupervisorService, source: FakeSource
) -> None:
    sentinel = object()
    run, worker = await start_job(service, source, message=client_message(sentinel))
    assert worker.proxy.run_requests[0].streamOutputOverIpc is False
    assert worker.relay.target is sentinel
    worker.proxy.finish()
    await outcome(run)
    assert worker.relay.target is None


async def test_a_job_labels_its_worker_while_it_runs_and_restores_the_label_after(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source, "a", 3)
    assert worker.label == "job a-3"
    worker.proxy.finish()
    await outcome(run)
    assert worker.label == "worker w1"


async def test_a_worker_label_is_one_bounded_line_without_changing_the_request(
    service: SupervisorService, source: FakeSource
) -> None:
    key = "alpha [β]\n" + "x" * 200
    run, worker = await start_job(service, source, key, 3)
    assert worker.label == "job alpha ?β??" + "x" * 118 + "-3"
    assert worker.proxy.run_requests[0].jobKey == key
    worker.proxy.finish()
    await outcome(run)


async def test_a_worker_failing_with_an_exception_ends_the_job_failed_and_names_it(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=2, stop_timeout=0.2, kill_confirm=WAIT)
    run, worker = await start_job(service, source)
    tree = cast(FakeTree, worker.tree)
    worker.proxy.run_error = ValueError("bad request")
    worker.proxy.run_gate.set()
    await until(lambda: tree.killed, WAIT)
    assert await running_jobs(service) == 1
    assert source.released == []
    tree.exit(137)
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error is not None
    assert "ValueError" in result.error and "bad request" in result.error
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


async def test_an_unexpected_error_while_running_a_job_frees_the_key_and_the_worker(
    service: SupervisorService, source: FakeSource
) -> None:
    def refuse(api: object) -> object:
        raise RuntimeError("no callback")

    message = SimpleNamespace(client=SimpleNamespace(get_callback=refuse))
    result = await service.RunJob(request("a"), message=message)
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error is not None
    assert "RuntimeError" in result.error and "no callback" in result.error
    worker = source.workers[0]
    assert source.released == [(worker, False)]
    assert cast(FakeTree, worker.tree).killed is True
    assert await running_jobs(service) == 0
    source.handed_out.get_nowait()
    run, again = await start_job(service, source, "a")
    again.proxy.finish()
    assert (await outcome(run)).reason == "completed"


async def test_a_broken_pipe_with_a_live_worker_ends_the_worker_before_the_key_is_free(
    source: FakeSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_service, "CRASH_EXIT_WAIT_SECONDS", 0.05)
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=2, stop_timeout=0.2, kill_confirm=WAIT)
    run, worker = await start_job(service, source)
    tree = cast(FakeTree, worker.tree)
    worker.proxy.run_error = ConnectionError("pipe")
    worker.proxy.run_gate.set()
    await until(lambda: tree.killed, WAIT)
    assert await running_jobs(service) == 1
    assert run.done() is False
    duplicate = await service.RunJob(request("a"))
    assert duplicate.error is not None and "already running" in duplicate.error
    tree.exit(137)
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (1, "crashed")
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0


async def test_a_graceful_stop_that_fails_after_the_job_ended_kills_nothing(
    service: SupervisorService, source: FakeSource
) -> None:
    run, worker = await start_job(service, source)
    worker.proxy.stop_gate = asyncio.Event()
    worker.proxy.stop_answer = False
    stopping = asyncio.ensure_future(service.StopJob(stop("a")))
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    worker.proxy.finish()
    assert (await outcome(run)).reason == "completed"
    assert source.released == [(worker, False)]
    worker.proxy.stop_gate.set()
    assert await asyncio.wait_for(stopping, WAIT) is True
    assert cast(FakeTree, worker.tree).killed is False


async def test_closing_ends_a_vanished_client_sequence_that_waits_on_a_graceful_stop(
    source: FakeSource,
) -> None:
    service = SupervisorService(source, max_jobs=2, stop_timeout=30.0, kill_confirm=5.0)
    run, worker = await start_job(service, source)
    worker.proxy.stop_hangs = True
    run.cancel()
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    await asyncio.wait_for(service.aclose(), 2.0)
    assert cast(FakeTree, worker.tree).killed is True
    assert source.released == [(worker, False)]
    assert await running_jobs(service) == 0
    with pytest.raises(asyncio.CancelledError):
        await run


async def test_a_force_stop_ends_a_pending_graceful_stop(
    source: FakeSource,
) -> None:
    service = SupervisorService(source, max_jobs=2, stop_timeout=30.0, kill_confirm=5.0)
    run, worker = await start_job(service, source)
    worker.proxy.stop_hangs = True
    graceful = asyncio.ensure_future(service.StopJob(stop("a")))
    await asyncio.wait_for(worker.proxy.stop_entered.wait(), WAIT)
    assert await asyncio.wait_for(service.StopJob(stop("a", force=True)), 2.0) is True
    assert await asyncio.wait_for(graceful, 2.0) is True
    assert (await outcome(run)).reason == "killed"
    assert source.released == [(worker, False)]


async def test_server_info_describes_the_pool_and_the_table(
    source: FakeSource,
) -> None:
    source.ready_count = 5
    service = SupervisorService(source, max_jobs=3)
    idle = await service.GetServerInfo()
    assert idle.protocolVersion == PROTOCOL_VERSION
    assert idle.runtimeVersion == runtime_version()
    assert idle.workerModel == "spawn"
    assert idle.maxConcurrentJobs == 3
    assert idle.runningJobs == 0
    assert idle.readyWorkers == 3
    assert idle.capabilities == [
        "completion-reason",
        "concurrent-jobs",
        "force-stop",
        "typed-job",
    ]
    run, worker = await start_job(service, source)
    busy = await service.GetServerInfo()
    assert (busy.runningJobs, busy.readyWorkers) == (1, 2)
    source.ready_count = 1
    assert (await service.GetServerInfo()).readyWorkers == 1
    worker.proxy.finish()
    await outcome(run)


async def test_get_server_info_lists_job_scope_when_the_workers_report_it(
    source: FakeSource,
) -> None:
    source.worker_capabilities = frozenset({"job-scope"})
    service = SupervisorService(source, max_jobs=3)

    info = await service.GetServerInfo()

    assert info.capabilities == [
        "completion-reason",
        "concurrent-jobs",
        "force-stop",
        "typed-job",
        "job-scope",
    ]


async def test_get_server_info_omits_job_scope_when_the_workers_do_not_report_it(
    source: FakeSource,
) -> None:
    service = SupervisorService(source, max_jobs=3)

    info = await service.GetServerInfo()

    assert "job-scope" not in info.capabilities


async def test_a_request_with_an_empty_job_key_runs_counts_and_cannot_be_stopped(
    source: FakeSource,
) -> None:
    service = SupervisorService(source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2)
    first, first_worker = await start_job(service, source, "")
    second, second_worker = await start_job(service, source, "")
    assert await running_jobs(service) == 2
    refused = await service.RunJob(request(""))
    assert refused.reason == "busy"
    assert await service.StopJob(stop("", force=True)) is True
    await settle()
    for worker in (first_worker, second_worker):
        assert cast(FakeTree, worker.tree).killed is False
        assert worker.proxy.stop_requests == []
    first_worker.proxy.finish()
    second_worker.proxy.finish()
    assert (await outcome(first)).reason == "completed"
    assert (await outcome(second)).reason == "completed"


async def test_a_request_with_a_job_key_that_is_not_text_runs_and_cannot_be_stopped(
    source: FakeSource,
) -> None:
    service = SupervisorService(source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2)
    key = cast(Any, None)
    run, worker = await start_job(service, source, key)
    assert await service.StopJob(stop(key, force=True)) is True
    await settle()
    assert cast(FakeTree, worker.tree).killed is False
    assert worker.proxy.stop_requests == []
    worker.proxy.finish()
    assert (await outcome(run)).reason == "completed"
    assert await running_jobs(service) == 0


async def test_register_answers_true(service: SupervisorService) -> None:
    assert await service.Register() is True


async def test_closing_the_service_kills_every_job_without_a_graceful_stop(
    service: SupervisorService, source: FakeSource
) -> None:
    first, first_worker = await start_job(service, source, "a")
    second, second_worker = await start_job(service, source, "b")
    await asyncio.wait_for(service.aclose(), WAIT)
    assert await running_jobs(service) == 0
    for worker in (first_worker, second_worker):
        assert cast(FakeTree, worker.tree).killed is True
        assert worker.proxy.stop_requests == []
    assert {id(w): clean for w, clean in source.released} == {
        id(first_worker): False,
        id(second_worker): False,
    }
    assert (await outcome(first)).reason == "killed"
    assert (await outcome(second)).reason == "killed"


async def test_a_closed_service_refuses_new_jobs(
    service: SupervisorService, source: FakeSource
) -> None:
    await service.aclose()
    result = await service.RunJob(request("a"))
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error == "The server is shutting down"
    assert source.acquire_count == 0


async def test_closing_the_service_ends_a_job_that_is_still_acquiring_its_worker(
    service: SupervisorService, source: FakeSource
) -> None:
    source.acquire_gate = asyncio.Event()
    run = asyncio.ensure_future(service.RunJob(request("a")))
    await asyncio.wait_for(source.acquire_started.wait(), WAIT)
    await asyncio.wait_for(service.aclose(), WAIT)
    result = await outcome(run)
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error == "The server is shutting down"
    assert source.acquire_cancelled == 1
    assert await running_jobs(service) == 0


async def test_closing_the_service_waits_for_a_dropped_clients_sequence(
    source: FakeSource,
) -> None:
    source.survives_kill = True
    service = SupervisorService(source, max_jobs=2, stop_timeout=5.0, kill_confirm=5.0)
    run, worker = await start_job(service, source)
    tree = cast(FakeTree, worker.tree)
    run.cancel()
    await settle()
    closing = asyncio.ensure_future(service.aclose())
    await settle()
    assert closing.done() is False
    tree.exit(137)
    await asyncio.wait_for(closing, WAIT)
    assert source.released == [(worker, False)]
    with pytest.raises(asyncio.CancelledError):
        await run


def test_stop_timings_stay_under_the_handlers_minute() -> None:
    assert COOPERATIVE_STOP_TIMEOUT_SECONDS == 42.0
    assert KILL_CONFIRM_SECONDS == 10.0
    assert COOPERATIVE_STOP_TIMEOUT_SECONDS + KILL_CONFIRM_SECONDS < 60


def typed_request(key: str, tenant: str, resume: int | None = None) -> Any:
    return PythonServerRunRequest(
        jobKey=key,
        resumeVersion=resume,
        command="run",
        job=PythonJobSettings(organizationId="o", tenantId=tenant),
    )


async def test_supervisor_reports_the_runtime_version_used_by_admission(
    source: FakeSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "startup")
    service = SupervisorService(source, max_jobs=2)
    monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "changed")
    other = typed_request("a", "t1", resume=1)
    other.job.runtimeVersion = "changed"

    assert (await service.GetServerInfo()).runtimeVersion == "startup"
    assert (await service.RunJob(other)).reason == "runtime_mismatch"
    assert source.acquire_count == 0


@pytest.mark.parametrize("reason", ["stopped", "failed"])
async def test_pending_acquisition_reserves_the_tenant_only_until_it_ends(
    source: FakeSource, reason: str
) -> None:
    service = SupervisorService(source, max_jobs=2)
    source.acquire_gate = asyncio.Event()
    first = asyncio.create_task(service.RunJob(typed_request("a", "t1")))
    await asyncio.wait_for(source.acquire_started.wait(), WAIT)
    other = typed_request("b", "t2")
    refused = await asyncio.wait_for(service.RunJob(other), WAIT)
    assert refused.reason == "tenant_mismatch"
    assert source.acquire_count == 1

    if reason == "stopped":
        assert await service.StopJob(stop("a"))
    else:
        source.acquire_error = WorkerUnavailable("no worker")
    source.acquire_gate.set()
    assert (await outcome(first)).reason == reason

    source.acquire_error = None
    retry = asyncio.create_task(service.RunJob(other))
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    worker.proxy.finish()
    assert (await outcome(retry)).reason == "completed"
    assert (await service.RunJob(typed_request("c", "t1"))).reason == "tenant_mismatch"


@pytest.mark.parametrize(
    ("code", "error", "reason"),
    [
        (1, "Cannot change to working directory", "failed"),
        (143, "Stopped on request", "stopped"),
    ],
)
async def test_only_a_confirmed_non_start_releases_the_tenant(
    service: SupervisorService, source: FakeSource, code: int, error: str, reason: str
) -> None:
    first = typed_request("a", "t1")
    first.workingDirectory = "relative"
    run = asyncio.create_task(service.RunJob(first))
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    await asyncio.wait_for(worker.proxy.run_started.wait(), WAIT)
    assert (await service.RunJob(typed_request("b", "t2"))).reason == "tenant_mismatch"

    worker.proxy.finish(code, error, WORKER_START_FAILED)
    result = await outcome(run)
    assert (result.exitCode, result.error, result.reason) == (code, error, reason)
    assert source.released == [(worker, False)]

    retry = asyncio.create_task(service.RunJob(typed_request("b", "t2")))
    second = await asyncio.wait_for(source.handed_out.get(), WAIT)
    # A command that actually ran can return the same public outcome.
    second.proxy.finish(code, error, reason)
    assert (await outcome(retry)).reason == reason
    assert (await service.RunJob(typed_request("c", "t1"))).reason == "tenant_mismatch"


async def test_a_lost_worker_reply_keeps_the_tenant(
    service: SupervisorService, source: FakeSource
) -> None:
    run = asyncio.create_task(service.RunJob(typed_request("a", "t1")))
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    worker.proxy.run_error = RuntimeError("lost reply")
    worker.proxy.finish()
    assert (await outcome(run)).reason == "failed"
    assert (await service.RunJob(typed_request("b", "t2"))).reason == "tenant_mismatch"


async def test_one_start_failure_cannot_release_another_jobs_tenant(
    service: SupervisorService, source: FakeSource
) -> None:
    a = asyncio.create_task(service.RunJob(typed_request("a", "t1")))
    first = await asyncio.wait_for(source.handed_out.get(), WAIT)
    b = asyncio.create_task(service.RunJob(typed_request("b", "t1")))
    second = await asyncio.wait_for(source.handed_out.get(), WAIT)
    second.proxy.finish()
    assert (await outcome(b)).reason == "completed"
    first.proxy.finish(1, "bad directory", WORKER_START_FAILED)
    assert (await outcome(a)).reason == "failed"
    assert (await service.RunJob(typed_request("c", "t2"))).reason == "tenant_mismatch"


async def test_a_refused_job_takes_no_worker_and_no_slot(
    source: FakeSource,
) -> None:
    service = SupervisorService(
        source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2, admission=Admission("1")
    )
    pinned = asyncio.ensure_future(service.RunJob(typed_request("a", "t1")))
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    await asyncio.wait_for(worker.proxy.run_started.wait(), WAIT)

    result = await service.RunJob(typed_request("b", "t2"))

    assert (result.exitCode, result.reason) == (78, "tenant_mismatch")
    assert source.acquire_count == 1
    assert await running_jobs(service) == 1
    worker.proxy.finish()
    await outcome(pinned)


async def test_a_service_created_without_an_admission_check_refuses_a_second_tenant(
    source: FakeSource,
) -> None:
    service = SupervisorService(source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2)
    first = asyncio.ensure_future(service.RunJob(typed_request("a", "t1")))
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    await asyncio.wait_for(worker.proxy.run_started.wait(), WAIT)
    worker.proxy.finish()

    completed = await outcome(first)
    refused = await asyncio.wait_for(service.RunJob(typed_request("b", "t2")), 1.0)

    assert completed.exitCode == 0
    assert (refused.exitCode, refused.reason) == (78, "tenant_mismatch")


async def test_a_refused_job_leaves_the_early_stops_alone(
    source: FakeSource,
) -> None:
    admission = Admission("1")
    admission.admit(typed_request("seed", "t1"))
    service = SupervisorService(
        source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2, admission=admission
    )
    await service.StopJob(stop("b"))

    refused = await service.RunJob(typed_request("b", "t2"))
    later = await service.RunJob(request("b"))

    assert refused.reason == "tenant_mismatch"
    assert later.reason == "stopped"


async def test_a_resume_from_another_runtime_is_refused_without_a_worker(
    source: FakeSource,
) -> None:
    service = SupervisorService(
        source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2, admission=Admission("2")
    )
    resume = typed_request("a", "t1", resume=1)
    assert resume.job is not None
    resume.job.runtimeVersion = "1"

    result = await service.RunJob(resume)

    assert (result.exitCode, result.reason) == (78, "runtime_mismatch")
    assert source.acquire_count == 0


@pytest.mark.parametrize("command", ["does_not_exist", "", None, ["run"]])
async def test_an_invalid_command_neither_takes_a_worker_nor_pins_a_tenant(
    source: FakeSource, command: Any
) -> None:
    admission = Admission("1")
    service = SupervisorService(source, max_jobs=1, admission=admission)
    invalid = typed_request("a", "t1")
    invalid.command = command
    source.acquire_error = AssertionError("an invalid command must not take a worker")

    result = await service.RunJob(invalid)

    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error and "command" in result.error
    assert source.acquire_count == 0
    assert await running_jobs(service) == 0
    assert admission.refusal(typed_request("b", "t2")) is None


@pytest.mark.parametrize(
    "key", ["", "not-a-guid", "00000000-0000-0000-0000-000000000000"]
)
async def test_invalid_stream_key_does_not_reserve_or_pin(
    source: FakeSource, key: str
) -> None:
    admission = Admission("1")
    service = SupervisorService(source, max_jobs=1, admission=admission)
    invalid = typed_request(key, "a")
    invalid.streamOutputOverIpc = True
    result = await service.RunJob(invalid)
    assert result.reason == "failed"
    assert result.error and "jobKey" in result.error
    assert source.acquire_count == 0
    assert admission.refusal(typed_request("valid", "b")) is None


async def test_conflicting_tenant_variable_is_refused_before_acquiring_a_worker(
    service: SupervisorService, source: FakeSource
) -> None:
    job = typed_request("a", "t1")
    job.userVariables = {"UIPATH_TENANT_ID": "t2"}
    source.acquire_error = AssertionError("a refused request must not take a worker")

    result = await service.RunJob(job)

    assert (result.exitCode, result.reason) == (78, "tenant_mismatch")
    assert source.acquire_count == 0
    assert await running_jobs(service) == 0


async def test_a_memory_limit_of_the_wrong_type_is_answered_without_a_worker(
    service: SupervisorService, source: FakeSource
) -> None:
    bad = PythonServerRunRequest(
        jobKey="a",
        job=PythonJobSettings(memoryLimitMb="512"),  # type: ignore[arg-type]
    )

    result = await service.RunJob(bad)

    assert (result.exitCode, result.reason) == (1, "failed")
    assert source.acquire_count == 0
    assert await running_jobs(service) == 0


@pytest.mark.parametrize(
    ("case", "reason"),
    [("busy", "busy"), ("duplicate", "failed"), ("stopped", "stopped")],
)
async def test_a_typed_request_answered_without_running_does_not_pin_its_tenant(
    source: FakeSource, case: str, reason: str
) -> None:
    service = SupervisorService(
        source,
        max_jobs=1 if case == "busy" else 2,
        stop_timeout=0.2,
        kill_confirm=0.2,
        admission=Admission("1"),
    )
    occupant = None
    if case != "stopped":
        occupant = asyncio.ensure_future(service.RunJob(request("x")))
        held = await asyncio.wait_for(source.handed_out.get(), WAIT)
        await asyncio.wait_for(held.proxy.run_started.wait(), WAIT)
    else:
        await service.StopJob(stop("a"))

    answered = await service.RunJob(
        typed_request("x" if case == "duplicate" else "a", "a")
    )

    assert answered.reason == reason
    if occupant is not None:
        held.proxy.finish()
        await outcome(occupant)
    other = asyncio.ensure_future(service.RunJob(typed_request("b", "b")))
    worker = await asyncio.wait_for(source.handed_out.get(), WAIT)
    await asyncio.wait_for(worker.proxy.run_started.wait(), WAIT)
    worker.proxy.finish()
    result = await outcome(other)
    assert (result.exitCode, result.reason) == (0, "completed")


class _Collector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.mark.parametrize(
    ("key", "label"),
    [("b", "b"), ("b\n[]" + "x" * 200, "b???" + "x" * 124)],
    ids=["ordinary", "long-multiline"],
)
async def test_a_refusal_is_logged_once_with_the_run_id_and_nothing_else(
    source: FakeSource,
    key: str,
    label: str,
) -> None:
    admission = Admission("1")
    admission.admit(typed_request("seed", "t1"))
    service = SupervisorService(
        source, max_jobs=2, stop_timeout=0.2, kill_confirm=0.2, admission=admission
    )
    secret = typed_request(key, "t2", resume=4)
    assert secret.job is not None
    secret.job.userAccessToken = "TOKEN-VALUE"
    collector = _Collector()
    level = _service.logger.level
    _service.logger.addHandler(collector)
    _service.logger.setLevel(logging.WARNING)
    try:
        await service.RunJob(secret)
    finally:
        _service.logger.removeHandler(collector)
        _service.logger.setLevel(level)

    assert len(collector.records) == 1
    text = collector.records[0].getMessage()
    assert text == f"Refused job {label}-4: tenant_mismatch"
    assert "TOKEN-VALUE" not in text


@pytest.mark.parametrize("value", ["text", ["a"], 3])
async def test_a_job_that_is_not_a_description_is_answered_without_a_worker(
    service: SupervisorService, source: FakeSource, value: Any
) -> None:
    bad = PythonServerRunRequest(jobKey="a", job=value)

    result = await service.RunJob(bad)

    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error is not None and "'job'" in result.error
    assert source.acquire_count == 0
    assert await running_jobs(service) == 0


async def test_a_job_that_is_not_a_description_is_answered_before_admission(
    source: FakeSource,
) -> None:
    service = SupervisorService(
        source, max_jobs=2, admission=Admission(runtime_version())
    )

    result = await service.RunJob(
        PythonServerRunRequest(jobKey="a", job=cast(Any, "text"))
    )

    assert result.reason == "failed"
    assert source.acquire_count == 0


@pytest.mark.parametrize("force", [False, True])
async def test_a_stop_ends_a_job_that_waits_for_a_worker(
    service: SupervisorService, source: FakeSource, force: bool
) -> None:
    source.acquire_gate = asyncio.Event()
    run = asyncio.ensure_future(service.RunJob(request("a")))
    await asyncio.wait_for(source.acquire_started.wait(), WAIT)

    assert await asyncio.wait_for(service.StopJob(stop("a", force=force)), WAIT) is True

    result = await outcome(run)
    assert (result.exitCode, result.reason) == (143, "stopped")
    assert source.acquire_cancelled == 1
    assert await running_jobs(service) == 0
    assert source.released == []


async def test_a_worker_handed_out_as_the_stop_arrives_goes_back_clean(
    service: SupervisorService, source: FakeSource
) -> None:
    source.acquire_gate = asyncio.Event()
    run = asyncio.ensure_future(service.RunJob(request("a")))
    await asyncio.wait_for(source.acquire_started.wait(), WAIT)
    source.acquire_gate.set()
    await asyncio.sleep(0)

    assert await service.StopJob(stop("a")) is True

    result = await outcome(run)
    assert (result.exitCode, result.reason) == (143, "stopped")
    assert len(source.released) == 1
    assert source.released[0][1] is True
    assert source.released[0][0].proxy.run_requests == []
    assert await running_jobs(service) == 0


async def test_a_wait_cancelled_by_closing_is_still_answered_as_shutting_down(
    service: SupervisorService, source: FakeSource
) -> None:
    source.acquire_gate = asyncio.Event()
    run = asyncio.ensure_future(service.RunJob(request("a")))
    await asyncio.wait_for(source.acquire_started.wait(), WAIT)
    closing = asyncio.ensure_future(service.aclose())
    await service.StopJob(stop("a"))
    await asyncio.wait_for(closing, WAIT)

    result = await outcome(run)
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error == "The server is shutting down"
