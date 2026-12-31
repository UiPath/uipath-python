"""Tests for targetOutputKey path resolution in legacy evaluators.

Tests nested dot notation and array indexing in LegacyExactMatchEvaluator
and LegacyJsonSimilarityEvaluator.
"""

from collections.abc import Callable
from functools import partial
from typing import Any

import pytest

from uipath.eval.evaluators import (
    ExactMatchEvaluator,
    LegacyExactMatchEvaluator,
    LegacyJsonSimilarityEvaluator,
)
from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.models.models import (
    ErrorEvaluationResult,
    LegacyEvaluatorCategory,
    LegacyEvaluatorType,
    UiPathEvaluationError,
    UiPathEvaluationErrorCategory,
    WorkloadExecution,
)

NESTED_OUTPUT = {
    "order_id": "ORD-001",
    "customer": {
        "name": "John Doe",
        "email": "john.doe@example.com",
        "address": {
            "street": "123 Main St",
            "city": "Springfield",
            "zip_code": "62701",
        },
    },
    "items": [
        {"name": "Widget", "quantity": 2, "price": 9.99},
        {"name": "Gadget", "quantity": 1, "price": 24.99},
    ],
    "summary": {"total": 44.97, "item_count": 3, "status": "completed"},
    "tags": ["priority", "express", "verified"],
}


def _make_exact_match_params(target_output_key: str = "*") -> dict[str, Any]:
    return {
        "id": "test-exact",
        "category": LegacyEvaluatorCategory.Deterministic,
        "type": LegacyEvaluatorType.Equals,
        "name": "ExactMatch",
        "description": "Test",
        "createdAt": "2025-01-01T00:00:00Z",
        "updatedAt": "2025-01-01T00:00:00Z",
        "targetOutputKey": target_output_key,
    }


def _make_json_sim_params(target_output_key: str = "*") -> dict[str, Any]:
    return {
        "id": "test-json-sim",
        "category": LegacyEvaluatorCategory.Deterministic,
        "type": LegacyEvaluatorType.JsonSimilarity,
        "name": "JsonSimilarity",
        "description": "Test",
        "createdAt": "2025-01-01T00:00:00Z",
        "updatedAt": "2025-01-01T00:00:00Z",
        "targetOutputKey": target_output_key,
    }


class TestExactMatchWithNestedPaths:
    """Test LegacyExactMatchEvaluator with nested targetOutputKey paths."""

    @pytest.mark.asyncio
    async def test_nested_dot_path_summary_status(self) -> None:
        evaluator = LegacyExactMatchEvaluator(
            **_make_exact_match_params("summary.status")
        )
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score is True

    @pytest.mark.asyncio
    async def test_nested_dot_path_customer_address_city(self) -> None:
        evaluator = LegacyExactMatchEvaluator(
            **_make_exact_match_params("customer.address.city")
        )
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score is True

    @pytest.mark.asyncio
    async def test_array_index_items_0_name(self) -> None:
        evaluator = LegacyExactMatchEvaluator(
            **_make_exact_match_params("items[0].name")
        )
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score is True

    @pytest.mark.asyncio
    async def test_array_index_tags_1(self) -> None:
        evaluator = LegacyExactMatchEvaluator(**_make_exact_match_params("tags[1]"))
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score is True

    @pytest.mark.asyncio
    async def test_nested_path_mismatch_fails(self) -> None:
        evaluator = LegacyExactMatchEvaluator(
            **_make_exact_match_params("summary.status")
        )
        original_summary = NESTED_OUTPUT["summary"]
        assert isinstance(original_summary, dict)
        modified_summary = {**original_summary, "status": "pending"}
        different_output = {**NESTED_OUTPUT, "summary": modified_summary}
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=different_output
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score is False

    @pytest.mark.asyncio
    async def test_flat_key_backward_compatible(self) -> None:
        """Flat key like 'order_id' still works as before."""
        evaluator = LegacyExactMatchEvaluator(**_make_exact_match_params("order_id"))
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score is True


class TestLineByLineWithoutText:
    """Test that an output that is no text scores as it does without line by line."""

    @pytest.mark.parametrize("line_by_line", [False, True])
    @pytest.mark.parametrize("key", ["a", "a.b"])
    @pytest.mark.parametrize(
        ("output", "expected", "matches"),
        [
            (None, "None", False),
            ("None", None, False),
            (None, None, True),
            (None, "", False),
            ({"p": 1, "q": 2}, {"q": 2, "p": 1}, True),
            ([{"p": {"x": 1, "y": 2}}], [{"p": {"y": 2.0, "x": 1}}], True),
            ([1, 2], [2, 1], False),
            (10, 10.0, True),
            (10, 11, False),
            (True, "true", False),
            (True, True, True),
            ({"a": 1, "z": 2}, {"a": 1, "z": 2}, True),
            ({"a": 1, "z": 2}, {"a": 1, "z": 3}, False),
        ],
    )
    async def test_same_score_as_without_line_by_line(
        self, line_by_line: bool, key: str, output: Any, expected: Any, matches: bool
    ) -> None:
        def at_key(value: Any) -> dict[str, Any]:
            return {"a": value if key == "a" else {"b": value}}

        execution = WorkloadExecution(
            agent_input={}, workload_trace=[], workload_output=at_key(output)
        )
        criteria = LegacyEvaluationCriteria(
            expected_output=at_key(expected), expected_agent_behavior=""
        )
        exact = LegacyExactMatchEvaluator(
            **_make_exact_match_params(key), lineByLineEvaluation=line_by_line
        )
        result = await exact.validate_and_evaluate_criteria(execution, criteria)
        assert result.score == float(matches)

        similar = LegacyJsonSimilarityEvaluator(
            **_make_json_sim_params(key), lineByLineEvaluation=line_by_line
        )
        result = await similar.validate_and_evaluate_criteria(execution, criteria)
        assert (result.score == 100.0) is matches


