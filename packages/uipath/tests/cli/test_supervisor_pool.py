import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import pytest

from tests.cli.test_supervisor_worker import _serve_in_background
from tests.cli.utils.supervisor import (  # noqa: F401
    FakeTree,
    fresh_server_state,
    no_default_event_loop,
    settle,
    unique_pipe,
    until,
)
from uipath._cli._supervisor import _pool
from uipath._cli._supervisor._pool import (
    JobApiRelay,
    Worker,
    WorkerPool,
    WorkerUnavailable,
    attach,
    detach,
    new_worker_identity,
)
from uipath._cli._supervisor._process_tree import remove_stale_pipe


class FakeClient:
    def __init__(self, tree: FakeTree, exits: bool) -> None:
        self._tree = tree
        self._exits = exits
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True
        if self._exits:
            self._tree.exit(0)


class FakeFactory:
    def __init__(
        self,
        reusable: bool = True,
        delay: float = 0.0,
        exits_on_detach: bool = True,
        dead_on_arrival: bool = False,
    ) -> None:
        self.model = "spawn"
        self.reusable = reusable
        self.delay = delay
        self.exits_on_detach = exits_on_detach
        self.dead_on_arrival = dead_on_arrival
        self.created_event = asyncio.Event()
        self.calls = 0
        self.workers: list[Worker] = []
        self.cancelled = 0
        self.gate: asyncio.Event | None = None
        self.in_flight = 0
        self.most_in_flight = 0
        self.started = False
        self.closed = False
        self.capabilities: frozenset[str] = frozenset()
        self._failures: list[Exception] = []

    @property
    def created(self) -> int:
        return len(self.workers)

    def fail_next(self, error: Exception) -> None:
        self._failures.append(error)

    async def start(self) -> None:
        self.started = True

    async def create(self) -> Worker:
        self.calls += 1
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.delay:
                await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.in_flight -= 1
        if self._failures:
            raise self._failures.pop(0)
        worker_id, pipe_name = new_worker_identity()
        tree = FakeTree(pid=1000 + self.calls)
        worker = Worker(worker_id, pipe_name, tree)
        worker.client = FakeClient(tree, self.exits_on_detach)
        worker.proxy = object()
        worker.label = f"worker {worker_id}"
        worker.capabilities = self.capabilities
        if self.dead_on_arrival:
            tree.exit(1)
        self.workers.append(worker)
        self.created_event.set()
        return worker

    async def aclose(self) -> None:
        self.closed = True


class Recorder:
    def __init__(self) -> None:
        self.logs: list[Any] = []

    async def SendLog(self, log: Any) -> None:
        self.logs.append(log)

    async def SetResult(self, result: Any) -> bool:
        return True

    async def GetUserAccessToken(self, request: Any) -> str:
        return "token"


def fake(worker: Worker) -> FakeTree:
    return cast(FakeTree, worker.tree)


@pytest.fixture(autouse=True)
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_pool, "RETIRE_GRACE_SECONDS", 0.05)


@pytest.fixture
async def make_pool() -> AsyncIterator[Callable[..., WorkerPool]]:
    pools: list[WorkerPool] = []

    def make(
        factory: FakeFactory,
        spares: int = 1,
        reuse_limit: int = 50,
        idle_seconds: float = 60.0,
    ) -> WorkerPool:
        pool = WorkerPool(factory, spares, reuse_limit, idle_seconds=idle_seconds)
        pools.append(pool)
        return pool

    yield make
    for pool in pools:
        await pool.aclose()


async def test_start_waits_for_the_spares(make_pool: Callable[..., WorkerPool]) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=2)

    await pool.start()

    assert factory.started is True
    assert pool.ready_count == 2
    assert factory.created == 2


@pytest.mark.parametrize("spares", [0, 1])
async def test_start_replaces_a_worker_lost_between_readiness_checks(
    make_pool: Callable[..., WorkerPool],
    monkeypatch: pytest.MonkeyPatch,
    spares: int,
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=spares)
    alive = FakeTree.alive

    def exit_after_check(tree: FakeTree) -> bool:
        was_alive = alive(tree)
        if len(factory.workers) == 1:
            tree.exit(1)
        return was_alive

    monkeypatch.setattr(FakeTree, "alive", exit_after_check)
    await asyncio.wait_for(pool.start(), timeout=1)
    await settle()

    assert factory.calls == 2
    assert pool.ready_count == 1
    assert cast(FakeTree, factory.workers[0].tree).closed
    assert await pool.acquire() is factory.workers[1]


