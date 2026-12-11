"""Tests for how an eval item's spans cross suspend and resume (PC-5874).

A run that suspends stores only its own spans as a new part; only the run that
finishes loads every part, so a job that suspends many times no longer reloads
and rewrites its whole trajectory on each resume.
"""

import json
import logging
import uuid
from pathlib import Path
from typing import Any, AsyncGenerator

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan

from uipath.core.events import EventBus
from uipath.core.tracing import UiPathTraceManager
from uipath.eval.helpers import EvalHelpers
from uipath.eval.runtime import UiPathEvalContext, UiPathEvalRuntime
from uipath.eval.runtime._spans import (
    LEGACY_SPANS_NAMESPACE,
    SPAN_PART_COUNT_NAMESPACE,
    SPAN_PARTS_NAMESPACE,
    load_execution_spans,
    save_execution_spans,
    serialize_span,
)
from uipath.runtime import (
    UiPathExecuteOptions,
    UiPathRuntimeEvent,
    UiPathRuntimeFactorySettings,
    UiPathRuntimeResult,
    UiPathRuntimeStatus,
    UiPathStreamOptions,
)
from uipath.runtime.schema import UiPathRuntimeSchema

EVAL_SET = Path(__file__).parent / "evals" / "eval-sets" / "default.json"
EXECUTION_ID = "job-1"
ITEM_ID = "item-1"