class TestJsonSimilarityWithNestedPaths:
    """Test LegacyJsonSimilarityEvaluator with nested targetOutputKey paths."""

    @pytest.mark.asyncio
    async def test_json_similarity_with_target_key_summary(self) -> None:
        """JSON similarity on nested 'summary' object should score 100."""
        evaluator = LegacyJsonSimilarityEvaluator(**_make_json_sim_params("summary"))
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score == 100.0

    @pytest.mark.asyncio
    async def test_json_similarity_with_target_key_customer(self) -> None:
        """JSON similarity on nested 'customer' object should score 100."""
        evaluator = LegacyJsonSimilarityEvaluator(**_make_json_sim_params("customer"))
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score == 100.0

    @pytest.mark.asyncio
    async def test_json_similarity_with_target_key_items_0(self) -> None:
        """JSON similarity on items[0] should score 100 when matching."""
        evaluator = LegacyJsonSimilarityEvaluator(**_make_json_sim_params("items[0]"))
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score == 100.0

    @pytest.mark.asyncio
    async def test_json_similarity_wildcard_unchanged(self) -> None:
        """Wildcard '*' should compare the full output (backward compatible)."""
        evaluator = LegacyJsonSimilarityEvaluator(**_make_json_sim_params("*"))
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        assert result.score == 100.0

    @pytest.mark.asyncio
    async def test_json_similarity_partial_match_with_target(self) -> None:
        """When target narrows to a sub-object, partial matches still work."""
        evaluator = LegacyJsonSimilarityEvaluator(**_make_json_sim_params("summary"))
        different_summary = {
            **NESTED_OUTPUT,
            "summary": {"total": 45.0, "item_count": 3, "status": "completed"},
        }
        result = await evaluator.evaluate(
            WorkloadExecution(
                agent_input={}, workload_trace=[], workload_output=different_summary
            ),
            LegacyEvaluationCriteria(
                expected_output=NESTED_OUTPUT, expected_agent_behavior=""
            ),
        )
        # total: 45.0 vs 44.97 -> very close but not exact
        assert result.score > 99.0
        assert result.score < 100.0


@pytest.mark.parametrize("key", ["customer..name", "items[0]name", "summary."])
@pytest.mark.parametrize(
    "evaluator",
    [
        lambda key: LegacyExactMatchEvaluator(**_make_exact_match_params(key)),
        lambda key: LegacyJsonSimilarityEvaluator(**_make_json_sim_params(key)),
        lambda key: ExactMatchEvaluator.model_validate(
            {"id": "exact", "evaluatorConfig": {"name": "e", "targetOutputKey": key}}
        ),
        lambda key: ExactMatchEvaluator.model_validate(
            {"id": "exact", "evaluatorConfig": {"name": "e", "targetOutputKey": [key]}}
        ),
    ],
    ids=["legacy-exact", "legacy-json", "exact", "exact-list"],
)
async def test_a_malformed_key_is_an_error_that_names_it(
    evaluator: Callable[[str], Any], key: str
) -> None:
    judge = evaluator(key)
    criteria = {"expectedOutput": NESTED_OUTPUT, "expectedAgentBehavior": ""}
    result = await judge.validate_and_evaluate_criteria(
        WorkloadExecution(
            agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
        ),
        criteria,
    )
    assert isinstance(result, ErrorEvaluationResult)
    assert f"Invalid path: '{key}'" in str(result.details)


@pytest.mark.parametrize("key", ["customer..name", ["customer..name"]])
@pytest.mark.parametrize("malformed_side", ["actual", "expected"])
def test_a_malformed_key_is_a_user_error(
    key: str | list[str], malformed_side: str
) -> None:
    judge = ExactMatchEvaluator.model_validate(
        {"id": "exact", "evaluatorConfig": {"name": "e", "targetOutputKey": key}}
    )
    execution = WorkloadExecution(
        agent_input={}, workload_trace=[], workload_output=NESTED_OUTPUT
    )
    criteria = judge.validate_evaluation_criteria({"expectedOutput": NESTED_OUTPUT})
    resolve = {
        "actual": partial(judge._get_actual_output, execution),
        "expected": partial(judge._get_expected_output, criteria),
    }[malformed_side]
    with pytest.raises(UiPathEvaluationError) as raised:
        resolve()
    info = raised.value.error_info
    assert info.code == "Python.TARGET_OUTPUT_KEY_NOT_FOUND"
    assert info.category == UiPathEvaluationErrorCategory.USER
    assert "Invalid path: 'customer..name'" in info.detail


