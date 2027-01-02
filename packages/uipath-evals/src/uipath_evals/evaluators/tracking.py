"""Timing of an evaluator, and its result when it raises."""

import functools
import logging
import time
from collections.abc import Callable
from typing import Any

from ..renamed_keyword import with_new_keyword
from ..results import ErrorEvaluationResult, EvaluationResult

# The name from before the move: applications set levels and filters on it.
logger = logging.getLogger("uipath.eval._helpers.helpers")


def track_evaluation_metrics(func: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator to track evaluation metrics and handle errors gracefully."""

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> EvaluationResult:
        start_time = time.time()
        kwargs = with_new_keyword(func, kwargs)
        try:
            result = await func(*args, **kwargs)
        except Exception as e:
            logger.warning("Evaluator raised an exception", exc_info=True)
            result = ErrorEvaluationResult.from_exception(
                e, evaluation_time=time.time() - start_time
            )
        end_time = time.time()
        execution_time = end_time - start_time

        result.evaluation_time = execution_time
        return result

    return wrapper