class JsonStorage:
    """Round-trips values through JSON, as the SQLite runtime storage does."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str, str], str | None] = {}
        self.reads: list[tuple[str, str]] = []

    async def set_value(
        self, runtime_id: str, namespace: str, key: str, value: Any
    ) -> None:
        self.values[(runtime_id, namespace, key)] = (
            None if value is None else json.dumps(value)
        )

    async def get_value(self, runtime_id: str, namespace: str, key: str) -> Any:
        self.reads.append((namespace, key))
        raw = self.values.get((runtime_id, namespace, key))
        return None if raw is None else json.loads(raw)

    def stored(self, namespace: str, key: str) -> Any:
        raw = self.values.get((EXECUTION_ID, namespace, key))
        return None if raw is None else json.loads(raw)


def _spans(*names: str) -> list[ReadableSpan]:
    return [ReadableSpan(name=n, attributes={"input": f"prompt of {n}"}) for n in names]


def _names(spans: list[ReadableSpan]) -> list[str]:
    return [s.name for s in spans]


class TestSpanParts:
    async def test_load_returns_every_part_oldest_first(self) -> None:
        storage = JsonStorage()
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("a1", "a2"), append=False
        )
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("b1"), append=True
        )
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("c1", "c2"), append=True
        )

        loaded = await load_execution_spans(storage, EXECUTION_ID, ITEM_ID)

        assert _names(loaded) == ["a1", "a2", "b1", "c1", "c2"]
        assert loaded[0].attributes == {"input": "prompt of a1"}

    async def test_append_stores_only_the_new_spans(self) -> None:
        storage = JsonStorage()
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("a1", "a2"), append=False
        )
        storage.reads.clear()

        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("b1"), append=True
        )

        part = storage.stored(SPAN_PARTS_NAMESPACE, f"{ITEM_ID}:1")
        assert [s["name"] for s in part["spans"]] == ["b1"]
        assert storage.stored(SPAN_PART_COUNT_NAMESPACE, ITEM_ID) == {"count": 2}
        # Only the part count is read: earlier parts stay in storage.
        assert storage.reads == [(SPAN_PART_COUNT_NAMESPACE, ITEM_ID)]

    async def test_fresh_run_drops_earlier_parts_and_legacy_spans(self) -> None:
        storage = JsonStorage()
        await storage.set_value(
            EXECUTION_ID,
            LEGACY_SPANS_NAMESPACE,
            ITEM_ID,
            {"spans": [serialize_span(s) for s in _spans("old")]},
        )
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("a1"), append=True
        )

        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("fresh"), append=False
        )

        loaded = await load_execution_spans(storage, EXECUTION_ID, ITEM_ID)
        assert _names(loaded) == ["fresh"]

    async def test_spans_stored_before_parts_load_first(self) -> None:
        storage = JsonStorage()
        # A job suspended by a version that stored all spans as one value.
        await storage.set_value(
            EXECUTION_ID,
            LEGACY_SPANS_NAMESPACE,
            ITEM_ID,
            {"spans": [serialize_span(s) for s in _spans("old1", "old2")]},
        )
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("new1"), append=True
        )

        loaded = await load_execution_spans(storage, EXECUTION_ID, ITEM_ID)

        assert _names(loaded) == ["old1", "old2", "new1"]

    async def test_missing_part_is_skipped_with_a_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        storage = JsonStorage()
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("a1"), append=False
        )
        await save_execution_spans(
            storage, EXECUTION_ID, ITEM_ID, _spans("b1"), append=True
        )
        await storage.set_value(
            EXECUTION_ID, SPAN_PARTS_NAMESPACE, f"{ITEM_ID}:0", None
        )

        # Other tests may stop the uipath logger propagating to caplog's root handler.
        spans_logger = logging.getLogger("uipath.eval.runtime._spans")
        spans_logger.addHandler(caplog.handler)
        try:
            with caplog.at_level(logging.WARNING, logger=spans_logger.name):
                loaded = await load_execution_spans(storage, EXECUTION_ID, ITEM_ID)
        finally:
            spans_logger.removeHandler(caplog.handler)

        assert _names(loaded) == ["b1"]
        assert "part 1 of 2 is missing" in caplog.text

    async def test_nothing_stored_loads_nothing(self) -> None:
        assert await load_execution_spans(JsonStorage(), EXECUTION_ID, ITEM_ID) == []


class MockRuntimeSchema(UiPathRuntimeSchema):
    def __init__(self) -> None:
        super().__init__(
            filePath="test.py",
            uniqueId="test",
            type="agent",
            input={"type": "object", "properties": {}},
            output={"type": "object", "properties": {}},
        )


class SpanRuntime:
    """Emits one span per name, then ends with the given status."""

    def __init__(self, names: list[str], status: UiPathRuntimeStatus) -> None:
        self.names = names
        self.status = status

    async def execute(
        self,
        input: dict[str, Any] | None = None,
        options: UiPathExecuteOptions | None = None,
    ) -> UiPathRuntimeResult:
        tracer = trace.get_tracer(__name__)
        for name in self.names:
            with tracer.start_as_current_span(name):
                pass
        return UiPathRuntimeResult(output={}, status=self.status)

    async def stream(
        self,
        input: dict[str, Any] | None = None,
        options: UiPathStreamOptions | None = None,
    ) -> AsyncGenerator[UiPathRuntimeEvent, None]:
        yield await self.execute(input, options)

    async def get_schema(self) -> UiPathRuntimeSchema:
        return MockRuntimeSchema()

    async def dispose(self) -> None:
        pass


class SpanFactory:
    def __init__(self, runtime: SpanRuntime, storage: JsonStorage) -> None:
        self.runtime = runtime
        self.storage = storage

    def discover_entrypoints(self) -> list[str]:
        return ["main"]

    async def get_settings(self) -> UiPathRuntimeFactorySettings | None:
        return None

    async def get_storage(self) -> JsonStorage:
        return self.storage

    async def new_runtime(
        self, entrypoint: str, runtime_id: str, **kwargs: Any
    ) -> SpanRuntime:
        return self.runtime

    async def dispose(self) -> None:
        pass


async def _context(resume: bool) -> UiPathEvalContext:
    evaluation_set, _ = EvalHelpers.load_eval_set(str(EVAL_SET))
    context = UiPathEvalContext()
    context.execution_id = EXECUTION_ID
    context.evaluation_set = evaluation_set
    context.runtime_schema = MockRuntimeSchema()
    context.evaluators = []
    context.resume = resume
    return context


async def _run(
    storage: JsonStorage,
    names: list[str],
    status: UiPathRuntimeStatus,
    *,
    resume: bool,
) -> list[str]:
    context = await _context(resume)
    eval_item = context.evaluation_set.evaluations[0]
    async with UiPathEvalRuntime(
        context,
        SpanFactory(SpanRuntime(names, status), storage),
        UiPathTraceManager(),
        EventBus(),
    ) as eval_runtime:
        output = await eval_runtime.execute_runtime(eval_item, str(uuid.uuid4()))
    assert output.result.status == status
    return [s.name for s in output.spans if s.name.startswith("step-")]


async def test_only_the_finishing_run_loads_the_spans_of_earlier_runs() -> None:
    storage = JsonStorage()
    suspended = UiPathRuntimeStatus.SUSPENDED

    first = await _run(storage, ["step-1a", "step-1b"], suspended, resume=False)
    storage.reads.clear()
    second = await _run(storage, ["step-2a"], suspended, resume=True)
    second_reads = list(storage.reads)
    final = await _run(
        storage, ["step-3a"], UiPathRuntimeStatus.SUCCESSFUL, resume=True
    )

    assert first == ["step-1a", "step-1b"]
    # A run that suspends again carries and stores only its own spans.
    assert second == ["step-2a"]
    assert not any(ns == SPAN_PARTS_NAMESPACE for ns, _ in second_reads)
    # The run that finishes sees the whole trajectory, in order.
    assert final == ["step-1a", "step-1b", "step-2a", "step-3a"]
