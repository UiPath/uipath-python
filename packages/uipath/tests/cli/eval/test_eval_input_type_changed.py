"""An evaluation saved before an agent's input changed to or from a file."""

import uuid
from typing import Any

import pytest

from uipath.core.events import EventBus
from uipath.core.tracing import UiPathTraceManager
from uipath.eval.models.evaluation_set import EvaluationSet
from uipath.eval.runtime import UiPathEvalContext, evaluate
from uipath.eval.runtime._input_files import check_file_inputs
from uipath.eval.runtime.events import EvalRunUpdatedEvent, EvaluationEvents
from uipath.runtime import UiPathRuntimeResult, UiPathRuntimeStatus
from uipath.runtime.errors import UiPathRuntimeError
from uipath.runtime.schema import UiPathRuntimeSchema

FILE = {
    "ID": "c9b728a8-0aea-4f6a-529b-08df03736133",
    "FullName": "order.pdf",
    "MimeType": "application/pdf",
}
FILE_FIELD = {"$ref": "#/definitions/job-attachment"}
DEFINITIONS = {
    "job-attachment": {
        "type": "object",
        "required": ["ID"],
        "x-uipath-resource-kind": "JobAttachment",
        "properties": {"ID": {"type": "string"}},
    },
    "Order": {"type": "object", "properties": {"item": {"type": "string"}}},
}


def _schema(field: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"order": field},
        "definitions": DEFINITIONS,
    }


def _check(value: Any, field: Any, low_code: bool = True) -> None:
    check_file_inputs({"order": value}, _schema(field), low_code=low_code)


