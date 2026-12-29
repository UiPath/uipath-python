from __future__ import annotations

import asyncio
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Awaitable, Callable, Iterator

import pytest

from tests.cli.utils.workspace_fakes import (
    OPTED_IN,
    REGISTRY,
    FakeSdk,
    FileRuntime,
    MemoryStorage,
    ScopedTraceManager,
    SlowClosingRuntime,
    StoppedRuntime,
    WorkspaceFactory,
)
from uipath.core.events import EventBus
from uipath.core.tracing import UiPathTraceManager
from uipath.eval.helpers import EvalHelpers
from uipath.eval.runtime import UiPathEvalContext, UiPathEvalRuntime, evaluate
from uipath.eval.runtime._types import EvaluationRuntimeException
from uipath.eval.runtime.events import EvalSetRunCreatedEvent, EvaluationEvents
from uipath.runtime import UiPathRuntimeFactorySettings, UiPathRuntimeStatus

JOB_ID = str(uuid.uuid4())
EVAL_SET = Path(__file__).parent / "evals" / "eval-sets" / "default.json"


async def _eval_context(items: int = 1) -> UiPathEvalContext:
    evaluation_set, _ = EvalHelpers.load_eval_set(str(EVAL_SET))
    first = evaluation_set.evaluations[0]
    evaluation_set.evaluations = [first] + [
        first.model_copy(update={"id": str(uuid.uuid4())}) for _ in range(items - 1)
    ]
    context = UiPathEvalContext()
    context.execution_id = str(uuid.uuid4())
    context.job_id = JOB_ID
    context.evaluation_set = evaluation_set
    context.runtime_schema = await FileRuntime().get_schema()
    context.evaluators = await EvalHelpers.load_evaluators(
        str(EVAL_SET), evaluation_set, agent_model=None
    )
    return context


def _suspending_factory(
    storage: MemoryStorage,
    settings: UiPathRuntimeFactorySettings | None = OPTED_IN,
) -> WorkspaceFactory:
    return WorkspaceFactory(
        FileRuntime(write="draft", status=UiPathRuntimeStatus.SUSPENDED),
        storage=storage,
        settings=settings,
    )


@pytest.fixture
def trace_manager() -> Iterator[UiPathTraceManager]:
    manager = ScopedTraceManager()
    yield manager
    manager.shutdown()


async def test_eval_uploads_each_suspended_item_workspace(
    sdk: FakeSdk, trace_manager: UiPathTraceManager
) -> None:
    context = await _eval_context(items=2)
    storage = MemoryStorage()

    await evaluate(_suspending_factory(storage), trace_manager, context, EventBus())

    item_ids = [item.id for item in context.evaluation_set.evaluations]
    assert list(sdk.attachments.blobs.values()) == [b"draft"] * len(item_ids)
    assert {key[0] for key in storage.values if key[1:] == REGISTRY} == set(item_ids)


async def _run_with_evaluate(
    factory: WorkspaceFactory,
    trace_manager: UiPathTraceManager,
    context: UiPathEvalContext,
    event_bus: EventBus,
) -> None:
    await evaluate(factory, trace_manager, context, event_bus)


async def _run_without_context_manager(
    factory: WorkspaceFactory,
    trace_manager: UiPathTraceManager,
    context: UiPathEvalContext,
    event_bus: EventBus,
) -> None:
    await UiPathEvalRuntime(context, factory, trace_manager, event_bus).execute()


@pytest.mark.parametrize(
    "run",
    [_run_with_evaluate, _run_without_context_manager],
    ids=["evaluate", "direct"],
)
async def test_eval_set_run_carries_the_factory_agent_type(
    run: Callable[
        [WorkspaceFactory, UiPathTraceManager, UiPathEvalContext, EventBus],
        Awaitable[None],
    ],
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
) -> None:
    created: list[EvalSetRunCreatedEvent] = []

    async def on_created(event: EvalSetRunCreatedEvent) -> None:
        created.append(event)

    event_bus = EventBus()
    event_bus.subscribe(EvaluationEvents.CREATE_EVAL_SET_RUN, on_created)
    settings = UiPathRuntimeFactorySettings(
        managed_workspace=True, agent_type="uipath_coded"
    )

    await run(
        _suspending_factory(MemoryStorage(), settings),
        trace_manager,
        await _eval_context(),
        event_bus,
    )
    await event_bus.wait_for_all()

    assert [event.agent_type for event in created] == ["uipath_coded"]


