"""How the output evaluators match numbers and repeated tool calls."""

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from uipath.eval._helpers._number_similarity import compare_numbers
from uipath.eval._helpers.evaluators_helpers import (
    tool_calls_args_score,
    tool_calls_output_score,
)
from uipath.eval.evaluators.binary_classification_evaluator import (
    BinaryClassificationEvaluator,
)
from uipath.eval.evaluators.contains_evaluator import ContainsEvaluator
from uipath.eval.evaluators.exact_match_evaluator import ExactMatchEvaluator
from uipath.eval.evaluators.json_similarity_evaluator import JsonSimilarityEvaluator
from uipath.eval.evaluators.llm_judge_output_evaluator import (
    LLMJudgeOutputEvaluator,
    LLMJudgeStrictJSONSimilarityOutputEvaluator,
)
from uipath.eval.evaluators.multiclass_classification_evaluator import (
    MulticlassClassificationEvaluator,
)
from uipath.eval.models.models import ToolCall, ToolOutput, WorkloadExecution


async def _score(
    evaluator_type: Any, output: Any, criteria: dict[str, Any], **config: Any
) -> float:
    evaluator = evaluator_type.model_validate(
        {
            "evaluatorConfig": {"name": "test", "targetOutputKey": "a", **config},
            "id": str(uuid.uuid4()),
        }
    )
    execution = WorkloadExecution(
        agent_input={}, workload_output={"a": output}, workload_trace=[]
    )
    result = await evaluator.validate_and_evaluate_criteria(execution, criteria)
    return result.score


@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        (10, "10", 1.0),
        ("10", 10, 1.0),
        (10, "10.0", 1.0),
        (10.0, "10", 1.0),
        (10.0, "10.0", 1.0),
        (10.5, "10.5", 1.0),
        (10, 10.0, 1.0),
        ([1, {"b": 2}], [1.0, {"b": 2.0}], 1.0),
        (10, "11", 0.0),
        (10, "1_0", 0.0),
        (10, "ten", 0.0),
        (True, "1", 0.0),
        (9007199254740993, 9007199254740992, 0.0),
        (9007199254740993, "9007199254740993", 1.0),
        ("010", "10", 0.0),
        (10, "010", 0.0),
        (-10, "-10.0", 1.0),
        ({"b": 10}, {"b": "10"}, 0.0),
        (True, 1, 0.0),
        (0, False, 0.0),
        ({"b": [True]}, {"b": [1]}, 0.0),
        ({"b": [True]}, {"b": [True]}, 1.0),
        ({"b": 1}, {"b": 1, "c": 2}, 0.0),
        ([1, 2], [1], 0.0),
        (True, "true", 1.0),
        (None, "None", 0.0),
        (None, None, 1.0),
    ],
)
async def test_exact_match(output: Any, expected: Any, score: float) -> None:
    criteria = {"expectedOutput": {"a": expected}}
    assert await _score(ExactMatchEvaluator, output, criteria) == score


@pytest.mark.parametrize("line_by_line", [False, True])
@pytest.mark.parametrize(
    ("output", "expected", "ignoring_case", "with_case"),
    [
        (True, True, 1.0, 1.0),
        (True, "true", 1.0, 1.0),
        ("true", True, 1.0, 1.0),
        (False, "false", 1.0, 1.0),
        (True, "True", 1.0, 0.0),
        (True, "false", 0.0, 0.0),
        (True, "1", 0.0, 0.0),
    ],
)
async def test_exact_match_reads_a_boolean_as_its_json_text(
    line_by_line: bool,
    output: Any,
    expected: Any,
    ignoring_case: float,
    with_case: float,
) -> None:
    criteria = {"expectedOutput": {"a": expected}}
    config: dict[str, Any] = {"lineByLineEvaluator": line_by_line}
    for case_sensitive, score in ((False, ignoring_case), (True, with_case)):
        config["caseSensitive"] = case_sensitive
        assert await _score(ExactMatchEvaluator, output, criteria, **config) == score


@pytest.mark.parametrize("evaluator", [ExactMatchEvaluator, JsonSimilarityEvaluator])
@pytest.mark.parametrize("key", ["a", "a.b"])
@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        ("", "", 1.0),
        ("\n \n", "", 1.0),
        ("a", "", 0.0),
        ("", "a", 0.0),
        ("a\n\nb", "a\n\nb", 1.0),
    ],
)
async def test_line_by_line_matches_an_empty_output_that_is_expected(
    evaluator: Any, key: str, output: str, expected: str, score: float
) -> None:
    def at_key(text: str) -> Any:
        return text if key == "a" else {"b": text}

    criteria = {"expectedOutput": {"a": at_key(expected)}}
    config = {"targetOutputKey": key, "lineByLineEvaluator": True}
    assert await _score(evaluator, at_key(output), criteria, **config) == score


