"""Base class for all output evaluator configurations."""

import json
from enum import Enum
from typing import TYPE_CHECKING, Any, TypeVar, Union

from pydantic import BaseModel, Field
from uipath_evals.scoring.number_text import (
    is_number,
    text_to_number,
    with_plain_numbers,
)
from uipath_evals.scoring.output_path import resolve_output_path

from .._helpers.helpers import boolean_to_text
from .._helpers.renamed_keyword import accepts_old_keyword
from ..models import WorkloadExecution
from ..models.models import UiPathEvaluationError, UiPathEvaluationErrorCategory
from .attachment_utils import (
    download_attachment_as_string,
    extract_attachment_id,
    is_job_attachment_uri,
)
from .base_evaluator import (
    BaseEvaluationCriteria,
    BaseEvaluator,
    BaseEvaluatorConfig,
    BaseEvaluatorJustification,
)
from .line_by_line_utils import (
    split_into_lines,
)

if TYPE_CHECKING:
    from ..models import EvaluationResult


class AggregationMethod(str, Enum):
    """Aggregation methods for line-by-line evaluation scores."""

    AVERAGE = "average"
    MAX = "max"
    MIN = "min"
    MEDIAN = "median"


class LineEvaluationDetail(BaseModel):
    """Details for a single line evaluation."""

    line_number: int
    actual: str
    expected: str
    score: float | bool
    details: Any = None


class LineByLineEvaluationDetails(BaseModel):
    """Aggregated details for line-by-line evaluation."""

    line_by_line_results: list[LineEvaluationDetail]
    total_lines_actual: int
    total_lines_expected: int
    aggregation_method: AggregationMethod = AggregationMethod.AVERAGE


class LineByLineEvaluationResult(BaseModel):
    """Container for line-by-line evaluation results.

    This is attached to the aggregated NumericEvaluationResult to allow
    the runtime to extract individual line results and store them separately.
    """

    model_config = {"arbitrary_types_allowed": True}

    line_results: list[tuple[int, Any]]  # (line_number, result)
    aggregation_method: AggregationMethod = AggregationMethod.AVERAGE


class OutputEvaluationCriteria(BaseEvaluationCriteria):
    """Base class for all output evaluation criteria."""

    expected_output: dict[str, Any] | str = Field(..., alias="expectedOutput")


T = TypeVar("T", bound=BaseEvaluationCriteria)
T_OutputCriteria = TypeVar("T_OutputCriteria", bound=OutputEvaluationCriteria)


class OutputEvaluatorConfig(BaseEvaluatorConfig[T]):
    """Base class for all output evaluator configurations.

    Generic over T to allow subclasses to define their own
    specific output evaluation criteria types while maintaining type safety.
    """

    target_output_key: str | list[str] = Field(
        default="*",
        description="Key or list of keys to extract output from workload execution",
    )
    line_by_line_evaluator: bool = Field(
        default=False,
        description="If True, split output by delimiter and evaluate each line separately",
    )
    line_delimiter: str = Field(
        default="\n",
        description="Delimiter to split output when line_by_line_evaluator is True",
    )


C = TypeVar("C", bound=OutputEvaluatorConfig[Any])
J = TypeVar("J", bound=Union[str, BaseEvaluatorJustification])


def _with_sorted_keys(value: Any) -> Any:
    """Return the value with the keys of its objects in one order, at any depth."""
    if isinstance(value, dict):
        # Case only breaks ties, as Exact Match ignores it by default.
        keys = sorted(value, key=lambda key: (str(key).lower(), str(key)))
        return {key: _with_sorted_keys(value[key]) for key in keys}
    if isinstance(value, list):
        return [_with_sorted_keys(item) for item in value]
    return value


def _line_to_number(line: Any) -> Any:
    """Return the number that a line writes, and null as it is."""
    return None if line is None else text_to_number(line)


