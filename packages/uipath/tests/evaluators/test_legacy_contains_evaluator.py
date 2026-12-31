"""Contains evaluators saved in low-code eval sets, created as the runtime does."""

from typing import Any

import pytest

from uipath.eval.evaluators import LegacyContainsEvaluator
from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.models.models import (
    ErrorEvaluationResult,
    EvaluationResult,
    WorkloadExecution,
)


async def evaluate(output: Any, expected: Any, **config: Any) -> EvaluationResult:
    evaluator = EvaluatorFactory.create_evaluator(
        {
            "id": "contains",
            "name": "Contains",
            "description": "",
            "category": 0,
            "type": 2,
            "targetOutputKey": "result",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
            **config,
        }
    )
    assert isinstance(evaluator, LegacyContainsEvaluator)
    return await evaluator.validate_and_evaluate_criteria(
        WorkloadExecution(agent_input={}, workload_trace=[], workload_output=output),
        LegacyEvaluationCriteria(expected_output=expected, expected_agent_behavior=""),
    )


@pytest.mark.parametrize(
    ("actual", "expected", "contained"),
    [
        ("Invoice 42", "voice", True),
        ("Invoice 42", "invoice", False),
        (["a", "b"], "b", True),
        (["ab"], "a", False),
        ([1, 2], 2.0, True),
        ([1], True, False),
        ([{"id": 1, "n": "x"}], {"n": "x", "id": 1}, True),
    ],
)
async def test_contains_and_its_negation(
    actual: Any, expected: Any, contained: bool
) -> None:
    for negated in (False, True):
        result = await evaluate(
            {"result": actual}, {"result": expected}, isNegated=negated
        )
        assert result.score is (contained != negated)


async def test_the_whole_output_and_a_nested_key() -> None:
    assert (await evaluate("Invoice", "voice", targetOutputKey="*")).score is True
    nested = {"a": {"b": "Invoice"}}, {"a": {"b": "voice"}}
    assert (await evaluate(*nested, targetOutputKey="a.b")).score is True


@pytest.mark.parametrize("expected", [None, {}])
async def test_a_row_without_expected_output_uses_the_evaluators_value(
    expected: Any,
) -> None:
    assert (await evaluate({"result": "Invoice"}, expected, value="voice")).score
    result = await evaluate({"result": "Invoice"}, expected)
    assert isinstance(result, ErrorEvaluationResult)


@pytest.mark.parametrize("negated", [False, True])
@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ({"other": "Invoice"}, {"result": "voice"}),
        ({"result": "Invoice"}, {"other": "voice"}),
        ({"result": "Invoice"}, {"result": " "}),
        ({"result": 42}, {"result": "42"}),
        ({"result": "42"}, {"result": 42}),
        ({"result": None}, {"result": "42"}),
        ({"result": [None]}, {"result": None}),
    ],
)
async def test_what_cannot_be_checked_is_an_error_even_when_negated(
    output: Any, expected: Any, negated: bool
) -> None:
    result = await evaluate(output, expected, isNegated=negated)
    assert isinstance(result, ErrorEvaluationResult)


async def test_line_by_line() -> None:
    result = await evaluate(
        {"result": "Invoice 1\nReceipt 2"},
        {"result": "Invoice\nInvoice"},
        lineByLineEvaluation=True,
    )
    assert result.score == 0.5


@pytest.mark.parametrize("expected", [None, {}])
@pytest.mark.parametrize(
    ("key", "output"),
    [
        ("*", "Invoice 1\nReceipt 2"),
        ("result", {"result": "Invoice 1\nReceipt 2"}),
        ("a.b", {"a": {"b": "Invoice 1\nReceipt 2"}}),
    ],
)
async def test_line_by_line_uses_the_evaluators_value(
    key: str, output: Any, expected: Any
) -> None:
    config = {"targetOutputKey": key, "lineByLineEvaluation": True}
    result = await evaluate(output, expected, value="Invoice\nInvoice", **config)
    assert result.score == 0.5
    result = await evaluate(output, expected, **config)
    assert isinstance(result, ErrorEvaluationResult)


@pytest.mark.parametrize(("expected", "contained"), [("a", False), ("ab", True)])
async def test_line_by_line_checks_the_elements_of_a_list(
    expected: str, contained: bool
) -> None:
    for negated in (False, True):
        result = await evaluate(
            {"result": ["ab"]},
            {"result": expected},
            lineByLineEvaluation=True,
            isNegated=negated,
        )
        assert result.score is (contained != negated)
