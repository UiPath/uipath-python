"""No eval telemetry event may hold text that a user typed."""

from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest

from uipath._cli._evals._telemetry import (
    EVAL_RUN_COMPLETED,
    EVAL_RUN_FAILED,
    EVAL_RUN_STARTED,
    EVAL_SET_RUN_COMPLETED,
    EVAL_SET_RUN_FAILED,
    EVAL_SET_RUN_STARTED,
    EvalTelemetrySubscriber,
)
from uipath.eval.models import EvalItemResult, NumericEvaluationResult
from uipath.eval.models.evaluation_set import EvaluationItem
from uipath.eval.runtime.events import (
    EvalItemExceptionDetails,
    EvalRunCreatedEvent,
    EvalRunUpdatedEvent,
    EvalSetRunCreatedEvent,
    EvalSetRunUpdatedEvent,
)
from uipath.runtime.errors import (
    UiPathErrorCategory,
    UiPathErrorCode,
    UiPathRuntimeError,
)

USER_TEXT = "typed_by_the_user"

FAILURES = [
    ValueError(USER_TEXT),
    UiPathRuntimeError(
        UiPathErrorCode.EXECUTION_ERROR,
        USER_TEXT,
        USER_TEXT,
        UiPathErrorCategory.USER,
        include_traceback=False,
    ),
]


async def _run(
    failure: Exception | None,
    eval_set_id: str = USER_TEXT,
    item_id: str = USER_TEXT,
) -> list[tuple[str, dict[str, Any]]]:
    success = failure is None
    item = EvaluationItem(
        id=item_id,
        name=USER_TEXT,
        inputs={USER_TEXT: USER_TEXT},
        expected_agent_behavior=USER_TEXT,
        evaluation_criterias={USER_TEXT: {USER_TEXT: USER_TEXT}},
    )
    subscriber = EvalTelemetrySubscriber()
    with patch("uipath._cli._evals._telemetry.track_event") as track_event:
        await subscriber._on_eval_set_run_created(
            EvalSetRunCreatedEvent(
                execution_id="exec-1",
                entrypoint="agent.json",
                eval_set_id=eval_set_id,
                eval_set_run_id="run-1",
                no_of_evals=1,
                evaluators=[],
            )
        )
        await subscriber._on_eval_run_created(
            EvalRunCreatedEvent(execution_id="exec-2", eval_item=item)
        )
        await subscriber._on_eval_run_updated(
            EvalRunUpdatedEvent(
                execution_id="exec-2",
                eval_item=item,
                eval_results=[
                    EvalItemResult(
                        evaluator_id=USER_TEXT,
                        result=NumericEvaluationResult(score=0.5, details=USER_TEXT),
                    )
                ],
                success=success,
                agent_output={USER_TEXT: USER_TEXT},
                agent_execution_time=1.0,
                spans=[],
                logs=[],
                exception_details=EvalItemExceptionDetails(
                    exception=failure, runtime_exception=True
                )
                if failure
                else None,
            )
        )
        await subscriber._on_eval_set_run_updated(
            EvalSetRunUpdatedEvent(
                execution_id="exec-1",
                evaluator_scores={USER_TEXT: 0.5},
                success=success,
            )
        )
    return [call.args for call in track_event.call_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, *FAILURES])
async def test_no_event_has_user_text(failure: Exception | None) -> None:
    events = await _run(failure)

    assert [name for name, _ in events] == [
        EVAL_SET_RUN_STARTED,
        EVAL_RUN_STARTED,
        EVAL_RUN_FAILED if failure else EVAL_RUN_COMPLETED,
        EVAL_SET_RUN_FAILED if failure else EVAL_SET_RUN_COMPLETED,
    ]
    for name, properties in events:
        assert USER_TEXT not in repr(properties), name


@pytest.mark.asyncio
async def test_generated_ids_are_sent() -> None:
    eval_set_id, item_id = str(uuid4()), str(uuid4())

    events = await _run(None, eval_set_id, item_id)

    assert [p.get("EvalSetId", p.get("EvalId")) for _, p in events] == [
        eval_set_id,
        item_id,
        item_id,
        eval_set_id,
    ]


@pytest.mark.asyncio
async def test_failed_run_keeps_class_code_and_category() -> None:
    properties = (await _run(FAILURES[1]))[2][1]

    assert properties["ErrorType"] == "UiPathRuntimeError"
    assert properties["ErrorCode"] == "Python.EXECUTION_ERROR"
    assert properties["ErrorCategory"] == "User"