@pytest.mark.parametrize("evaluator", [ExactMatchEvaluator, JsonSimilarityEvaluator])
@pytest.mark.parametrize("line_by_line", [False, True])
@pytest.mark.parametrize("key", ["a", "a.b"])
@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        (None, "None", 0.0),
        ("None", None, 0.0),
        (None, None, 1.0),
        (None, "", 0.0),
        (None, 0, 0.0),
        (0, None, 0.0),
        ({"p": 1, "q": 2}, {"q": 2, "p": 1}, 1.0),
        ({"p": 1, "q": 2}, {"q": 2.0, "p": 1}, 1.0),
        ([{"p": {"x": 1, "y": 2}, "q": 3}], [{"q": 3, "p": {"y": 2, "x": 1}}], 1.0),
    ],
)
async def test_null_and_key_order_score_the_same_line_by_line(
    evaluator: Any,
    line_by_line: bool,
    key: str,
    output: Any,
    expected: Any,
    score: float,
) -> None:
    def at_key(value: Any) -> Any:
        return value if key == "a" else {"b": value}

    criteria = {"expectedOutput": {"a": at_key(expected)}}
    config = {"targetOutputKey": key, "lineByLineEvaluator": line_by_line}
    assert await _score(evaluator, at_key(output), criteria, **config) == score


@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        ({"p": 1, "q": 2}, {"p": 1, "q": 3}, 0.0),
        ([1, 2], [2, 1], 0.0),
        # The output key "a" is read once, not again inside the object.
        ({"a": 1, "z": 2}, {"a": 1, "z": 3}, 0.0),
        # Case is ignored, so it must not decide the order of the keys.
        ({"B": 1, "a": 2}, {"b": 1, "a": 2}, 1.0),
    ],
)
async def test_exact_match_line_by_line_compares_objects(
    output: Any, expected: Any, score: float
) -> None:
    criteria = {"expectedOutput": {"a": expected}}
    config = {"lineByLineEvaluator": True}
    assert await _score(ExactMatchEvaluator, output, criteria, **config) == score


@pytest.mark.parametrize("line_by_line", [False, True])
async def test_contains_finds_no_text_in_a_null_output(line_by_line: bool) -> None:
    criteria = {"searchText": "None"}
    config = {"lineByLineEvaluator": line_by_line}
    assert await _score(ContainsEvaluator, None, criteria, **config) == 0.0


@pytest.mark.parametrize("evaluator", [ExactMatchEvaluator, JsonSimilarityEvaluator])
@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        ("a\r\nb\r\nc", "a\nb\nc", 1.0),
        ("a\nb\nc", "a\r\nb\r\nc", 1.0),
        ("a\r\nb\r\nc", "a\r\nb\r\nc", 1.0),
        ("a\r\nx", "a\nb", 0.5),
    ],
)
async def test_line_by_line_reads_windows_line_endings(
    evaluator: Any, output: str, expected: str, score: float
) -> None:
    criteria = {"expectedOutput": {"a": expected}}
    assert await _score(evaluator, output, criteria, lineByLineEvaluator=True) == score


async def test_line_by_line_negated_fails_an_empty_output_that_is_expected() -> None:
    criteria = {"expectedOutput": {"a": ""}}
    config = {"lineByLineEvaluator": True, "negated": True}
    assert await _score(ExactMatchEvaluator, "", criteria, **config) == 0.0
    assert await _score(ExactMatchEvaluator, "x", criteria, **config) == 1.0


@pytest.mark.parametrize("key", ["a", "*", ["a"]])
@pytest.mark.parametrize(
    ("output", "expected", "ignoring_case", "with_case"),
    [
        ({"city": "Paris"}, {"city": "paris"}, 1.0, 0.0),
        (["Paris", {"b": "X"}], ["PARIS", {"b": "x"}], 1.0, 0.0),
        ({"city": "Paris"}, {"city": "Paris"}, 1.0, 1.0),
        ({"city": "Paris"}, {"city": "Rome"}, 0.0, 0.0),
        ({"City": "Paris"}, {"city": "Paris"}, 0.0, 0.0),
    ],
)
async def test_exact_match_reads_the_case_setting_inside_objects_and_lists(
    key: Any, output: Any, expected: Any, ignoring_case: float, with_case: float
) -> None:
    criteria = {"expectedOutput": {"a": expected}}
    config: dict[str, Any] = {"targetOutputKey": key}
    for case_sensitive, score in ((False, ignoring_case), (True, with_case)):
        config["caseSensitive"] = case_sensitive
        assert await _score(ExactMatchEvaluator, output, criteria, **config) == score


