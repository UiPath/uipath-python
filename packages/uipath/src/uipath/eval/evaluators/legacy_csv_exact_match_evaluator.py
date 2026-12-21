"""CSV exact match evaluator for comparing specific columns in CSV outputs."""

import json
from typing import Any

from pydantic import Field, field_validator
from uipath_eval_core.csv_match import csv_column_match, csv_record_scores

from uipath.eval.models import (
    BooleanEvaluationResult,
    EvaluationResult,
)

from ..models.models import WorkloadExecution
from .base_legacy_evaluator import LegacyEvaluationCriteria, LegacyEvaluatorConfig
from .legacy_deterministic_evaluator_base import BaseLegacyDeterministicEvaluator


class LegacyCSVExactMatchEvaluatorConfig(LegacyEvaluatorConfig):
    """Configuration for legacy CSV exact-match evaluators."""

    name: str = "LegacyCSVExactMatchEvaluator"


class LegacyCSVExactMatchEvaluator(
    BaseLegacyDeterministicEvaluator[LegacyCSVExactMatchEvaluatorConfig]
):
    """Evaluator that performs exact matching on specific columns in CSV outputs.

    This evaluator compares specific columns from actual and expected CSV outputs.
    It supports:
    - Multiple column comparison (comma-separated column names)
    - Case-insensitive column name matching
    - Job attachment inputs (automatic via base class)
    - Line-by-line evaluation (CSV-aware: preserves headers for each row)

    Line-by-line mode:
    When line_by_line_evaluation=True, the evaluator splits CSVs by line_delimiter
    and evaluates each data row separately. Headers from the first line are
    automatically prepended to each data row to create valid mini-CSVs.
    Results are aggregated using the average of all row scores.
    """

    target_sub_output_key: str = Field(
        ...,
        alias="targetSubOutputKey",
        description="Comma-separated list of column names to compare",
    )

    @field_validator("target_sub_output_key")
    @classmethod
    def validate_target_sub_output_key(cls, v: str) -> str:
        """Validate that target_sub_output_key is not empty."""
        if not v or not v.strip():
            raise ValueError("target_sub_output_key must not be empty")
        return v

    async def evaluate(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Evaluate whether specific CSV columns exactly match between actual and expected.

        Args:
            workload_execution: The execution details containing:
                - agent_input: The input received by the agent
                - workload_output: The actual output from the agent (can be CSV string or job attachment)
                - spans: The execution spans to use for the evaluation
            evaluation_criteria: The criteria to evaluate containing expected output

        Returns:
            EvaluationResult: Boolean result indicating whether the specified columns match

        Raises:
            ValueError: If CSV format is invalid or required columns are missing
        """
        # Get actual output (handles job attachments and target_output_key extraction)
        actual_output = self._get_actual_output(workload_execution)

        # Get expected output from criteria
        expected_output = evaluation_criteria.expected_output

        # Extract based on target_output_key if not wildcard
        if self.target_output_key and self.target_output_key != "*":
            if (
                isinstance(expected_output, dict)
                and self.target_output_key in expected_output
            ):
                expected_output = expected_output[self.target_output_key]

        # Extract CSV content from the outputs
        actual_csv = self._extract_csv_content(actual_output)
        expected_csv = self._extract_csv_content(expected_output)

        match = csv_column_match(actual_csv, expected_csv, self.target_sub_output_key)
        return BooleanEvaluationResult(score=match)

    def _extract_csv_content(self, output: Any) -> str:
        """Extract CSV content from various output formats.

        Args:
            output: The output value (can be string, dict with 'content' key, or other)

        Returns:
            CSV content as string

        Raises:
            ValueError: If output format is invalid or empty
        """
        csv_content = None

        # Handle dict with 'content' property
        if isinstance(output, dict):
            if "content" in output:
                csv_content = output["content"]
            else:
                # Try to serialize as JSON
                csv_content = json.dumps(output)
        # Handle string
        elif isinstance(output, str):
            csv_content = output
        else:
            # Try to convert to string
            csv_content = str(output)

        # Validate content is not empty
        if not csv_content or not csv_content.strip():
            raise ValueError("CSV output is null or empty")

        return csv_content

    async def _evaluate_line_by_line(
        self,
        workload_execution: WorkloadExecution,
        evaluation_criteria: LegacyEvaluationCriteria,
    ) -> EvaluationResult:
        """Override line-by-line evaluation to handle CSV structure properly.

        Compare logical records while preserving row details.

        Args:
            workload_execution: The execution details
            evaluation_criteria: The evaluation criteria

        Returns:
            NumericEvaluationResult with line-by-line details
        """
        # Import here to get NumericEvaluationResult
        from ..models.models import NumericEvaluationResult
        from .output_evaluator import (
            AggregationMethod,
            LineByLineEvaluationDetails,
            LineByLineEvaluationResult,
            LineEvaluationDetail,
        )

        # Get actual output (this handles job attachments automatically)
        actual_output = self._get_actual_output(workload_execution)

        # Get expected output from criteria
        expected_output = evaluation_criteria.expected_output

        # Extract based on target_output_key if not wildcard
        if self.target_output_key and self.target_output_key != "*":
            if (
                isinstance(expected_output, dict)
                and self.target_output_key in expected_output
            ):
                expected_output = expected_output[self.target_output_key]

        # Extract CSV content
        actual_csv = self._extract_csv_content(actual_output)
        expected_csv = self._extract_csv_content(expected_output)

        rows = csv_record_scores(
            actual_csv, expected_csv, self.target_sub_output_key, self.line_delimiter
        )
        line_details = [
            LineEvaluationDetail(
                line_number=i,
                actual=row.actual or "",
                expected=row.expected or "",
                score=float(row.match),
                details=None,
            )
            for i, row in enumerate(rows, 1)
        ]
        line_results = [
            (i, BooleanEvaluationResult(score=row.match))
            for i, row in enumerate(rows, 1)
        ]
        aggregated_score = sum(row.match for row in rows) / len(rows) if rows else 0.0

        # Create aggregated details
        details = LineByLineEvaluationDetails(
            line_by_line_results=line_details,
            total_lines_actual=sum(row.actual is not None for row in rows),
            total_lines_expected=sum(row.expected is not None for row in rows),
            aggregation_method=AggregationMethod.AVERAGE,
        )

        # Create the aggregated result
        aggregated_result = NumericEvaluationResult(
            score=aggregated_score,
            details=details,
        )

        # Attach line results container for runtime to extract
        setattr(  # noqa: B010
            aggregated_result,
            "_line_by_line_results",
            LineByLineEvaluationResult(
                line_results=line_results, aggregation_method=AggregationMethod.AVERAGE
            ),
        )

        return aggregated_result
