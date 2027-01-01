"""Fill an evaluator's criteria with the values its eval item has."""

from typing import Any

from ..evaluators.output_evaluator import OutputEvaluationCriteria


def with_item_value(
    criteria: dict[str, Any] | None, criteria_type: type[Any], field: str, value: Any
) -> dict[str, Any]:
    """Add the item's value, unless the criteria have their own under either name."""
    criteria = criteria or {}
    alias = criteria_type.model_fields[field].alias or field
    if field in criteria or alias in criteria:
        return criteria
    return {**criteria, alias: value}


def with_expected_output(
    criteria: dict[str, Any] | None, criteria_type: type[Any], expected_output: Any
) -> dict[str, Any] | None:
    """Add the item's expected output to the criteria of an output evaluator."""
    if expected_output is None or not issubclass(
        criteria_type, OutputEvaluationCriteria
    ):
        return criteria
    return with_item_value(criteria, criteria_type, "expected_output", expected_output)