@pytest.mark.parametrize("evaluator", [ExactMatchEvaluator, JsonSimilarityEvaluator])
@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        (10, 10.0, 1.0),
        (10.0, 10, 1.0),
        (10, "10.0", 1.0),
        ("10.0", 10, 1.0),
        ({"n": 10}, {"n": 10.0}, 1.0),
        ({"n": [1, {"m": 2.0}]}, {"n": [1.0, {"m": 2}]}, 1.0),
        ([1, 2], [1.0, 2.0], 1.0),
        (10, "10\n20", 0.5),
        (10, "010", 0.0),
        ("10\n20", "10\n20", 1.0),
    ],
)
async def test_line_by_line_compares_a_number_by_value(
    evaluator: Any, output: Any, expected: Any, score: float
) -> None:
    criteria = {"expectedOutput": {"a": expected}}
    assert await _score(evaluator, output, criteria, lineByLineEvaluator=True) == score


@pytest.mark.parametrize(
    ("evaluator", "criteria", "score"),
    [
        (ExactMatchEvaluator, {"expectedOutput": {"a": "x\nz"}}, 0.5),
        (JsonSimilarityEvaluator, {"expectedOutput": {"a": "x\nz"}}, 0.5),
        (ContainsEvaluator, {"searchText": "x"}, 0.5),
    ],
)
@pytest.mark.parametrize(
    ("key", "wrap"),
    [
        ("a", lambda value: value),
        ("a.p", lambda value: {"p": value}),
        ("a[1].p", lambda value: [{"p": "other"}, {"p": value}]),
        ("a[0]", lambda value: [value]),
    ],
)
async def test_line_by_line_reads_the_lines_at_any_key(
    evaluator: Any, criteria: dict[str, Any], score: float, key: str, wrap: Any
) -> None:
    if "expectedOutput" in criteria:
        criteria = {"expectedOutput": {"a": wrap(criteria["expectedOutput"]["a"])}}
    config = {"targetOutputKey": key, "lineByLineEvaluator": True}
    assert await _score(evaluator, wrap("x\ny"), criteria, **config) == score


@pytest.mark.parametrize(
    "judge", [LLMJudgeOutputEvaluator, LLMJudgeStrictJSONSimilarityOutputEvaluator]
)
@pytest.mark.parametrize(
    ("key", "wrap"),
    [
        ("a.p", lambda value: {"p": value}),
        ("a[1].p", lambda value: [{"p": "other"}, {"p": value}]),
    ],
)
async def test_line_by_line_asks_the_judge_once_per_line(
    judge: Any, key: str, wrap: Any
) -> None:
    replies = [
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        tool_calls=[
                            SimpleNamespace(
                                arguments={"score": score, "justification": "ok"}
                            )
                        ]
                    )
                )
            ]
        )
        for score in (100, 50)
    ]
    service = AsyncMock(side_effect=replies)
    evaluator = judge.model_validate(
        {
            "evaluatorConfig": {
                "name": "test",
                "targetOutputKey": key,
                "lineByLineEvaluator": True,
                "prompt": "{{ActualOutput}} vs {{ExpectedOutput}}",
                "model": "some-model",
            },
            "id": str(uuid.uuid4()),
            "llm_service": service,
        }
    )
    execution = WorkloadExecution(
        agent_input={}, workload_output={"a": wrap("x\ny")}, workload_trace=[]
    )

    result = await evaluator.validate_and_evaluate_criteria(
        execution, {"expectedOutput": {"a": wrap("x\nz")}}
    )

    requests = [call.kwargs for call in service.await_args_list]
    assert [request["messages"][-1]["content"] for request in requests] == [
        "x vs x",
        "y vs z",
    ]
    assert {request["model"] for request in requests} == {"some-model"}
    assert result.score == 0.75


async def test_line_by_line_splits_a_nested_object_with_a_line_key_as_text() -> None:
    config = {"targetOutputKey": "a.p", "lineByLineEvaluator": True}
    criteria = {"expectedOutput": {"a": {"p": {"line": "x", "n": 2}}}}
    output = {"p": {"line": "x", "n": 1}}
    assert await _score(ExactMatchEvaluator, output, criteria, **config) == 0.0


@pytest.mark.parametrize(
    ("output", "text", "score"),
    [
        (12345678901234567890, "12345678901234567890", 1.0),
        (10, ".0", 0.0),
        (10.5, "10.5", 1.0),
        (None, "None", 0.0),
        (None, "on", 0.0),
        ("None", "none", 1.0),
    ],
)
async def test_contains(output: Any, text: str, score: float) -> None:
    assert await _score(ContainsEvaluator, output, {"searchText": text}) == score


