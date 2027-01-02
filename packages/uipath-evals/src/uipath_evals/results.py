"""The result of an evaluator."""

from enum import IntEnum
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_serializer
from pydantic.alias_generators import to_camel
from pydantic_core import core_schema

from .errors import (
    UiPathEvaluationError,
    UiPathEvaluationErrorCategory,
    UiPathEvaluationErrorContract,
)


class ScoreType(IntEnum):
    """Types of evaluation scores."""

    BOOLEAN = 0
    NUMERICAL = 1
    ERROR = 2


EVALUATOR_FAILED_CODE = "Python.EVALUATOR_FAILED"


class BaseEvaluationResult(BaseModel):
    """Base class for evaluation results."""

    details: str | BaseModel | None = None
    # this is marked as optional, as it is populated inside the 'measure_execution_time' decorator
    evaluation_time: float | None = None


class BooleanEvaluationResult(BaseEvaluationResult):
    """Result of a boolean evaluation."""

    score: bool
    score_type: Literal[ScoreType.BOOLEAN] = ScoreType.BOOLEAN


class NumericEvaluationResult(BaseEvaluationResult):
    """Result of a numerical evaluation."""

    score: float
    score_type: Literal[ScoreType.NUMERICAL] = ScoreType.NUMERICAL


class ErrorEvaluationResult(BaseEvaluationResult):
    """Result of an evaluator that raised instead of returning a score.

    ``details`` keeps the legacy "Exception thrown by evaluator: ..." text;
    ``error_info`` carries the structured code, title and message.
    """

    score: float = 0.0
    score_type: Literal[ScoreType.ERROR] = ScoreType.ERROR
    error_info: UiPathEvaluationErrorContract | None = None

    @classmethod
    def from_exception(
        cls, exception: Exception, evaluation_time: float | None = None
    ) -> "ErrorEvaluationResult":
        """Build an error result that keeps the exception's error code."""
        if isinstance(exception, UiPathEvaluationError):
            error_info = exception.error_info.model_copy()
        else:
            error_info = UiPathEvaluationErrorContract(
                code=EVALUATOR_FAILED_CODE,
                title="The evaluator failed",
                detail=f"{type(exception).__name__}: {exception}",
                category=UiPathEvaluationErrorCategory.UNKNOWN,
            )
        return cls(
            details=f"Exception thrown by evaluator: {exception}",
            evaluation_time=evaluation_time,
            error_info=error_info,
        )


EvaluationResult = Annotated[
    Union[BooleanEvaluationResult, NumericEvaluationResult, ErrorEvaluationResult],
    Field(discriminator="score_type"),
]


class EvaluationResultDto(BaseModel):
    """Serializable evaluation result used for aggregation and transport."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    score: float
    details: str | dict[str, Any] | None = None
    evaluation_time: float | None = None
    # The class a classification evaluator should have found, on a failed result.
    missed_class: str | None = Field(default=None, exclude=True)

    @model_serializer(mode="wrap")
    def serialize_model(
        self,
        serializer: core_schema.SerializerFunctionWrapHandler,
        info: core_schema.SerializationInfo,
    ) -> Any:
        """Omit 'details' key from serialized output when it is None."""
        data = serializer(self)
        if self.details is None and isinstance(data, dict):
            data.pop("details", None)
        return data

    @classmethod
    def from_evaluation_result(
        cls, evaluation_result: EvaluationResult
    ) -> "EvaluationResultDto":
        """Convert an EvaluationResult to a serializable DTO."""
        score_type = evaluation_result.score_type
        score: float
        if score_type == ScoreType.BOOLEAN:
            score = 100 if evaluation_result.score else 0
        elif score_type == ScoreType.ERROR:
            score = 0
        else:
            score = evaluation_result.score

        # Convert BaseModel details to dict so Pydantic doesn't lose subclass fields
        if isinstance(evaluation_result.details, BaseModel):
            details: str | dict[str, Any] | None = (
                evaluation_result.details.model_dump()
            )
        else:
            details = evaluation_result.details

        return cls(
            score=score,
            details=details,
            evaluation_time=evaluation_result.evaluation_time,
        )
