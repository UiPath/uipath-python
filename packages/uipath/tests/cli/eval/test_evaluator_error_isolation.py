"""An evaluator that fails on a row leaves the row's other scores alone."""

import uuid
from typing import Any, AsyncGenerator

import pytest

from uipath.core.events import EventBus
from uipath.core.tracing import UiPathTraceManager
from uipath.eval.evaluators.contains_evaluator import ContainsEvaluator
from uipath.eval.evaluators.exact_match_evaluator import ExactMatchEvaluator
from uipath.eval.models.evaluation_set import EvaluationSet
from uipath.eval.runtime import UiPathEvalContext, evaluate
from uipath.eval.runtime._types import UiPathEvalOutput
from uipath.eval.runtime.events import (
    EvalRunUpdatedEvent,
    EvalSetRunUpdatedEvent,
    EvaluationEvents,
)
from uipath.runtime import (
    UiPathExecuteOptions,
    UiPathRuntimeEvent,
    UiPathRuntimeFactorySettings,
    UiPathRuntimeProtocol,
    UiPathRuntimeResult,
    UiPathRuntimeStatus,
    UiPathRuntimeStorageProtocol,
    UiPathStreamOptions,
)
from uipath.runtime.schema import UiPathRuntimeSchema


class _EchoRuntime:
    """Returns its input, or raises when the input asks for it."""

    async def execute(
        self,
        input: dict[str, Any] | None = None,
        options: UiPathExecuteOptions | None = None,
    ) -> UiPathRuntimeResult:
        if (input or {}).get("crash"):
            raise RuntimeError("the agent crashed")
        return UiPathRuntimeResult(output=input, status=UiPathRuntimeStatus.SUCCESSFUL)

    async def stream(
        self,
        input: dict[str, Any] | None = None,
        options: UiPathStreamOptions | None = None,
    ) -> AsyncGenerator[UiPathRuntimeEvent, None]:
        yield await self.execute(input)

    async def get_schema(self) -> UiPathRuntimeSchema:
        return UiPathRuntimeSchema(
            filePath="test.py", uniqueId="test", type="workflow", input={}, output={}
        )

    async def dispose(self) -> None:
        pass


class _EchoFactory:
    def discover_entrypoints(self) -> list[str]:
        return ["test"]

    async def get_storage(self) -> UiPathRuntimeStorageProtocol | None:
        return None

    async def get_settings(self) -> UiPathRuntimeFactorySettings | None:
        return None

    async def new_runtime(
        self, entrypoint: str, runtime_id: str, **kwargs: Any
    ) -> UiPathRuntimeProtocol:
        return _EchoRuntime()

    async def dispose(self) -> None:
        pass


def _evaluator(evaluator_type: Any, name: str) -> Any:
    return evaluator_type.model_validate(
        {"id": name, "evaluatorConfig": {"name": name}}
    )


async def _run(
    *evaluations: dict[str, Any],
) -> tuple[UiPathEvalOutput, list[EvalRunUpdatedEvent], dict[str, float]]:
    context = UiPathEvalContext()
    context.execution_id = str(uuid.uuid4())
    context.evaluation_set = EvaluationSet.model_validate(
        {
            "id": "set",
            "name": "set",
            "version": "1.0",
            "evaluatorRefs": ["exact", "contains"],
            "evaluations": [
                {"id": f"row-{i}", "name": f"row-{i}", **evaluation}
                for i, evaluation in enumerate(evaluations)
            ],
        }
    )
    context.runtime_schema = await _EchoRuntime().get_schema()
    context.evaluators = [
        _evaluator(ExactMatchEvaluator, "exact"),
        _evaluator(ContainsEvaluator, "contains"),
    ]
    runs: list[EvalRunUpdatedEvent] = []
    averages: dict[str, float] = {}

    async def on_run(event: EvalRunUpdatedEvent) -> None:
        runs.append(event)

    async def on_set(event: EvalSetRunUpdatedEvent) -> None:
        averages.update(event.evaluator_scores)

    event_bus = EventBus()
    event_bus.subscribe(EvaluationEvents.UPDATE_EVAL_RUN, on_run)
    event_bus.subscribe(EvaluationEvents.UPDATE_EVAL_SET_RUN, on_set)
    result = await evaluate(_EchoFactory(), UiPathTraceManager(), context, event_bus)
    await event_bus.wait_for_all()
    return UiPathEvalOutput.model_validate(result.output), runs, averages


@pytest.mark.parametrize(
    "broken", [{"searchText": 5}, {"unknown": "field"}, None], ids=str
)
async def test_criteria_an_evaluator_cannot_read_fail_only_that_evaluator(
    broken: dict[str, Any] | None,
) -> None:
    output, runs, averages = await _run(
        {
            "inputs": {"a": 1},
            "evaluationCriterias": {
                "exact": {"expectedOutput": {"a": 1}},
                "contains": broken,
            },
        }
    )

    results = output.evaluation_set_results[0].evaluation_run_results
    assert [(r.evaluator_id, r.result.score) for r in results] == [
        ("exact", 1.0),
        ("contains", 0.0),
    ]
    assert "Exception thrown by evaluator" in str(results[1].result.details)
    assert averages == {"exact": 1.0, "contains": 0.0}
    assert runs[0].success
    assert [r.evaluator_id for r in runs[0].eval_results] == ["exact", "contains"]


async def test_a_crashed_agent_scores_zero_only_for_evaluators_of_the_row() -> None:
    output, runs, averages = await _run(
        {
            "inputs": {"crash": True},
            "evaluationCriterias": {"exact": {"expectedOutput": {"a": 1}}},
        },
        {
            "inputs": {"a": 1},
            "evaluationCriterias": {
                "exact": {"expectedOutput": {"a": 1}},
                "contains": {"searchText": "1"},
            },
        },
    )

    crashed = output.evaluation_set_results[0].evaluation_run_results
    assert [r.evaluator_id for r in crashed] == ["exact"]
    assert averages == {"exact": 0.5, "contains": 1.0}
    assert [run.success for run in runs] == [False, True]