async def test_eval_item_keeps_the_agent_error_when_cleanup_also_fails(
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
    workspaces: Path,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    context = await _eval_context()
    runtime = FileRuntime(
        write="draft", fail="agent failed", close_error="runtime close failed"
    )
    eval_runtime = UiPathEvalRuntime(
        context,
        WorkspaceFactory(runtime, storage=MemoryStorage()),
        trace_manager,
        EventBus(),
    )

    with pytest.raises(EvaluationRuntimeException) as raised:
        await eval_runtime.execute_runtime(
            context.evaluation_set.evaluations[0], str(uuid.uuid4())
        )

    assert str(raised.value.root_exception) == "agent failed"
    assert runtime.disposed
    assert "runtime close failed" in cleanup_log.text


async def test_eval_item_keeps_a_faulted_result_when_cleanup_fails(
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
    workspaces: Path,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    context = await _eval_context()
    eval_runtime = UiPathEvalRuntime(
        context,
        WorkspaceFactory(
            FileRuntime(
                write="draft",
                status=UiPathRuntimeStatus.FAULTED,
                close_error="runtime close failed",
            ),
            storage=MemoryStorage(),
        ),
        trace_manager,
        EventBus(),
    )

    output = await eval_runtime.execute_runtime(
        context.evaluation_set.evaluations[0], str(uuid.uuid4())
    )

    assert output.result.status == UiPathRuntimeStatus.FAULTED
    assert "runtime close failed" in cleanup_log.text


async def test_eval_item_keeps_a_suspended_result_when_cleanup_fails(
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
    workspaces: Path,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    context = await _eval_context()
    eval_runtime = UiPathEvalRuntime(
        context,
        WorkspaceFactory(
            FileRuntime(
                write="draft",
                status=UiPathRuntimeStatus.SUSPENDED,
                close_error="runtime close failed",
            ),
            storage=MemoryStorage(),
        ),
        trace_manager,
        EventBus(),
    )

    output = await eval_runtime.execute_runtime(
        context.evaluation_set.evaluations[0], str(uuid.uuid4())
    )

    assert output.result.status == UiPathRuntimeStatus.SUSPENDED
    assert "runtime close failed" in cleanup_log.text


class StoppedWhileClosingRuntime(FileRuntime):
    async def dispose(self) -> None:
        await super().dispose()
        raise asyncio.CancelledError()


async def test_eval_item_stopped_while_closing_keeps_the_stop_when_the_delete_fails(
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
    workspaces: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def locked(path: str) -> None:
        raise PermissionError(f"{path} is in use")

    monkeypatch.setattr(
        "uipath.runtime.workspace.workspace.shutil", SimpleNamespace(rmtree=locked)
    )
    context = await _eval_context()
    eval_runtime = UiPathEvalRuntime(
        context,
        WorkspaceFactory(
            StoppedWhileClosingRuntime(write="draft"), storage=MemoryStorage()
        ),
        trace_manager,
        EventBus(),
    )

    with pytest.raises(asyncio.CancelledError):
        await eval_runtime.execute_runtime(
            context.evaluation_set.evaluations[0], str(uuid.uuid4())
        )


async def test_eval_item_stopped_during_workspace_cleanup_reports_the_stop(
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
    workspaces: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleting = threading.Event()
    release = threading.Event()

    def slow_delete(path: str) -> None:
        deleting.set()
        release.wait(5)

    monkeypatch.setattr(
        "uipath.runtime.workspace.workspace.shutil",
        SimpleNamespace(rmtree=slow_delete),
    )
    context = await _eval_context()
    eval_runtime = UiPathEvalRuntime(
        context,
        WorkspaceFactory(
            FileRuntime(write="draft", fail="agent failed"), storage=MemoryStorage()
        ),
        trace_manager,
        EventBus(),
    )
    item = asyncio.create_task(
        eval_runtime.execute_runtime(
            context.evaluation_set.evaluations[0], str(uuid.uuid4())
        )
    )

    try:
        assert await asyncio.to_thread(deleting.wait, 5)
        item.cancel()
        with pytest.raises(asyncio.CancelledError):
            await item
    finally:
        release.set()


async def test_eval_item_stopped_while_running_stays_stopped_when_cleanup_fails(
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
    workspaces: Path,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    context = await _eval_context()
    runtime = StoppedRuntime(write="draft", close_error="runtime close failed")
    eval_runtime = UiPathEvalRuntime(
        context,
        WorkspaceFactory(runtime, storage=MemoryStorage()),
        trace_manager,
        EventBus(),
    )

    with pytest.raises(asyncio.CancelledError):
        await eval_runtime.execute_runtime(
            context.evaluation_set.evaluations[0], str(uuid.uuid4())
        )

    assert runtime.disposed
    assert "runtime close failed" in cleanup_log.text


class StoppedSlowClosingRuntime(StoppedRuntime, SlowClosingRuntime):
    pass


async def test_eval_item_stopped_again_while_closing_gives_up_closing(
    sdk: FakeSdk,
    trace_manager: UiPathTraceManager,
    workspaces: Path,
) -> None:
    context = await _eval_context()
    runtime = StoppedSlowClosingRuntime(write="draft")
    eval_runtime = UiPathEvalRuntime(
        context,
        WorkspaceFactory(runtime, storage=MemoryStorage()),
        trace_manager,
        EventBus(),
    )
    item = asyncio.create_task(
        eval_runtime.execute_runtime(
            context.evaluation_set.evaluations[0], str(uuid.uuid4())
        )
    )

    try:
        await asyncio.wait_for(runtime.closing.wait(), 5)
        item.cancel("force stop")
        done, _ = await asyncio.wait([item], timeout=5)
    finally:
        runtime.release.set()

    assert done == {item}
    assert item.cancelled()
    assert not runtime.closed