async def test_start_raises_when_a_spare_cannot_be_created(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    factory.fail_next(RuntimeError("no interpreter"))
    pool = make_pool(factory, spares=1)

    with pytest.raises(WorkerUnavailable, match="no interpreter") as info:
        await pool.start()

    assert isinstance(info.value.__cause__, RuntimeError)


async def test_acquire_hands_out_a_ready_worker_and_replaces_it(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1)
    await pool.start()

    worker = await pool.acquire()
    await settle()

    assert worker.proxy is not None
    assert pool.ready_count == 1
    assert factory.created == 2


async def test_acquire_counts_the_jobs_a_worker_has_run(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=0)

    worker = await pool.acquire()
    assert worker.jobs_run == 1
    pool.release(worker, clean=True)
    again = await pool.acquire()

    assert again is worker
    assert again.jobs_run == 2


async def test_a_burst_creates_workers_side_by_side(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    factory.gate = asyncio.Event()
    pool = make_pool(factory, spares=1)

    acquiring = asyncio.gather(*(pool.acquire() for _ in range(4)))
    await until(lambda: factory.most_in_flight >= 4, message="creation is serial")
    factory.gate.set()
    workers = await asyncio.wait_for(acquiring, 30)

    assert len({w.worker_id for w in workers}) == 4


async def test_a_clean_reusable_worker_is_handed_out_again(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=0)
    worker = await pool.acquire()

    pool.release(worker, clean=True)

    assert await pool.acquire() is worker
    assert fake(worker).closed is False


@pytest.mark.parametrize("limit", [1, 2])
async def test_a_worker_is_retired_at_the_reuse_limit(
    make_pool: Callable[..., WorkerPool],
    limit: int,
) -> None:
    pool = make_pool(FakeFactory(), spares=0, reuse_limit=limit)
    worker = await pool.acquire()
    if limit == 2:
        assert not worker.single_use
        pool.release(worker, clean=True)
        assert await pool.acquire() is worker
    assert worker.single_use

    pool.release(worker, clean=True)
    await settle()

    assert fake(worker).closed is True
    assert await pool.acquire() is not worker


async def test_an_unclean_worker_is_retired(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=0)
    worker = await pool.acquire()

    pool.release(worker, clean=False)
    await settle()

    assert fake(worker).closed is True
    assert worker.client is None
    assert await pool.acquire() is not worker


async def test_a_single_use_factory_never_reuses(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(reusable=False), spares=0)
    worker = await pool.acquire()

    pool.release(worker, clean=True)
    await settle()

    assert fake(worker).closed is True
    assert await pool.acquire() is not worker


async def test_a_single_use_worker_is_never_reused_whatever_the_factory_says(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(reusable=True), spares=0)
    worker = await pool.acquire()
    worker.single_use = True

    pool.release(worker, clean=True)
    await settle()

    assert fake(worker).closed is True
    assert await pool.acquire() is not worker


async def test_a_released_worker_loses_its_relay_target(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=0)
    worker = await pool.acquire()
    worker.relay.target = Recorder()

    pool.release(worker, clean=True)

    assert worker.relay.target is None


async def test_a_worker_that_ignores_detach_is_killed(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory(exits_on_detach=False)
    pool = make_pool(factory, spares=0)
    worker = await pool.acquire()

    pool.release(worker, clean=False)
    await until(lambda: fake(worker).closed)

    assert fake(worker).killed is True


async def test_a_ready_worker_that_died_is_skipped(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=2)
    await pool.start()
    alive, dead = factory.workers
    fake(dead).exit(1)

    worker = await pool.acquire()
    await settle()

    assert worker is alive
    assert fake(dead).closed is True


async def test_an_exited_older_spare_is_replaced_even_when_a_newer_one_is_alive(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=2)
    await pool.start()
    older, newer = factory.workers
    fake(older).exit(1)

    worker = await pool.acquire()
    await settle()

    assert worker is newer
    assert fake(older).closed
    assert pool.ready_count == 2
    pool.release(worker, clean=False)


async def test_a_failed_creation_reaches_the_waiting_job(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    factory.fail_next(RuntimeError("no interpreter"))
    pool = make_pool(factory, spares=0)

    with pytest.raises(WorkerUnavailable, match="no interpreter") as info:
        await pool.acquire()

    assert isinstance(info.value.__cause__, RuntimeError)


async def test_a_failed_creation_fails_one_waiter_and_the_others_still_get_workers(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory(delay=0.05)
    factory.fail_next(RuntimeError("boom"))
    pool = make_pool(factory, spares=0)

    results = await asyncio.gather(
        *(pool.acquire() for _ in range(3)), return_exceptions=True
    )

    failures = [r for r in results if isinstance(r, WorkerUnavailable)]
    workers = [r for r in results if isinstance(r, Worker)]
    assert len(failures) == 1
    assert len(workers) == 2
    assert workers[0] is not workers[1]


async def test_a_failed_spare_does_not_fail_a_later_job(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1)
    await pool.start()
    factory.fail_next(RuntimeError("flaky"))
    await pool.acquire()
    await settle()

    worker = await pool.acquire()

    assert worker.proxy is not None


async def test_a_failed_spare_does_not_fail_a_job_another_creation_serves(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1)
    await pool.start()
    first_gate = asyncio.Event()
    factory.gate = first_gate
    factory.fail_next(RuntimeError("flaky"))
    first_job_worker = await pool.acquire()
    second_job = asyncio.ensure_future(pool.acquire())
    await settle()
    assert factory.in_flight == 2

    factory.gate = asyncio.Event()
    first_gate.set()
    worker = await second_job

    assert worker is not first_job_worker
    assert pool.ready_count == 0


async def test_a_failed_spare_is_not_retried_by_itself(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1)
    await pool.start()
    factory.fail_next(RuntimeError("flaky"))
    await pool.acquire()

    await settle()
    await asyncio.sleep(0.05)

    assert factory.calls == 2
    assert pool.ready_count == 0


async def test_aclose_ends_ready_and_warming_workers(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=2)
    await pool.start()
    factory.delay = 30.0
    handed_out = await pool.acquire()
    await settle()
    ready = [w for w in factory.workers if w is not handed_out]

    await pool.aclose()

    assert factory.cancelled == 1
    assert all(fake(w).closed for w in ready)
    assert factory.closed is True
    pool.release(handed_out, clean=True)
    await settle()
    assert fake(handed_out).closed is True


async def test_acquire_after_aclose_raises_and_waiters_are_failed(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(delay=30.0), spares=0)
    waiter = asyncio.ensure_future(pool.acquire())
    await settle()

    await pool.aclose()

    with pytest.raises(WorkerUnavailable, match="closed"):
        await waiter
    with pytest.raises(WorkerUnavailable, match="closed"):
        await pool.acquire()


async def test_a_worker_released_after_aclose_is_retired(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=0)
    worker = await pool.acquire()
    await pool.aclose()

    pool.release(worker, clean=True)
    await settle()

    assert fake(worker).closed is True


async def test_aclose_is_idempotent(make_pool: Callable[..., WorkerPool]) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1)
    await pool.start()

    await pool.aclose()
    await pool.aclose()

    assert factory.closed is True
    assert pool.ready_count == 0


async def test_the_model_is_read_from_the_factory_each_time(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=0)

    assert pool.model == "spawn"
    factory.model = "fork"

    assert pool.model == "fork"


async def test_the_relay_forwards_a_token_reply_unconverted() -> None:
    class Target:
        def __init__(self, reply: Any) -> None:
            self.reply = reply

        async def GetUserAccessToken(self, request: Any) -> Any:
            return self.reply

    relay = JobApiRelay()

    relay.target = Target(None)
    assert await relay.GetUserAccessToken("request") is None
    relay.target = Target("tok")
    assert await relay.GetUserAccessToken("request") == "tok"


async def test_the_relay_forwards_to_its_target_only() -> None:
    relay = JobApiRelay()
    recorder = Recorder()

    await relay.SendLog("first")
    assert await relay.SetResult("result") is False
    with pytest.raises(RuntimeError):
        await relay.GetUserAccessToken("request")

    relay.target = recorder
    await relay.SendLog("log")

    assert recorder.logs == ["log"]
    assert await relay.SetResult("result") is True
    assert await relay.GetUserAccessToken("request") == "token"


async def test_start_without_spares_creates_one_worker_and_knows_its_capabilities(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    factory.capabilities = frozenset({"job-scope"})
    pool = make_pool(factory, spares=0)

    await pool.start()

    assert pool.ready_count == 1
    assert factory.created == 1
    assert pool.worker_capabilities == frozenset({"job-scope"})


async def test_the_worker_created_at_start_without_spares_is_retired_when_idle(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=0, idle_seconds=0.1)
    await pool.start()

    await until(lambda: pool.ready_count == 0)
    await until(lambda: factory.workers[0].client is None)

    assert factory.created == 1


async def test_switch_to_spawn_immediately_drops_the_fork_confinement_capability(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    factory.model = "fork"
    factory.capabilities = frozenset({"job-scope", "file-confinement"})
    pool = make_pool(factory, spares=1)
    await pool.start()
    assert pool.worker_capabilities == factory.capabilities

    factory.model = "spawn"
    assert pool.worker_capabilities == frozenset({"job-scope"})


async def test_the_pool_reports_the_capabilities_of_its_newest_worker(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    factory.capabilities = frozenset({"job-scope"})
    pool = make_pool(factory, spares=1)
    assert pool.worker_capabilities == frozenset()

    await pool.start()

    assert pool.worker_capabilities == frozenset({"job-scope"})


async def _pool_with_two_ready_workers(
    make_pool: Callable[..., WorkerPool],
    first: frozenset[str],
    second: frozenset[str],
) -> tuple[WorkerPool, FakeFactory, Worker]:
    factory = FakeFactory()
    factory.capabilities = first
    pool = make_pool(factory, spares=1)
    await pool.start()
    factory.capabilities = second
    older = await pool.acquire()
    await until(lambda: pool.ready_count == 1)
    pool.release(older, clean=True)
    assert pool.ready_count == 2
    return pool, factory, older


async def test_ready_workers_with_different_capabilities_report_the_intersection(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool, _, _ = await _pool_with_two_ready_workers(
        make_pool, frozenset({"job-scope", "other"}), frozenset({"other"})
    )

    assert pool.worker_capabilities == frozenset({"other"})


async def test_a_capability_appears_when_the_worker_lacking_it_is_taken(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool, _, older = await _pool_with_two_ready_workers(
        make_pool, frozenset(), frozenset({"job-scope"})
    )
    assert pool.worker_capabilities == frozenset()

    taken = await pool.acquire()

    assert taken is older
    assert pool.worker_capabilities == frozenset({"job-scope"})


async def test_a_capability_appears_when_the_worker_lacking_it_is_retired(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool, _, older = await _pool_with_two_ready_workers(
        make_pool, frozenset(), frozenset({"job-scope"})
    )
    taken = await pool.acquire()
    assert taken is older

    pool.release(taken, clean=False)

    assert pool.worker_capabilities == frozenset({"job-scope"})


async def test_a_newest_worker_lacking_a_capability_removes_it(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool, _, _ = await _pool_with_two_ready_workers(
        make_pool, frozenset({"job-scope"}), frozenset()
    )

    assert pool.worker_capabilities == frozenset()


class _ScriptedClient:
    instances: list["_ScriptedClient"] = []
    info_answers = True

    def __init__(self, **kwargs: Any) -> None:
        self.closed = False
        self.instances.append(self)

    def get_proxy(self, contract: Any) -> Any:
        client = self

        class Proxy:
            async def Register(self) -> bool:
                return True

            async def GetServerInfo(self) -> Any:
                if not client.info_answers:
                    await asyncio.Event().wait()
                return type("Info", (), {"capabilities": ["job-scope"]})()

        return Proxy()

    async def aclose(self) -> None:
        self.closed = True


async def test_attach_reads_the_capabilities_from_the_workers_server_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("uipath_ipc.IpcClient", _ScriptedClient)
    monkeypatch.setattr(_ScriptedClient, "info_answers", True)
    worker_id, pipe_name = new_worker_identity()
    worker = Worker(worker_id, pipe_name, FakeTree())

    await attach(worker, timeout=5.0)

    assert worker.capabilities == frozenset({"job-scope"})
    assert worker.client is not None


async def test_attach_fails_for_a_worker_whose_server_info_never_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("uipath_ipc.IpcClient", _ScriptedClient)
    monkeypatch.setattr(_ScriptedClient, "info_answers", False)
    monkeypatch.setattr(_pool, "_ATTEMPT_TIMEOUT_SECONDS", 0.1)
    _ScriptedClient.instances.clear()
    worker_id, pipe_name = new_worker_identity()
    worker = Worker(worker_id, pipe_name, FakeTree())

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(attach(worker, timeout=0.3), 5.0)

    assert worker.client is None
    assert worker.capabilities == frozenset()
    assert _ScriptedClient.instances[0].closed is True


async def test_attach_gives_up_when_the_worker_process_dies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_pool, "_ATTEMPT_TIMEOUT_SECONDS", 0.2)
    worker_id, pipe_name = new_worker_identity()
    tree = FakeTree()
    worker = Worker(worker_id, pipe_name, tree)
    task = asyncio.ensure_future(attach(worker, timeout=30.0))
    await asyncio.sleep(0.1)

    tree.exit(1)

    with pytest.raises(RuntimeError, match=worker_id):
        await asyncio.wait_for(task, 5.0)
    assert worker.client is None
    assert worker.proxy is None


async def test_attach_times_out_when_nobody_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_pool, "_ATTEMPT_TIMEOUT_SECONDS", 0.1)
    worker_id, pipe_name = new_worker_identity()
    worker = Worker(worker_id, pipe_name, FakeTree())

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(attach(worker, timeout=0.3), 5.0)

    assert worker.client is None


@pytest.mark.usefixtures("fresh_server_state")
async def test_attach_and_detach_against_a_real_worker() -> None:
    pipe = unique_pipe("uipath-worker-test")
    thread = _serve_in_background(pipe)
    worker = Worker("real", pipe, FakeTree())
    try:
        await attach(worker, timeout=30.0)

        assert worker.client is not None
        assert worker.label == "worker real"
        assert await worker.proxy.Register() is True

        await detach(worker)
        await asyncio.to_thread(thread.join, 10)

        assert worker.client is None
        assert worker.proxy is None
        assert not thread.is_alive()
    finally:
        await detach(worker)
        remove_stale_pipe(pipe)


async def test_a_clean_release_feeds_a_waiting_caller(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=0)
    first = await pool.acquire()
    factory.delay = 0.2
    waiter = asyncio.ensure_future(pool.acquire())
    await settle()

    pool.release(first, clean=True)

    assert await asyncio.wait_for(waiter, 1.0) is first
    assert pool.ready_count == 0
    await until(lambda: pool.ready_count == 1)
    assert factory.created == 2
    assert factory.workers[1] is not first


async def test_the_ready_count_leaves_out_a_spare_that_exited(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1)
    await pool.start()
    assert pool.ready_count == 1

    fake(factory.workers[0]).exit(1)

    assert pool.ready_count == 0


async def test_a_cancelled_acquire_leaves_no_waiter_behind(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory(delay=0.1)
    pool = make_pool(factory, spares=0)
    task = asyncio.ensure_future(pool.acquire())
    await settle()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await until(lambda: pool.ready_count == 1)

    worker = await asyncio.wait_for(pool.acquire(), 0.05)
    assert worker is factory.workers[0]
    assert pool.ready_count == 0


async def test_a_cancelled_acquire_that_was_already_given_a_worker_gives_it_back(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=0)
    first = await pool.acquire()
    factory.delay = 30.0
    task = asyncio.ensure_future(pool.acquire())
    await settle()

    pool.release(first, clean=True)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert pool.ready_count == 1
    assert first.jobs_run == 1
    assert await asyncio.wait_for(pool.acquire(), 0.05) is first
    assert first.jobs_run == 2
    assert pool.ready_count == 0


async def test_a_worker_given_back_by_a_cancelled_acquire_is_trimmed(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=0, idle_seconds=0.1)
    first = await pool.acquire()
    factory.delay = 30.0
    task = asyncio.ensure_future(pool.acquire())
    await settle()
    pool.release(first, clean=True)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert pool.ready_count == 1

    await until(lambda: pool.ready_count == 0)
    await until(lambda: fake(first).closed)


async def test_a_cancelled_acquire_after_aclose_retires_its_worker(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory(delay=0.05)
    pool = make_pool(factory, spares=0)
    task = asyncio.ensure_future(pool.acquire())
    await factory.created_event.wait()

    task.cancel()
    await pool.aclose()
    with pytest.raises(asyncio.CancelledError):
        await task
    await settle()

    assert pool.ready_count == 0
    assert fake(factory.workers[0]).closed is True


async def test_a_worker_that_dies_right_after_it_starts_fails_the_waiting_job(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory(dead_on_arrival=True)
    pool = make_pool(factory, spares=0)

    with pytest.raises(WorkerUnavailable, match="exited right after it started"):
        await asyncio.wait_for(pool.acquire(), 2.0)

    await settle()
    assert fake(factory.workers[0]).closed is True
    assert factory.calls == 1


async def test_a_spare_that_dies_right_after_it_starts_is_not_replaced_in_a_loop(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1)
    await pool.start()
    factory.dead_on_arrival = True
    await pool.acquire()

    await settle()
    await asyncio.sleep(0.05)

    assert factory.calls == 2
    assert pool.ready_count == 0


async def burst_then_release(pool: WorkerPool, size: int) -> list[Worker]:
    workers = list(await asyncio.gather(*(pool.acquire() for _ in range(size))))
    for worker in workers:
        pool.release(worker, clean=True)
    return workers


async def test_idle_workers_above_the_spares_are_retired_after_the_idle_period(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=1, idle_seconds=0.1)
    await pool.start()

    workers = await burst_then_release(pool, 4)
    assert pool.ready_count == 5

    await until(lambda: pool.ready_count == 1)
    kept = await pool.acquire()
    assert kept is workers[-1]
    await until(lambda: all(fake(w).closed for w in workers[:-1]))


async def test_a_worker_used_again_before_its_period_is_over_is_kept(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=1, idle_seconds=0.3)
    await pool.start()
    first = await pool.acquire()
    await settle()
    pool.release(first, clean=True)
    assert pool.ready_count == 2
    await asyncio.sleep(0.1)

    used = await pool.acquire()
    assert used is first
    pool.release(used, clean=True)

    await until(lambda: pool.ready_count == 1)
    assert fake(first).closed is False
    assert (await pool.acquire()) is first


async def test_nothing_is_trimmed_at_or_below_the_spares(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=2, idle_seconds=0.05)
    await pool.start()

    await asyncio.sleep(0.3)

    assert pool.ready_count == 2
    assert pool._trim_timer is None


async def test_closing_the_pool_cancels_the_trim_timer(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=1, idle_seconds=60.0)
    await pool.start()
    await burst_then_release(pool, 2)
    timer = pool._trim_timer
    assert timer is not None

    await pool.aclose()

    assert timer.cancelled() is True
    assert pool._trim_timer is None


async def test_a_worker_released_as_not_clean_is_replaced_for_waiting_callers(
    make_pool: Callable[..., WorkerPool],
) -> None:
    factory = FakeFactory()
    pool = make_pool(factory, spares=0)
    held = await pool.acquire()
    factory.delay = 0.1
    callers = [asyncio.ensure_future(pool.acquire()) for _ in range(2)]
    await settle()

    pool.release(held, clean=False)

    served = await asyncio.wait_for(asyncio.gather(*callers), 5.0)
    assert held not in served
    assert len({w.worker_id for w in served}) == 2
    assert factory.created == 3


class OutputTree(FakeTree):
    def __init__(self) -> None:
        super().__init__(pid=5000)
        self.output = asyncio.StreamReader()
        self.ended_when_closed: bool | None = None

    def close(self) -> None:
        self.ended_when_closed = self.output.at_eof()
        super().close()


def output_worker() -> tuple[Worker, OutputTree]:
    tree = OutputTree()
    worker = Worker("w-out", "pipe-out", cast(Any, tree))
    worker.client = FakeClient(tree, True)
    return worker, tree


async def test_the_output_of_a_retired_worker_is_read_to_its_end_before_its_tree_closes(
    make_pool: Callable[..., WorkerPool],
) -> None:
    pool = make_pool(FakeFactory(), spares=0)
    worker, tree = output_worker()
    asyncio.get_running_loop().call_later(0.2, tree.output.feed_eof)

    pool.release(worker, clean=False)
    await until(lambda: tree.closed)

    assert tree.ended_when_closed is True


async def test_an_output_that_never_ends_holds_the_close_for_a_bounded_time(
    make_pool: Callable[..., WorkerPool], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_pool, "OUTPUT_DRAIN_SECONDS", 0.1)
    pool = make_pool(FakeFactory(), spares=0)
    worker, tree = output_worker()

    pool.release(worker, clean=False)
    await until(lambda: tree.closed)

    assert tree.ended_when_closed is False
