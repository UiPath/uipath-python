"""The error an evaluation raises, with its code, title and detail."""

from enum import Enum
from typing import Any

from pydantic import BaseModel


class UiPathEvaluationErrorCategory(str, Enum):
    """Categories of evaluation errors."""

    SYSTEM = "System"
    USER = "User"
    UNKNOWN = "Unknown"


class UiPathEvaluationErrorContract(BaseModel):
    """Standard error contract used across the runtime."""

    code: str  # Human-readable code uniquely identifying this error type across the platform.
    # Format: <Component>.<PascalCaseErrorCode> (e.g. LangGraph.InvaliGraphReference)
    # Only use alphanumeric characters [A-Za-z0-9] and periods. No whitespace allowed.

    title: str  # Short, human-readable summary of the problem that should remain consistent
    # across occurrences.

    detail: (
        str  # Human-readable explanation specific to this occurrence of the problem.
    )
    # May include context, recommended actions, or technical details like call stacks
    # for technical users.

    category: UiPathEvaluationErrorCategory = UiPathEvaluationErrorCategory.UNKNOWN


class UiPathEvaluationError(Exception):
    """Base exception class for UiPath evaluation errors with structured error information."""

    def __init__(
        self,
        code: str,
        title: str,
        detail: str,
        category: UiPathEvaluationErrorCategory = UiPathEvaluationErrorCategory.UNKNOWN,
        prefix: str = "Python",
        include_traceback: bool = True,
    ):
        """Initialize the UiPathEvaluationError.

        ``detail`` is stored as given. ``include_traceback`` is kept for
        backward compatibility and has no effect: the traceback stays on the
        exception (``__traceback__``, ``__cause__``) for logging.
        """
        self.error_info = UiPathEvaluationErrorContract(
            code=f"{prefix}.{code}",
            title=title,
            detail=detail,
            category=category,
        )
        super().__init__(detail)

    @property
    def as_dict(self) -> dict[str, Any]:
        """Get the error information as a dictionary."""
        return self.error_info.model_dump()