@pytest.mark.parametrize(
    ("text", "score"),
    [
        ("C:\\temp\\report.csv", 1.0),
        ("first line\nsecond", 1.0),
        ('It\'s "done"', 1.0),
        ('"n": "Ada"', 1.0),
        ('"n":"Ada"', 1.0),
        ("'n': 'Ada'", 1.0),
        ('"ok": true', 1.0),
        ("café", 1.0),
        ("Bob", 0.0),
    ],
)
async def test_contains_in_the_whole_output(text: str, score: float) -> None:
    output = {
        "path": "C:\\temp\\report.csv",
        "lines": ["first line\nsecond line"],
        "said": 'It\'s "done"',
        "who": {"n": "Ada", "ok": True, "at": "café"},
    }

    criteria = {"searchText": text}

    whole = {"targetOutputKey": "*"}
    assert await _score(ContainsEvaluator, output, criteria, **whole) == score
    negated = {**whole, "negated": True}
    assert await _score(ContainsEvaluator, output, criteria, **negated) == 1.0 - score


async def test_classification_label_of_a_whole_number() -> None:
    evaluator = MulticlassClassificationEvaluator.model_validate(
        {
            "evaluatorConfig": {
                "name": "test",
                "targetOutputKey": "a",
                "classes": ["1", "2"],
            },
            "id": str(uuid.uuid4()),
        }
    )
    execution = WorkloadExecution(
        agent_input={}, workload_output={"a": 1}, workload_trace=[]
    )
    result = await evaluator.validate_and_evaluate_criteria(
        execution, {"expectedClass": "1"}
    )
    assert result.score == 1.0


@pytest.mark.parametrize(
    ("evaluator", "config"),
    [
        (MulticlassClassificationEvaluator, {"classes": ["None", "Refund"]}),
        (BinaryClassificationEvaluator, {"positiveClass": "None"}),
    ],
)
async def test_null_is_not_the_class_none(
    evaluator: Any, config: dict[str, Any]
) -> None:
    criteria = {"expectedClass": "None"}
    assert await _score(evaluator, "none", criteria, **config) == 1.0
    assert await _score(evaluator, None, criteria, **config) == 0.0


def _outputs(*values: str) -> list[ToolOutput]:
    return [ToolOutput(name="t", output=value) for value in values]


@pytest.mark.parametrize(
    ("actual", "expected", "score"),
    [
        (("x", "y"), ("y", "x"), 1.0),
        (("x", "y"), ("y",), 1.0),
        (("x", "y"), ("y", "z"), 0.0),
        (("x",), ("x", "x"), 0.0),
    ],
)
def test_strict_tool_output_does_not_depend_on_call_order(
    actual: tuple[str, ...], expected: tuple[str, ...], score: float
) -> None:
    result, _ = tool_calls_output_score(
        _outputs(*actual), _outputs(*expected), strict=True
    )
    assert result == score


@pytest.mark.parametrize(
    ("actual_args", "subset", "score"),
    [
        ({"id": 1}, False, 1.0),
        ({"id": 1, "force": True}, False, 0.0),
        ({"id": 1, "force": True}, True, 1.0),
        ({"force": True}, False, 0.0),
        ({"force": True}, True, 0.0),
    ],
)
def test_extra_tool_arguments_need_subset(
    actual_args: dict[str, Any], subset: bool, score: float
) -> None:
    result, _ = tool_calls_args_score(
        [ToolCall(name="delete", args=actual_args)],
        [ToolCall(name="delete", args={"id": 1})],
        subset=subset,
    )

    assert result == score


@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        (9007199254740993, 9007199254740992, 1.0 - 1e-9),
        (9007199254740993, 9007199254740993, 1.0),
        ([9007199254740993, 1], [9007199254740992, 1], 1.0 - 5e-10),
        (10**400 + 1, 10**400, 1.0 - 1e-9),
        (10, 10.0, 1.0),
        (9, 10, 0.9),
        (25, 10, 0.0),
        ([25, 1], [10, 1], 0.5),
        (0, 0, 1.0),
        (1, 0, 0.0),
        (-9, -10, 0.9),
    ],
)
async def test_json_similarity_of_integers(
    output: Any, expected: Any, score: float
) -> None:
    result = await _score(
        JsonSimilarityEvaluator, output, {"expectedOutput": {"a": expected}}
    )

    assert result == pytest.approx(score, abs=1e-12)
    assert (result == 1.0) is (output == expected)


@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        (float("nan"), 5, 0.0),
        (5.5, float("nan"), 0.0),
        (float("nan"), float("nan"), 1.0),
        (float("inf"), 5, 0.0),
        (5.5, float("inf"), 0.0),
        (float("inf"), float("inf"), 1.0),
        (float("-inf"), float("inf"), 0.0),
        (10**400, 1.5, 0.0),
        (1.5, 10**400, 0.0),
    ],
)
def test_compare_numbers_without_a_finite_float(
    output: int | float, expected: int | float, score: float
) -> None:
    assert compare_numbers(expected, output) == score
