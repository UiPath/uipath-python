"""Adapters for deterministic Contains and Regex assertions."""

from typing import Any

from pydantic import AliasChoices, ConfigDict, Field
from uipath_eval_core.patterns import contains, regex_match

from .._helpers.output_path import resolve_output_path
from ..models import BooleanEvaluationResult, LegacyEvaluatorType
from ..models.models import WorkloadExecution
from .base_legacy_evaluator import LegacyEvaluationCriteria, LegacyEvaluatorConfig
from .legacy_deterministic_evaluator_base import BaseLegacyDeterministicEvaluator


class LegacyPatternConfig(LegacyEvaluatorConfig):
    """Configuration for legacy text and list matching."""

    name: str = "LegacyPatternEvaluator"


class LegacyPatternEvaluator(BaseLegacyDeterministicEvaluator[LegacyPatternConfig]):
    """Evaluate the selected output against row criteria or the legacy value."""

    model_config = ConfigDict(populate_by_name=True)

    value: Any = None
    is_negated: bool = Field(
        default=False,
        alias="isNegated",
        validation_alias=AliasChoices("isNegated", "negated"),
    )

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> BooleanEvaluationResult:
        """Missing output paths fail before applying negation."""
        actual = resolve_output_path(
            workload_execution.workload_output, self.target_output_key
        )
        expected = evaluation_criteria.expected_output
        if expected is None:
            expected = self.value
        else:
            expected = resolve_output_path(expected, self.target_output_key)
        if self.type == LegacyEvaluatorType.Contains:
            score = contains(actual, expected, negated=self.is_negated)
        elif self.type == LegacyEvaluatorType.Regex:
            score = regex_match(actual, expected, negated=self.is_negated)
        else:
            raise ValueError("Unsupported pattern assertion")
        return BooleanEvaluationResult(score=score)