LEGACY_EVALUATORS = pytest.mark.parametrize(
    "make_evaluator",
    [
        lambda **extra: LegacyExactMatchEvaluator(
            **_make_exact_match_params("checks.policy"), **extra
        ),
        lambda **extra: LegacyJsonSimilarityEvaluator(
            **_make_json_sim_params("checks.policy"), **extra
        ),
    ],
    ids=["exact", "json"],
)


async def _score(evaluator: Any, actual: Any, expected: Any) -> Any:
    return await evaluator.validate_and_evaluate_criteria(
        WorkloadExecution(agent_input={}, workload_trace=[], workload_output=actual),
        {"expectedOutput": expected, "expectedAgentBehavior": ""},
    )


@LEGACY_EVALUATORS
@pytest.mark.parametrize("line_by_line", [False, True])
@pytest.mark.parametrize(
    ("actual", "expected", "missing_in"),
    [
        ({"result": 1}, {"result": 1}, "expected and actual"),
        ({"result": 1}, {"checks": {"policy": "ok"}}, "actual"),
        ({"checks": {"policy": "ok"}}, {"result": 1}, "expected"),
        ({"checks": []}, {"checks": {"policy": "ok"}}, "actual"),
        ({"checks.policy": "ok"}, {"checks.policy": "ok"}, "expected and actual"),
    ],
)
async def test_a_missing_key_is_an_error_that_names_the_side(
    make_evaluator: Callable[..., Any],
    line_by_line: bool,
    actual: Any,
    expected: Any,
    missing_in: str,
) -> None:
    evaluator = make_evaluator(lineByLineEvaluation=line_by_line)
    result = await _score(evaluator, actual, expected)
    assert isinstance(result, ErrorEvaluationResult)
    assert result.error_info is not None
    assert result.error_info.code == "Python.TARGET_OUTPUT_KEY_NOT_FOUND"
    assert result.error_info.category == UiPathEvaluationErrorCategory.USER
    assert (
        result.error_info.detail
        == f"Target output key 'checks.policy' not found in {missing_in} output"
    )


@LEGACY_EVALUATORS
@pytest.mark.parametrize("value", [None, "", {}, [], 0, False])
async def test_an_empty_value_at_the_key_is_not_a_missing_key(
    make_evaluator: Callable[..., Any], value: Any
) -> None:
    output = {"checks": {"policy": value}}
    result = await _score(make_evaluator(), output, output)
    assert not isinstance(result, ErrorEvaluationResult)
    assert result.score in (True, 100.0)


@LEGACY_EVALUATORS
async def test_line_by_line_compares_the_lines_at_a_nested_key(
    make_evaluator: Callable[..., Any],
) -> None:
    result = await _score(
        make_evaluator(lineByLineEvaluation=True),
        {"checks": {"policy": "a\nb"}},
        {"checks": {"policy": "a\nc"}},
    )
    assert [line.score for line in result.details.line_by_line_results] in (
        [True, False],
        [100.0, 0.0],
    )


async def test_line_by_line_still_compares_plain_texts() -> None:
    evaluator = LegacyExactMatchEvaluator(
        **_make_exact_match_params("result"), lineByLineEvaluation=True
    )
    assert (await _score(evaluator, "a\nb", "a\nc")).score == 0.5
    assert (await _score(evaluator, {"result": "a\nb"}, "a\nb")).score == 1.0


@pytest.mark.parametrize("line_by_line", [False, True])
@pytest.mark.parametrize(
    "make_params", [_make_exact_match_params, _make_json_sim_params]
)
async def test_a_malformed_key_is_an_error_when_the_output_has_that_key(
    make_params: Callable[[str], dict[str, Any]], line_by_line: bool
) -> None:
    evaluator_class: Any = (
        LegacyExactMatchEvaluator
        if make_params is _make_exact_match_params
        else LegacyJsonSimilarityEvaluator
    )
    evaluator = evaluator_class(
        **make_params("customer..name"), lineByLineEvaluation=line_by_line
    )
    output = {"customer..name": "x"}
    result = await _score(evaluator, output, output)
    assert isinstance(result, ErrorEvaluationResult)
    assert "Invalid path: 'customer..name'" in str(result.details)


@LEGACY_EVALUATORS
async def test_line_by_line_compares_plain_texts_with_a_nested_key(
    make_evaluator: Callable[..., Any],
) -> None:
    result = await _score(make_evaluator(lineByLineEvaluation=True), "a\nb", "a\nc")
    assert result.score in (0.5, 50.0)
