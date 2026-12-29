"""Exact match evaluator for workload outputs."""

from typing import Any

from pydantic import Field, model_validator
from uipath_evals.scoring.number_text import number_equals_text

from .._helpers.helpers import to_json_value
from ..models import (
    EvaluationResult,
    EvaluatorType,
    NumericEvaluationResult,
    WorkloadExecution,
)
from ._aggregator_specs import AggregatorSpec
from ._conversation_messages import drop_unexpected_citations
from .base_evaluator import BaseEvaluatorJustification
from .output_evaluator import (
    OutputEvaluationCriteria,
    OutputEvaluator,
    OutputEvaluatorConfig,
)


def _json_equal(actual: Any, expected: Any) -> bool:
    """Whether two JSON values are equal at every level. In Python, True == 1."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _json_equal(value, expected[key]) for key, value in actual.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(map(_json_equal, actual, expected))
    return actual == expected


class ExactMatchEvaluatorConfig(OutputEvaluatorConfig[OutputEvaluationCriteria]):
    """Configuration for the exact match evaluator."""

    name: str = "ExactMatchEvaluator"
    case_sensitive: bool = False
    negated: bool = False
    classes: list[str] | None = Field(
        default=None,
        description=(
            "Label vocabulary shared by every aggregator on this evaluator. "
            "Labels are matched case-insensitively against the per-datapoint "
            "expected/actual outputs."
        ),
    )
    aggregators: list[AggregatorSpec] | None = Field(
        default=None,
        description=(
            "Dataset-level metrics (precision / recall / F-score / confusion "
            "matrix) computed over the per-datapoint match outcomes. Requires "
            "``classes``."
        ),
    )

    @model_validator(mode="after")
    def _validate_aggregators(self) -> "ExactMatchEvaluatorConfig":
        """Aggregators need a usable class vocabulary and per-label outcomes."""
        if not self.aggregators:
            return self
        if not self.classes:
            raise ValueError(
                f"ExactMatch evaluator '{self.name}' declares aggregators but no "
                "``classes`` list. Set ``classes`` to the label vocabulary the "
                "aggregators should compute Precision/Recall/F-score over."
            )
        if self.line_by_line_evaluator:
            raise ValueError(
                f"ExactMatch evaluator '{self.name}': aggregators are not "
                "supported with line_by_line_evaluator — per-line results carry "
                "no expected/actual labels, so every datapoint would be skipped."
            )
        if self.case_sensitive:
            raise ValueError(
                f"ExactMatch evaluator '{self.name}': aggregators are not "
                "supported with case_sensitive — the confusion matrix buckets "
                "labels case-insensitively, so a datapoint could score 0.0 yet "
                "land on the true-positive diagonal."
            )
        if self.negated:
            raise ValueError(
                f"ExactMatch evaluator '{self.name}': aggregators are not "
                "supported with negated — negation flips only the per-datapoint "
                "score, not the justification's expected/actual labels, so the "
                "confusion matrix would put matches on the true-positive diagonal "
                "while they scored 0.0 (and vice versa)."
            )
        lowered = [c.lower() for c in self.classes]
        if any(not c.strip() or c != c.strip() for c in self.classes) or len(
            set(lowered)
        ) != len(lowered):
            raise ValueError(
                f"ExactMatch evaluator '{self.name}': ``classes`` must be "
                "non-blank, have no leading/trailing whitespace, and be unique "
                "case-insensitively — labels are matched case-insensitively, so "
                "duplicates would collapse onto one matrix index, and padded "
                "labels would never match anything."
            )
        return self


class ExactMatchEvaluator(
    OutputEvaluator[
        OutputEvaluationCriteria, ExactMatchEvaluatorConfig, BaseEvaluatorJustification
    ]
):
    """Evaluator that performs exact structural matching between expected and actual outputs.

    This evaluator returns True if the actual output exactly matches the expected output
    after canonical JSON normalization, and False otherwise. Numbers are compared by
    value, so 10 and 10.0 match. A boolean never matches a number. When the output itself is a single value, a number also
    matches its text, such as "10"; inside an object or a list it does not.
    """

    @classmethod
    def get_evaluator_id(cls) -> str:
        """Get the evaluator id."""
        return EvaluatorType.EXACT_MATCH.value

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: OutputEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate whether actual output exactly matches expected output.

        Args:
            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - workload_output: The actual output from the agent
                - workload_trace: The execution spans to use for the evaluation
            evaluation_criteria: The criteria to evaluate

        Returns:
            EvaluationResult: Boolean result indicating exact match (True/False)
        """
        actual, expected = drop_unexpected_citations(
            workload_execution.workload_output,
            evaluation_criteria.expected_output,
            self.evaluator_config.target_output_key,
        )
        actual_output = self._get_actual_output(
            workload_execution.model_copy(update={"workload_output": actual})
        )
        expected_output = self._get_expected_output(
            evaluation_criteria.model_copy(update={"expected_output": expected})
        )

        if actual_output is None or expected_output is None:
            # As text, null would read "None" and match that word.
            is_exact_match = actual_output is expected_output
        elif isinstance(actual_output, str) or isinstance(expected_output, str):
            actual_str = str(actual_output)
            expected_str = str(expected_output)
            if not self.evaluator_config.case_sensitive:
                actual_str = actual_str.lower()
                expected_str = expected_str.lower()
            is_exact_match = (
                actual_str == expected_str
                or number_equals_text(actual_output, expected_output)
                or number_equals_text(expected_output, actual_output)
            )
        else:
            is_exact_match = _json_equal(actual_output, expected_output)

        if self.evaluator_config.negated:
            is_exact_match = not is_exact_match

        validated_justification = self.validate_justification(
            {
                "expected": to_json_value(expected_output),
                "actual": to_json_value(actual_output),
            }
        )
        return NumericEvaluationResult(
            score=float(is_exact_match),
            details=validated_justification,
        )
