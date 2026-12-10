"""Tests for structured evaluator errors and JSON-valued justifications."""

import json
import sys
import uuid
from datetime import date
from typing import Any

import pytest
from pydantic import BaseModel
from pytest_mock.plugin import MockerFixture

from uipath.eval._helpers.helpers import to_json_value, track_evaluation_metrics
from uipath.eval.evaluators.base_legacy_evaluator import (
    track_evaluation_metrics as legacy_track_evaluation_metrics,
)
from uipath.eval.evaluators.contains_evaluator import (
    ContainsEvaluationCriteria,
    ContainsEvaluator,
)
from uipath.eval.evaluators.exact_match_evaluator import ExactMatchEvaluator
from uipath.eval.evaluators.json_similarity_evaluator import JsonSimilarityEvaluator
from uipath.eval.evaluators.llm_judge_output_evaluator import LLMJudgeOutputEvaluator
from uipath.eval.evaluators.output_evaluator import OutputEvaluationCriteria
from uipath.eval.models import ErrorEvaluationResult, NumericEvaluationResult
from uipath.eval.models.models import (
    EVALUATOR_FAILED_CODE,
    UiPathEvaluationError,
    UiPathEvaluationErrorCategory,
    WorkloadExecution,
)

NESTED_OUTPUT = {"S1": {"I1": True, "I2": None, "I3": [1, "a"]}}


def _execution(output: dict[str, Any]) -> WorkloadExecution:
    return WorkloadExecution(agent_input={}, workload_output=output, workload_trace=[])


def _evaluator(cls: Any, config: dict[str, Any], **extra: Any) -> Any:
    return cls.model_validate(
        {"evaluatorConfig": config, "id": str(uuid.uuid4()), **extra}
    )


def _missing_key_error() -> UiPathEvaluationError:
    output: dict[str, Any] = {}
    try:
        output["result"]
    except KeyError as e:
        return UiPathEvaluationError(
            code="TARGET_OUTPUT_KEY_NOT_FOUND",
            title="Target output key not found in actual output",
            detail=f"Error: {e}",
            category=UiPathEvaluationErrorCategory.USER,
        )
    raise AssertionError("unreachable")


class TestUiPathEvaluationErrorDetail:
    def test_detail_has_no_traceback_when_raised_in_except_block(self) -> None:
        error = _missing_key_error()

        assert error.error_info.detail == "Error: 'result'"
        assert str(error) == "Error: 'result'"
        assert "Traceback" not in error.error_info.detail

    def test_include_traceback_is_still_accepted(self) -> None:
        error = UiPathEvaluationError(
            code="X", title="t", detail="d", include_traceback=True
        )

        assert error.error_info.detail == "d"
        assert error.error_info.code == "Python.X"


@pytest.mark.parametrize(
    "decorator", [track_evaluation_metrics, legacy_track_evaluation_metrics]
)
class TestTrackEvaluationMetricsErrors:
    async def test_keeps_uipath_error_code_title_and_detail(
        self, decorator: Any
    ) -> None:
        @decorator
        async def evaluate() -> NumericEvaluationResult:
            raise _missing_key_error()

        result = await evaluate()

        assert isinstance(result, ErrorEvaluationResult)
        assert result.error_info is not None
        assert result.error_info.code == "Python.TARGET_OUTPUT_KEY_NOT_FOUND"
        assert result.error_info.title == "Target output key not found in actual output"
        assert result.error_info.detail == "Error: 'result'"
        assert result.error_info.category == UiPathEvaluationErrorCategory.USER
        assert result.score == 0.0
        assert result.evaluation_time is not None

    async def test_details_text_is_backward_compatible(self, decorator: Any) -> None:
        @decorator
        async def evaluate() -> NumericEvaluationResult:
            raise _missing_key_error()

        result = await evaluate()

        assert result.details == "Exception thrown by evaluator: Error: 'result'"

    async def test_unexpected_exception_gets_a_generic_code(
        self, decorator: Any
    ) -> None:
        @decorator
        async def evaluate() -> NumericEvaluationResult:
            raise ValueError("boom")

        result = await evaluate()

        assert isinstance(result, ErrorEvaluationResult)
        assert result.details == "Exception thrown by evaluator: boom"
        assert result.error_info is not None
        assert result.error_info.code == EVALUATOR_FAILED_CODE
        assert result.error_info.detail == "ValueError: boom"
        assert result.error_info.category == UiPathEvaluationErrorCategory.UNKNOWN

    async def test_traceback_goes_to_the_log(
        self, decorator: Any, mocker: MockerFixture
    ) -> None:
        # Patch the module logger: CLI tests leave the uipath logger with
        # propagate = False, so caplog cannot be relied on here.
        module = sys.modules[decorator.__module__]
        warning = mocker.patch.object(module.logger, "warning")

        @decorator
        async def evaluate() -> NumericEvaluationResult:
            raise ValueError("boom")

        result = await evaluate()

        assert "Traceback" not in str(result.details)
        warning.assert_called_once()
        assert warning.call_args.kwargs["exc_info"] is True


class TestErrorEvaluationResultCompatibility:
    def test_error_info_defaults_to_none(self) -> None:
        result = ErrorEvaluationResult(details="something failed")

        assert result.error_info is None

    def test_unknown_error_keyword_is_still_ignored(self) -> None:
        # Older docs showed ErrorEvaluationResult(error="..."); keep it working.
        result = ErrorEvaluationResult(error="Evaluation failed")  # type: ignore[call-arg]

        assert result.error_info is None

    def test_error_info_serializes_as_json(self) -> None:
        result = ErrorEvaluationResult.from_exception(_missing_key_error())

        dumped = json.loads(result.model_dump_json())

        assert dumped["error_info"]["code"] == "Python.TARGET_OUTPUT_KEY_NOT_FOUND"
        assert dumped["error_info"]["category"] == "User"


