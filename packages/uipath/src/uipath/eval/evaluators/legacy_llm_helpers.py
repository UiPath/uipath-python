"""Helper functions for legacy LLM evaluators using function calling."""

import logging
import math
from typing import Any

from pydantic import ValidationError

from uipath.platform.chat.llm_gateway import (
    ToolDefinition,
    ToolFunctionDefinition,
    ToolParametersDefinition,
    ToolPropertyDefinition,
)
from uipath.platform.errors import EnrichedException

from ..models.models import LLMResponse

logger = logging.getLogger(__name__)

# Tool schemas mark score/justification required, but providers such as
# Anthropic do not enforce `required` on tool arguments, so a judge model
# occasionally returns a complete submit_evaluation call without `score`.
MAX_EVALUATION_ATTEMPTS = 3
# The normalized gateway defaults to 4096. Give a truncated tool call
# one larger output window rather than sending the same capped request.
_DEFAULT_GATEWAY_MAX_TOKENS = 4096
_TRUNCATION_RETRY_MAX_TOKENS = 8000
_RETRY_INSTRUCTION = (
    "Call submit_evaluation with a numeric score (0-100) and a justification."
)
_FINISH_REASONS = (
    "stop",
    "tool_calls",
    "function_call",
    "length",
    "max_tokens",
    "end_turn",
    "tool_use",
    "content_filter",
)


class _MalformedEvaluationResponse(ValueError):
    def __init__(self, reason: str, argument_shape: str) -> None:
        super().__init__(reason)
        self.argument_shape = argument_shape


def _finish_reason(choice: Any) -> str:
    value = getattr(choice, "finish_reason", None)
    if value is None:
        return "missing"
    return next((reason for reason in _FINISH_REASONS if reason == value), "unknown")


def create_evaluation_tool() -> ToolDefinition:
    """Create the standard evaluation tool definition for function calling.

    Returns:
        ToolDefinition with submit_evaluation function for structured output
    """
    return ToolDefinition(
        type="function",
        function=ToolFunctionDefinition(
            name="submit_evaluation",
            description="Submit the evaluation score and justification for the agent output",
            parameters=ToolParametersDefinition(
                type="object",
                properties={
                    "justification": ToolPropertyDefinition(
                        type="string",
                        description="Clear analysis of the evaluation explaining the reasoning behind the score",
                    ),
                    "score": ToolPropertyDefinition(
                        type="number",
                        description="Numeric score between 0 and 100 representing the evaluation result",
                    ),
                },
                required=["justification", "score"],
            ),
        ),
    )


def extract_tool_call_response(response: Any, model: str) -> LLMResponse:
    """Parse a judge response without echoing any provider-supplied values."""
    choices = getattr(response, "choices", None)
    if not isinstance(choices, (list, tuple)) or not choices:
        raise _MalformedEvaluationResponse(
            "No choices in judge response", "unavailable"
        )

    message = getattr(choices[0], "message", None)
    tool_calls = getattr(message, "tool_calls", None)
    if not isinstance(tool_calls, (list, tuple)) or not tool_calls:
        raise _MalformedEvaluationResponse(
            "No tool calls in judge response", "unavailable"
        )

    arguments = getattr(tool_calls[0], "arguments", None)
    if not isinstance(arguments, dict):
        raise _MalformedEvaluationResponse(
            "Tool call arguments are not an object", "non_object"
        )
    if "score" not in arguments:
        raise _MalformedEvaluationResponse(
            "Missing 'score' in tool call arguments", "object"
        )
    value = arguments["score"]
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise _MalformedEvaluationResponse(
            "Non-numeric score in tool call arguments", "object"
        )
    try:
        # Preserve numeric strings accepted by older SDK versions.
        score = float(value)
    except (TypeError, ValueError, OverflowError):
        raise _MalformedEvaluationResponse(
            "Non-numeric score in tool call arguments", "object"
        ) from None
    if not math.isfinite(score) or not 0.0 <= score <= 100.0:
        raise _MalformedEvaluationResponse(
            "Invalid score: expected a finite number between 0 and 100", "object"
        )

    # Older SDKs stringified a supplied justification. Do not turn an
    # otherwise valid score into an error if the provider omits it.
    justification = str(arguments.get("justification", ""))
    return LLMResponse(score=score, justification=justification)


