"""One failure in an evaluation set stays with the row, or the evaluator, it belongs to."""

import uuid
from typing import Any, AsyncGenerator

import pytest

from uipath.core.events import EventBus
from uipath.core.tracing import UiPathTraceManager
from uipath.eval.evaluators.binary_classification_evaluator import (
    BinaryClassificationEvaluator,
)
from uipath.eval.evaluators.contains_evaluator import ContainsEvaluator
from uipath.eval.evaluators.exact_match_evaluator import ExactMatchEvaluator
from uipath.eval.evaluators.multiclass_classification_evaluator import (
    MulticlassClassificationEvaluator,
)
from uipath.eval.models.evaluation_set import EvaluationSet
from uipath.eval.runtime import UiPathEvalContext, evaluate
from uipath.eval.runtime._types import UiPathEvalOutput
from uipath.eval.runtime.events import (
    EvalRunCreatedEvent,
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
from uipath.runtime.errors import UiPathErrorContract
from uipath.runtime.schema import UiPathRuntimeSchema

_agent_inputs: list[dict[str, Any] | None] = []


class _EchoRuntime:
    """Returns its input, or raises when the input asks for it."""

    async def execute(
        self,
        input: dict[str, Any] | None = None,
        options: UiPathExecuteOptions | None = None,
    ) -> UiPathRuntimeResult:
        _agent_inputs.append(input)
        if (input or {}).get("crash"):
            raise RuntimeError("the agent crashed")
        if (input or {}).get("fault"):
            return UiPathRuntimeResult(
                status=UiPathRuntimeStatus.FAULTED,
                error=UiPathErrorContract(code="X", title="Failed", detail="no"),
            )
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
    verbose: bool = False,
    evaluators: list[Any] | None = None,
) -> tuple[UiPathEvalOutput, list[EvalRunUpdatedEvent], dict[str, float]]:
    context = UiPathEvalContext()
    context.verbose = verbose
    context.execution_id = str(uuid.uuid4())
    context.evaluation_set = EvaluationSet.model_validate(
        {
            "id": "set",
            "name": "set",
            "version": "1.0",
            "evaluatorRefs": ["exact", "contains"],
            "evaluations": [
                {"id": f"row-{i}", "name": "same name", **evaluation}
                for i, evaluation in enumerate(evaluations)
            ],
        }
    )
    context.runtime_schema = await _EchoRuntime().get_schema()
    context.evaluators = evaluators or [
        _evaluator(ExactMatchEvaluator, "exact"),
        _evaluator(ContainsEvaluator, "contains"),
    ]
    _agent_inputs.clear()
    runs: list[EvalRunUpdatedEvent] = []
    averages: dict[str, float] = {}

    created: list[str] = []

    async def on_created(event: EvalRunCreatedEvent) -> None:
        created.append(event.execution_id)

    async def on_run(event: EvalRunUpdatedEvent) -> None:
        assert event.execution_id in created
        runs.append(event)

    async def on_set(event: EvalSetRunUpdatedEvent) -> None:
        averages.update(event.evaluator_scores)
        assert event.success

    event_bus = EventBus()
    event_bus.subscribe(EvaluationEvents.CREATE_EVAL_RUN, on_created)
    event_bus.subscribe(EvaluationEvents.UPDATE_EVAL_RUN, on_run)
    event_bus.subscribe(EvaluationEvents.UPDATE_EVAL_SET_RUN, on_set)
    result = await evaluate(_EchoFactory(), UiPathTraceManager(), context, event_bus)
    await event_bus.wait_for_all()
    assert result.status == UiPathRuntimeStatus.SUCCESSFUL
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


@pytest.mark.parametrize("verbose", [False, True])
async def test_a_crashed_agent_fails_only_its_row(verbose: bool) -> None:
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
        verbose=verbose,
    )

    crashed = output.evaluation_set_results[0].evaluation_run_results
    assert [r.evaluator_id for r in crashed] == ["exact"]
    assert averages == {"exact": 0.5, "contains": 1.0}
    assert [run.success for run in runs] == [False, True]


@pytest.mark.parametrize("failure", ["crash", "fault"])
async def test_a_negated_evaluator_does_not_pass_a_failed_agent(failure: str) -> None:
    negated = ContainsEvaluator.model_validate(
        {"id": "contains", "evaluatorConfig": {"name": "contains", "negated": True}}
    )

    _, runs, averages = await _run(
        {
            "inputs": {failure: True},
            "evaluationCriterias": {"contains": {"searchText": "secret"}},
        },
        evaluators=[negated],
    )

    assert averages == {"contains": 0.0}
    assert not runs[0].success