# NOTE: This evaluator is only used in coded evaluators
class BaseOutputEvaluator(BaseEvaluator[T, C, J]):
    """Abstract base class for all output evaluators.

    Generic Parameters:
        T_OutputCriteria: The output evaluation criteria type
        C: The output evaluator config type (bound to OutputEvaluatorConfig[T_OutputCriteria])
        J: The justification type
    """

    def _tuples_to_lists(self, obj: Any) -> Any:
        """Recursively turn tuples into lists, so both sides have JSON types."""
        if isinstance(obj, dict):
            return {k: self._tuples_to_lists(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self._tuples_to_lists(v) for v in obj]
        return obj

    @accepts_old_keyword
    def _get_actual_output(self, workload_execution: WorkloadExecution) -> Any:
        """Get the actual output from the workload execution.

        If the output is a job attachment URI, downloads the attachment
        and returns its content as a string.
        """
        key = self.evaluator_config.target_output_key

        if isinstance(key, list):
            if not isinstance(workload_execution.workload_output, dict):
                raise UiPathEvaluationError(
                    code="INVALID_ACTUAL_OUTPUT",
                    title="When target output keys are specified, actual output must be a dictionary",
                    detail=f"Got {type(workload_execution.workload_output).__name__}",
                    category=UiPathEvaluationErrorCategory.USER,
                )
            try:
                list_result: dict[str, Any] = {
                    k: resolve_output_path(workload_execution.workload_output, k)
                    for k in key
                }
            except (KeyError, IndexError, TypeError, ValueError) as e:
                raise UiPathEvaluationError(
                    code="TARGET_OUTPUT_KEY_NOT_FOUND",
                    title="One or more target output keys not found in actual output",
                    detail=f"Error: {e}",
                    category=UiPathEvaluationErrorCategory.USER,
                ) from e
            for k, v in list_result.items():
                if is_job_attachment_uri(v):
                    attachment_id = extract_attachment_id(v)
                    list_result[k] = download_attachment_as_string(attachment_id)
            return self._tuples_to_lists(list_result)
        elif key != "*":
            try:
                result = resolve_output_path(workload_execution.workload_output, key)
            except (KeyError, IndexError, TypeError, ValueError) as e:
                raise UiPathEvaluationError(
                    code="TARGET_OUTPUT_KEY_NOT_FOUND",
                    title="Target output key not found in actual output",
                    detail=f"Error: {e}",
                    category=UiPathEvaluationErrorCategory.USER,
                ) from e
        else:
            result = workload_execution.workload_output

        if is_job_attachment_uri(result):
            attachment_id = extract_attachment_id(result)
            result = download_attachment_as_string(attachment_id)

        return self._tuples_to_lists(result)

    def _get_full_expected_output(self, evaluation_criteria: T) -> Any:
        """Get the full expected output from the evaluation criteria."""
        raise UiPathEvaluationError(
            code="NOT_IMPLEMENTED",
            title="This method was not implemented by the subclass.",
            detail="This method was not implemented by the subclass.",
            category=UiPathEvaluationErrorCategory.SYSTEM,
        )

    def _resolve_list_key_expected(
        self, expected_output: Any, keys: list[str]
    ) -> dict[str, Any]:
        """Parse and resolve expected output for a list of keys."""
        if isinstance(expected_output, str):
            try:
                expected_output = json.loads(expected_output)
            except json.JSONDecodeError as e:
                raise UiPathEvaluationError(
                    code="INVALID_EXPECTED_OUTPUT",
                    title="When target output keys are specified, expected output must be a dictionary or a valid JSON string",
                    detail=f"Error: {e}",
                    category=UiPathEvaluationErrorCategory.USER,
                ) from e
        if not isinstance(expected_output, dict):
            raise UiPathEvaluationError(
                code="INVALID_EXPECTED_OUTPUT",
                title="When target output keys are specified, expected output must be a dictionary",
                detail=f"Got {type(expected_output).__name__}",
                category=UiPathEvaluationErrorCategory.USER,
            )
        try:
            return {k: resolve_output_path(expected_output, k) for k in keys}
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise UiPathEvaluationError(
                code="TARGET_OUTPUT_KEY_NOT_FOUND",
                title="One or more target output keys not found in expected output",
                detail=f"Error: {e}",
                category=UiPathEvaluationErrorCategory.USER,
            ) from e

    def _resolve_scalar_key_expected(self, expected_output: Any, key: str) -> Any:
        """Parse and resolve expected output for a single key."""
        if isinstance(expected_output, str):
            try:
                expected_output = json.loads(expected_output)
            except json.JSONDecodeError as e:
                raise UiPathEvaluationError(
                    code="INVALID_EXPECTED_OUTPUT",
                    title="When target output key is not '*', expected output must be a dictionary or a valid JSON string",
                    detail=f"Error: {e}",
                    category=UiPathEvaluationErrorCategory.USER,
                ) from e
        try:
            return resolve_output_path(expected_output, key)
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise UiPathEvaluationError(
                code="TARGET_OUTPUT_KEY_NOT_FOUND",
                title="Target output key not found in expected output",
                detail=f"Error: {e}",
                category=UiPathEvaluationErrorCategory.USER,
            ) from e

    def _get_expected_output(self, evaluation_criteria: T) -> Any:
        """Load the expected output from the evaluation criteria."""
        expected_output = self._get_full_expected_output(evaluation_criteria)
        key = self.evaluator_config.target_output_key
        if isinstance(key, list):
            expected_output = self._resolve_list_key_expected(expected_output, key)
        elif key != "*":
            expected_output = self._resolve_scalar_key_expected(expected_output, key)
        return self._tuples_to_lists(expected_output)

    @accepts_old_keyword
    async def validate_and_evaluate_criteria(
        self,
        workload_execution: "WorkloadExecution",
        evaluation_criteria: Any,
    ) -> "EvaluationResult":
        """Validate evaluation criteria and evaluate the workload execution.

        If line_by_line_evaluator is enabled, splits the output by delimiter
        and evaluates each line separately, then aggregates the scores.

        Args:
            workload_execution: The workload execution to evaluate
            evaluation_criteria: The evaluation criteria (dict or typed object)

        Returns:
            EvaluationResult with aggregated score if line-by-line, else single score
        """
        # Validate criteria first
        if evaluation_criteria is None:
            evaluation_criteria = self.evaluator_config.default_evaluation_criteria

        if evaluation_criteria is None:
            raise UiPathEvaluationError(
                code="MISSING_EVALUATION_CRITERIA",
                title="No evaluation criteria provided",
                detail="Evaluation criteria must be provided either in the request or as default in config",
                category=UiPathEvaluationErrorCategory.USER,
            )

        validated_criteria = self.validate_evaluation_criteria(evaluation_criteria)

        # Check if line-by-line evaluation is enabled
        if not self.evaluator_config.line_by_line_evaluator or isinstance(
            self.evaluator_config.target_output_key, list
        ):
            # Standard evaluation
            return await self.evaluate(workload_execution, validated_criteria)

        # Line-by-line evaluation
        return await self._evaluate_line_by_line(workload_execution, validated_criteria)

    def _split_output(self, output: Any, key: str) -> list[Any]:
        """Return the lines of an output.

        Null is one line and stays null. As text it would read "None" and match
        that word.
        """
        if output is None:
            return [None]
        return split_into_lines(
            boolean_to_text(output), self.evaluator_config.line_delimiter, key
        )

    async def _evaluate_line_by_line(
        self,
        workload_execution: "WorkloadExecution",
        evaluation_criteria: T,
    ) -> "EvaluationResult":
        """Evaluate output line by line and aggregate scores.

        Args:
            workload_execution: The workload execution to evaluate
            evaluation_criteria: Validated evaluation criteria

        Returns:
            NumericEvaluationResult with aggregated score
        """
        from .line_by_line_utils import build_line_by_line_result, evaluate_lines

        key_str = (
            self.evaluator_config.target_output_key
            if isinstance(self.evaluator_config.target_output_key, str)
            else "*"
        )

        actual_output = self._get_actual_output(workload_execution)
        expected_output = self._get_expected_output(evaluation_criteria)

        # An object or a list is split as text, so equal ones need one form.
        if not isinstance(actual_output, str) and not isinstance(expected_output, str):
            actual_output = _with_sorted_keys(with_plain_numbers(actual_output))
            expected_output = _with_sorted_keys(with_plain_numbers(expected_output))

        actual_lines = self._split_output(actual_output, key_str)
        expected_lines = self._split_output(expected_output, key_str)

        # As text, 10 and 10.0 are different lines, so a number is compared as one.
        if is_number(actual_output) or is_number(expected_output):
            actual_lines = [_line_to_number(line) for line in actual_lines]
            expected_lines = [_line_to_number(line) for line in expected_lines]

        original_agent_output = workload_execution.workload_output

        line_evaluator = self
        line_key = key_str
        if "." in key_str or "[" in key_str:
            # A line has no "a.b" path to follow, so it is read from one plain key.
            line_key = "line"
            line_evaluator = self.model_copy(
                update={
                    "evaluator_config": self.evaluator_config.model_copy(
                        update={"target_output_key": line_key}
                    )
                }
            )

        def create_line_criteria(expected_line: Any) -> Any:
            from .line_by_line_utils import wrap_line_in_structure

            line_expected_output = wrap_line_in_structure(expected_line, line_key)
            line_criteria_dict = evaluation_criteria.model_dump()
            if "expected_output" in line_criteria_dict:
                line_criteria_dict["expected_output"] = line_expected_output
            return type(evaluation_criteria).model_validate(line_criteria_dict)

        line_details, line_results = await evaluate_lines(
            actual_lines=actual_lines,
            expected_lines=expected_lines,
            target_output_key=line_key,
            workload_execution=workload_execution,
            evaluate_fn=line_evaluator.evaluate,
            create_line_criteria_fn=create_line_criteria,
        )

        workload_execution.workload_output = original_agent_output

        return build_line_by_line_result(
            line_details=line_details,
            line_results=line_results,
            actual_lines=actual_lines,
            expected_lines=expected_lines,
        )


# NOTE: This evaluator is only used in coded evaluators.
class OutputEvaluator(BaseOutputEvaluator[T_OutputCriteria, C, J]):
    """Abstract base class for all output evaluators.

    Generic Parameters:
        T_OutputCriteria: The output evaluation criteria type
        C: The output evaluator config type (bound to OutputEvaluatorConfig[T_OutputCriteria])
        J: The justification type
    """

    def _get_full_expected_output(self, evaluation_criteria: T_OutputCriteria) -> Any:
        """Get the full expected output from the evaluation criteria."""
        return evaluation_criteria.expected_output