class _Point(BaseModel):
    x: int


class TestToJsonValue:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("text", "text"),
            (1.5, 1.5),
            (True, True),
            (None, None),
            (NESTED_OUTPUT, NESTED_OUTPUT),
            ((1, 2), [1, 2]),
            (_Point(x=1), {"x": 1}),
            (date(2026, 1, 2), "2026-01-02"),
        ],
    )
    def test_converts_to_json_compatible_values(
        self, value: Any, expected: Any
    ) -> None:
        assert to_json_value(value) == expected

    def test_non_finite_numbers_become_null(self) -> None:
        value = {"nan": float("nan"), "inf": float("inf"), "ninf": [float("-inf")]}

        result = to_json_value(value)

        assert result == {"nan": None, "inf": None, "ninf": [None]}
        json.dumps(result, allow_nan=False)

    def test_unknown_objects_fall_back_to_str(self) -> None:
        class Opaque:
            def __str__(self) -> str:
                return "opaque"

        assert to_json_value(Opaque()) == "opaque"


class TestJsonJustifications:
    async def test_json_similarity_keeps_expected_and_actual_as_json(self) -> None:
        evaluator = _evaluator(JsonSimilarityEvaluator, {"name": "JsonSim"})
        criteria = OutputEvaluationCriteria(expected_output=NESTED_OUTPUT)  # pyright: ignore[reportCallIssue]

        result = await evaluator.evaluate(_execution(NESTED_OUTPUT), criteria)

        assert result.details.expected == {
            "S1": {"I1": True, "I2": None, "I3": [1.0, "a"]}
        }
        assert result.details.actual == result.details.expected
        json.dumps(result.details.model_dump(), allow_nan=False)

    async def test_json_similarity_with_target_output_key(self) -> None:
        evaluator = _evaluator(
            JsonSimilarityEvaluator, {"name": "JsonSim", "target_output_key": "S1"}
        )
        criteria = OutputEvaluationCriteria(expected_output=NESTED_OUTPUT)  # pyright: ignore[reportCallIssue]

        result = await evaluator.evaluate(_execution(NESTED_OUTPUT), criteria)

        assert result.details.expected == {"I1": True, "I2": None, "I3": [1.0, "a"]}

    async def test_exact_match_keeps_expected_and_actual_as_json(self) -> None:
        evaluator = _evaluator(ExactMatchEvaluator, {"name": "ExactMatch"})
        criteria = OutputEvaluationCriteria(expected_output={"S1": {"I1": False}})  # pyright: ignore[reportCallIssue]

        result = await evaluator.evaluate(_execution(NESTED_OUTPUT), criteria)

        assert result.score == 0.0
        assert result.details.expected == {"S1": {"I1": False}}
        assert result.details.actual["S1"]["I1"] is True

    async def test_exact_match_string_values_stay_strings(self) -> None:
        evaluator = _evaluator(
            ExactMatchEvaluator, {"name": "ExactMatch", "target_output_key": "out"}
        )
        criteria = OutputEvaluationCriteria(expected_output={"out": "Hello"})  # pyright: ignore[reportCallIssue]

        result = await evaluator.evaluate(_execution({"out": "Hello"}), criteria)

        assert result.score == 1.0
        assert result.details.expected == "Hello"
        assert result.details.actual == "Hello"

    async def test_contains_keeps_actual_as_json(self) -> None:
        evaluator = _evaluator(
            ContainsEvaluator, {"name": "Contains", "case_sensitive": False}
        )
        criteria = ContainsEvaluationCriteria(search_text="TRUE")  # pyright: ignore[reportCallIssue]

        result = await evaluator.evaluate(_execution(NESTED_OUTPUT), criteria)

        assert result.score == 1.0
        assert result.details.expected == "TRUE"
        assert result.details.actual == {
            "S1": {"I1": True, "I2": None, "I3": [1.0, "a"]}
        }

    async def test_llm_judge_output_keeps_expected_and_actual_as_json(
        self, mocker: MockerFixture
    ) -> None:
        tool_call = mocker.MagicMock()
        tool_call.id = "call_1"
        tool_call.name = "submit_evaluation"
        tool_call.arguments = {"score": 80, "justification": "close"}
        response = mocker.MagicMock()
        response.choices = [
            mocker.MagicMock(
                message=mocker.MagicMock(content=None, tool_calls=[tool_call])
            )
        ]

        async def chat_completions(*args: Any, **kwargs: Any) -> Any:
            return response

        evaluator = _evaluator(
            LLMJudgeOutputEvaluator,
            {
                "name": "LlmJudge",
                "prompt": "Rate {{ActualOutput}} vs {{ExpectedOutput}}",
                "model": "gpt-4o-2024-08-06",
            },
            llm_service=chat_completions,
        )
        criteria = OutputEvaluationCriteria(expected_output=NESTED_OUTPUT)  # pyright: ignore[reportCallIssue]

        result = await evaluator.evaluate(_execution(NESTED_OUTPUT), criteria)

        assert result.details.justification == "close"
        assert isinstance(result.details.expected, dict)
        assert result.details.actual["S1"]["I2"] is None
