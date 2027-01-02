"""The settings, the criteria and the justification of an evaluator."""

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from pydantic.alias_generators import to_camel


class BaseEvaluationCriteria(BaseModel):
    """Base class for all evaluation criteria."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
    pass


T = TypeVar("T", bound=BaseEvaluationCriteria)


class BaseEvaluatorConfig(BaseModel, Generic[T]):
    """Base class for all evaluator configurations.

    Generic over T (evaluation criteria type) to ensure type safety between
    the config's default_evaluation_criteria and the evaluator's expected criteria type.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    name: str = Field(description="The name of the evaluator")
    description: str = Field(default="", description="The description of the evaluator")
    default_evaluation_criteria: T | None = None


class BaseEvaluatorJustification(BaseModel):
    """Base class for all evaluator justifications.

    ``expected`` and ``actual`` hold JSON values (objects, arrays, numbers,
    booleans, null or strings). The output evaluators store the compared
    values as JSON; the tool-call evaluators still store ``str()`` text.
    """

    expected: JsonValue
    actual: JsonValue

    @classmethod
    def try_from(cls, details: object) -> "BaseEvaluatorJustification | None":
        """Coerce a free-form details payload into a justification, or return None.

        Accepts either an existing instance or a dict that ``model_validate`` can
        parse. Anything else (str, None, malformed dict) yields ``None``.
        """
        if isinstance(details, cls):
            return details
        if isinstance(details, dict):
            try:
                return cls.model_validate(details)
            except Exception:
                return None
        return None