def _gateway_rejected_tool_arguments(error: ValidationError) -> bool:
    # The normalized SDK validates tool arguments as dictionaries before it
    # returns. Only that schema failure is a response error we can retry.
    failures = error.errors(
        include_input=False, include_context=False, include_url=False
    )
    return bool(failures) and all(
        len(location := detail["loc"]) == 6
        and location[0] == "choices"
        and location[2:4] == ("message", "tool_calls")
        and location[-1] == "arguments"
        for detail in failures
    )


async def request_evaluation(
    llm: Any,
    request_data: dict[str, Any],
    model: str,
) -> LLMResponse:
    """Retry recoverable malformed tool calls without exposing the response."""
    attempt_data = request_data
    truncation_retry_sent = False
    for attempt in range(1, MAX_EVALUATION_ATTEMPTS + 1):
        try:
            response = await llm.chat_completions(**attempt_data)
        except ValidationError as error:
            if not _gateway_rejected_tool_arguments(error):
                raise RuntimeError("Legacy judge response validation failed") from None
            reason = "Gateway rejected the judge tool argument object"
            argument_shape, finish_reason = "rejected_by_gateway", "unavailable"
        except EnrichedException as error:
            # Retain the numeric status, not the URL or response body.
            raise RuntimeError(
                f"Legacy judge request failed (HTTP {error.status_code})"
            ) from None
        except Exception:
            # The legacy error result displays exception text. Gateway failures
            # can embed response bodies, so don't re-export their exceptions.
            raise RuntimeError("Legacy judge request failed") from None
        else:
            try:
                return extract_tool_call_response(response, model)
            except _MalformedEvaluationResponse as error:
                reason, argument_shape = str(error), error.argument_shape
                choices = getattr(response, "choices", None)
                finish_reason = (
                    _finish_reason(choices[0])
                    if isinstance(choices, (list, tuple)) and choices
                    else "unavailable"
                )

        logger.warning(
            "Malformed legacy judge response: %s (attempt %d/%d, shape=%s, finish_reason=%s)",
            reason,
            attempt,
            MAX_EVALUATION_ATTEMPTS,
            argument_shape,
            finish_reason,
            extra={
                "judge_response_shape": argument_shape,
                "judge_finish_reason": finish_reason,
                "judge_attempt": attempt,
                "judge_max_attempts": MAX_EVALUATION_ATTEMPTS,
            },
        )
        # Normalization can reject malformed arguments before we see the
        # finish reason. That could be a terminal content filter, not truncation.
        if (
            attempt == MAX_EVALUATION_ATTEMPTS
            or finish_reason == "content_filter"
            or argument_shape == "rejected_by_gateway"
            or truncation_retry_sent
        ):
            break
        if finish_reason in ("length", "max_tokens"):
            if attempt_data.get("max_tokens", _DEFAULT_GATEWAY_MAX_TOKENS) >= (
                _TRUNCATION_RETRY_MAX_TOKENS
            ):
                break
            attempt_data = {**attempt_data, "max_tokens": _TRUNCATION_RETRY_MAX_TOKENS}
            truncation_retry_sent = True
        if attempt_data["messages"] is request_data["messages"]:
            attempt_data = {
                **attempt_data,
                "messages": [
                    *request_data["messages"],
                    {"role": "user", "content": _RETRY_INSTRUCTION},
                ],
            }

    raise ValueError(
        f"{reason} after {attempt} attempt(s) (finish_reason={finish_reason})"
    )