@pytest.mark.parametrize(
    ("value", "field", "expected"),
    [
        (FILE, {"type": "object"}, "the agent now expects type object"),
        (FILE, {"$ref": "#/definitions/Order"}, "the agent now expects type object"),
        (FILE, {"type": "string"}, "the agent now expects type string"),
        (
            FILE,
            {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "the agent now expects type string",
        ),
        (FILE, {"type": ["number", "null"]}, "the agent now expects type number"),
        ({"item": "chair"}, FILE_FIELD, "a value of type object"),
        ("order.pdf", FILE_FIELD, "a value of type string"),
        (True, {"anyOf": [FILE_FIELD, {"type": "null"}]}, "a value of type boolean"),
        ("order.pdf", {"allOf": [FILE_FIELD]}, "a value of type string"),
        (
            {"item": "chair"},
            {"allOf": [FILE_FIELD, {"type": "object"}]},
            "a value of type object",
        ),
        (
            FILE,
            {"allOf": [{"$ref": "#/definitions/Order"}], "description": "The order"},
            "the agent now expects type object",
        ),
    ],
)
def test_refuses_an_input_saved_for_the_other_type(value, field, expected):
    with pytest.raises(UiPathRuntimeError) as error:
        _check(value, field)

    text = str(error.value)
    assert "The input type changed" in text
    assert "'order'" in text
    assert expected in text


@pytest.mark.parametrize(
    ("value", "field"),
    [
        pytest.param(FILE, FILE_FIELD, id="file"),
        pytest.param(FILE, {"anyOf": [FILE_FIELD, {"type": "null"}]}, id="optional"),
        pytest.param(FILE, {"anyOf": [{"type": "string"}, FILE_FIELD]}, id="either"),
        pytest.param({"ID": "1"}, FILE_FIELD, id="file-with-only-an-id"),
        pytest.param(
            FILE,
            {"type": "object", "properties": {"ID": {"type": "string"}}},
            id="object-that-describes-a-file",
        ),
        pytest.param(None, FILE_FIELD, id="no-file"),
        pytest.param("", FILE_FIELD, id="empty-file-field"),
        pytest.param({}, FILE_FIELD, id="empty-object"),
        pytest.param({"item": "chair"}, {"type": "object"}, id="object"),
        pytest.param(5, {"type": "string"}, id="other-mismatches-are-not-checked"),
        pytest.param(FILE, {}, id="accepts-anything"),
        pytest.param(FILE, {"$ref": "#/definitions/Missing"}, id="unknown-reference"),
        pytest.param(FILE, {"allOf": [FILE_FIELD], "title": "Order"}, id="all-of-file"),
        pytest.param(
            FILE,
            {
                "type": "object",
                "properties": {"ID": {"type": "string"}},
                "allOf": [{"$ref": "#/definitions/Order"}],
            },
            id="all-of-with-an-id-in-one-branch",
        ),
        pytest.param(
            FILE,
            {"allOf": [{"type": "object"}, {"minProperties": 1}]},
            id="all-of-that-can-not-be-read",
        ),
        pytest.param([FILE], {"type": "array", "items": FILE_FIELD}, id="file-list"),
    ],
)
def test_leaves_other_inputs_alone(value, field):
    _check(value, field)


def test_a_coded_agent_can_read_a_file_from_an_open_object():
    _check(FILE, {"type": "object"}, low_code=False)
    with pytest.raises(UiPathRuntimeError):
        _check(FILE, {"$ref": "#/definitions/Order"}, low_code=False)


@pytest.mark.parametrize("schema", [None, {}, {"type": "object"}])
def test_a_schema_without_fields_refuses_nothing(schema):
    check_file_inputs({"order": FILE}, schema, low_code=True)


class _Agent:
    def __init__(self, calls: list[Any]) -> None:
        self._calls = calls

    async def execute(self, input: Any = None, options: Any = None) -> Any:
        self._calls.append(input)
        return UiPathRuntimeResult(output={}, status=UiPathRuntimeStatus.SUCCESSFUL)

    async def dispose(self) -> None:
        pass


class _Factory:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def get_storage(self) -> None:
        return None

    async def get_settings(self) -> None:
        return None

    async def new_runtime(self, *args: Any, **kwargs: Any) -> _Agent:
        return _Agent(self.calls)

    async def dispose(self) -> None:
        pass


async def _run(
    order: Any, input_overrides: dict[str, Any] | None = None
) -> tuple[list[Any], EvalRunUpdatedEvent]:
    events: list[EvalRunUpdatedEvent] = []

    async def capture(event: EvalRunUpdatedEvent) -> None:
        events.append(event)

    bus = EventBus()
    bus.subscribe(EvaluationEvents.UPDATE_EVAL_RUN, capture)
    context = UiPathEvalContext()
    context.execution_id = str(uuid.uuid4())
    context.entrypoint = "agent.json"
    context.input_overrides = input_overrides
    context.evaluators = []
    context.evaluation_set = EvaluationSet.model_validate(
        {
            "id": "set",
            "name": "Set",
            "version": "1.0",
            "evaluatorRefs": [],
            "evaluations": [
                {
                    "id": "row",
                    "name": "Row",
                    "inputs": {"order": order},
                    "evaluationCriterias": {},
                }
            ],
        }
    )
    context.runtime_schema = UiPathRuntimeSchema(
        filePath="agent.json",
        uniqueId="agent",
        type="agent",
        input=_schema({"type": "object"}),
        output={"type": "object", "properties": {}},
    )
    factory = _Factory()
    await evaluate(factory, UiPathTraceManager(), context, bus)  # type: ignore[arg-type]
    await bus.wait_for_all()
    return factory.calls, events[-1]


async def test_the_row_says_why_and_the_agent_does_not_start():
    calls, event = await _run(FILE)

    assert calls == []
    assert event.success is False
    assert event.exception_details is not None
    assert "'order' is a file in this evaluation" in str(
        event.exception_details.exception
    )
    # The user can fix it, so it isn't counted as a crash of the runtime.
    assert event.exception_details.runtime_exception is False


async def test_an_input_that_still_fits_runs():
    calls, event = await _run({"item": "chair"})

    assert calls == [{"order": {"item": "chair"}}]
    assert event.success is True


async def test_the_input_with_its_overrides_is_checked():
    calls, event = await _run(
        {"item": "chair"}, input_overrides={"row": {"order": FILE}}
    )

    assert calls == []
    assert event.success is False
