"""Utilities for line-by-line evaluation."""

from typing import TYPE_CHECKING, Any, Callable

from uipath_evals.scoring.lines import split_into_lines, wrap_line_in_structure

if TYPE_CHECKING:
    from ..models import EvaluationResult, WorkloadExecution

__all__ = [
    "aggregate_line_scores",
    "build_line_by_line_result",
    "evaluate_lines",
    "split_into_lines",
    "wrap_line_in_structure",
]


def aggregate_line_scores(line_results: list[tuple[int, Any]]) -> float:
    """Aggregate scores from line evaluation results.

    Args:
        line_results: List of (line_number, result) tuples

    Returns:
        Average score across all lines
    """
    if not line_results:
        return 0.0

    scores = []
    for _line_num, result in line_results:
        if hasattr(result, "score"):
            score = result.score
            # Convert boolean to float
            if isinstance(score, bool):
                scores.append(1.0 if score else 0.0)
            else:
                scores.append(float(score))

    return sum(scores) / len(scores) if scores else 0.0


async def evaluate_lines(
    actual_lines: list[Any],
    expected_lines: list[Any],
    target_output_key: str,
    workload_execution: "WorkloadExecution",
    evaluate_fn: Callable[[Any, Any], Any],
    create_line_criteria_fn: Callable[[Any], Any],
) -> tuple[list[Any], list[tuple[int, "EvaluationResult"]]]:
    """Evaluate each line and return details and results.

    Args:
        actual_lines: List of actual output lines
        expected_lines: List of expected output lines
        target_output_key: Key for wrapping lines
        workload_execution: Original workload execution
        evaluate_fn: Function to evaluate (line_execution, line_criteria) -> result
        create_line_criteria_fn: Function to create criteria for a line (expected_line) -> criteria

    Returns:
        Tuple of (line_details, line_results)
    """
    # Import here to avoid circular dependency
    from .output_evaluator import LineEvaluationDetail

    line_details = []
    line_results: list[tuple[int, Any]] = []
    # Without a line on either side, the empty text is compared as one line.
    max_lines = max(len(actual_lines), len(expected_lines), 1)

    for i in range(max_lines):
        actual_line = actual_lines[i] if i < len(actual_lines) else ""
        expected_line = expected_lines[i] if i < len(expected_lines) else ""

        # Wrap lines in the same structure as original output
        line_agent_output = wrap_line_in_structure(actual_line, target_output_key)

        # Create a modified workload execution for this line
        from ..models.models import WorkloadExecution

        line_agent_execution = WorkloadExecution(
            agent_input=workload_execution.agent_input,
            workload_output=line_agent_output,
            workload_trace=workload_execution.workload_trace,
            expected_agent_behavior=getattr(
                workload_execution, "expected_agent_behavior", None
            ),
            simulation_instructions=getattr(
                workload_execution, "simulation_instructions", ""
            ),
        )

        # Create criteria for this line using the provided function
        line_criteria = create_line_criteria_fn(expected_line)

        # Evaluate this line
        line_result = await evaluate_fn(line_agent_execution, line_criteria)

        # Store line evaluation detail
        score_value = line_result.score if hasattr(line_result, "score") else 0.0
        line_details.append(
            LineEvaluationDetail(
                line_number=i + 1,
                actual=str(actual_line),
                expected=str(expected_line),
                score=score_value,
                details=line_result.details
                if hasattr(line_result, "details")
                else None,
            )
        )

        # Store for runtime extraction
        line_results.append((i + 1, line_result))

    return line_details, line_results


def build_line_by_line_result(
    line_details: list[Any],
    line_results: list[tuple[int, Any]],
    actual_lines: list[str],
    expected_lines: list[str],
) -> Any:
    """Build the final aggregated result with line-by-line details.

    Args:
        line_details: List of LineEvaluationDetail objects
        line_results: List of (line_number, result) tuples
        actual_lines: Original actual lines
        expected_lines: Original expected lines

    Returns:
        NumericEvaluationResult with line-by-line details attached
    """
    from ..models.models import NumericEvaluationResult
    from .output_evaluator import (
        AggregationMethod,
        LineByLineEvaluationDetails,
        LineByLineEvaluationResult,
    )

    # Calculate aggregate score
    aggregated_score = aggregate_line_scores(line_results)

    # Create aggregated details
    details = LineByLineEvaluationDetails(
        line_by_line_results=line_details,
        total_lines_actual=len(actual_lines),
        total_lines_expected=len(expected_lines),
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