async def test_rows_that_share_an_id_count_one_by_one() -> None:
    _, _, averages = await _run(
        *(
            {
                "id": row_id,
                "name": name,
                "inputs": {"a": value},
                "evaluationCriterias": {"exact": {"expectedOutput": {"a": 1}}},
            }
            for row_id, name, value in (("x", "a", 1), ("x", "b", 0), ("y", "c", 0))
        )
    )

    assert averages == {"exact": pytest.approx(1 / 3)}


async def test_rows_that_share_a_name_count_one_by_one() -> None:
    _, _, averages = await _run(
        *(
            {
                "inputs": {"a": value},
                "evaluationCriterias": {"exact": {"expectedOutput": {"a": 1}}},
            }
            for value in (1, 0, 0, 1)
        ),
        {
            "name": "other name",
            "inputs": {"a": 0},
            "evaluationCriterias": {"exact": {"expectedOutput": {"a": 1}}},
        },
    )

    assert averages == {"exact": 0.4}


async def test_a_mock_that_cannot_be_built_does_not_run_the_agent() -> None:
    _, runs, averages = await _run(
        {
            "inputs": {"a": 1},
            "evaluationCriterias": {"exact": {"expectedOutput": {"a": 1}}},
            "mockingStrategy": {
                "type": "mockito",
                "behaviors": [
                    {
                        "function": "charge_card",
                        "arguments": None,
                        "then": [
                            {
                                "type": "raise",
                                "value": {"_target_": "builtins.NoSuchError"},
                            }
                        ],
                    }
                ],
            },
        }
    )

    assert _agent_inputs == []
    assert averages == {"exact": 0.0}
    assert runs[0].exception_details is not None
    assert "NoSuchError" in str(runs[0].exception_details.exception)


async def test_a_row_whose_input_cannot_be_generated_is_still_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*args: Any, **kwargs: Any) -> None:
        raise ValueError("no input")

    monkeypatch.setattr("uipath.eval.runtime.runtime.generate_llm_input", fail)

    # _run checks that each updated row was created first.
    _, runs, _ = await _run(
        {
            "inputs": {},
            "evaluationCriterias": {"exact": {"expectedOutput": {"a": 1}}},
            "inputMockingStrategy": {"prompt": "a", "model": {"model": "m"}},
        }
    )

    assert [run.success for run in runs] == [False]
    assert _agent_inputs == []


@pytest.mark.parametrize(
    "evaluator_type, config, recall",
    [
        (BinaryClassificationEvaluator, {"positiveClass": "cat"}, 1 / 2),
        (MulticlassClassificationEvaluator, {"classes": ["cat", "dog"]}, 1 / 3),
    ],
)
async def test_failed_rows_lower_the_recall(
    evaluator_type: Any, config: dict[str, Any], recall: float
) -> None:
    evaluator = evaluator_type.model_validate(
        {
            "id": "classes",
            "evaluatorConfig": {
                "name": "classes",
                "targetOutputKey": "label",
                "metricType": "recall",
                "averaging": "micro",
                **config,
            },
        }
    )
    output, _, averages = await _run(
        *(
            {"inputs": inputs, "evaluationCriterias": {"classes": {"expectedClass": c}}}
            for inputs, c in (
                ({"label": "cat"}, "cat"),
                ({"crash": True}, "Cat"),
                ({"crash": True}, "dog"),
            )
        ),
        evaluators=[evaluator],
    )

    assert averages["classes"] == pytest.approx(recall)
    assert "missedClass" not in output.model_dump_json(by_alias=True)


class _RaisingExactMatchEvaluator(ExactMatchEvaluator):
    async def evaluate(self, *args: Any, **kwargs: Any) -> Any:
        raise ValueError("cannot score")


async def test_only_an_evaluator_that_raises_counts_as_an_evaluator_error() -> None:
    lines = _RaisingExactMatchEvaluator.model_validate(
        {
            "id": "lines",
            "evaluatorConfig": {
                "name": "lines",
                "targetOutputKey": "a.b",
                "lineByLineEvaluator": True,
            },
        }
    )
    criteria = {"exact": {"expectedOutput": {"a": 1}}}
    output, _, _ = await _run(
        {"inputs": {"a": 2}, "evaluationCriterias": criteria},
        {"inputs": {"crash": True}, "evaluationCriterias": criteria},
        {"inputs": {"fault": True}, "evaluationCriterias": criteria},
    )
    assert output.evaluator_error_count == 0

    output, _, _ = await _run(
        {
            "inputs": {"a": {"b": "x\ny"}},
            "evaluationCriterias": {
                "exact": {"expectedOutput": "not an object"},
                # Each of its two lines raises.
                "lines": {"expectedOutput": {"a": {"b": "x\ny"}}},
            },
        },
        evaluators=[
            ExactMatchEvaluator.model_validate(
                {
                    "id": "exact",
                    "evaluatorConfig": {"name": "exact", "targetOutputKey": "c"},
                }
            ),
            lines,
        ],
    )
    assert output.evaluator_error_count == 2
