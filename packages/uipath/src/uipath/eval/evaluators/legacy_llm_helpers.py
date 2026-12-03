"""Helper functions for legacy LLM evaluators using function calling."""

import logging
import math
from typing import Any

from uipath.platform.chat.llm_gateway import (
    ToolDefinition,
    ToolFunctionDefinition,
    ToolParametersDefinition,
    ToolPropertyDefinition,
)

from ..models.models import LLMResponse

logger = logging.getLogger(__name__)

# Tool schemas mark score/justification required, but providers such as
# Anthropic do not enforce `required` on tool arguments, so a judge model
# occasionally returns a complete submit_evaluation call without `score`.
# The miss is intermittent, so a fresh attempt almost always succeeds.
MAX_EVALUATION_ATTEMPTS = 3
_ARGUMENTS_PREVIEW_CHARS = 500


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
    """Extract the evaluation response from the tool call.

    Args:
        response: The response from the LLM chat completions API
        model: The model name used for the request (for error logging)

    Returns:
        LLMResponse: Parsed response with score and justification

    Raises:
        ValueError: If the response format is invalid or missing required fields
    """
    try:
        if not response.choices or len(response.choices) == 0:
            error_msg = f"No choices in response from model {model}"
            logger.error(f"❌ {error_msg}")
            raise ValueError(error_msg)

        choice = response.choices[0]
        message = choice.message

        if not message.tool_calls or len(message.tool_calls) == 0:
            error_msg = f"No tool calls in response from model {model}"
            logger.error(f"❌ {error_msg}")
            logger.debug(f"Response: {response}")
            raise ValueError(error_msg)

        tool_call = message.tool_calls[0]
        arguments = tool_call.arguments

        if "score" not in arguments:
            error_msg = f"Missing 'score' in tool call arguments from model {model}"
            logger.error(f"❌ {error_msg}")
            logger.debug(f"Arguments: {arguments}")
            raise ValueError(error_msg)

        if "justification" not in arguments:
            error_msg = (
                f"Missing 'justification' in tool call arguments from model {model}"
            )
            logger.error(f"❌ {error_msg}")
            logger.debug(f"Arguments: {arguments}")
            raise ValueError(error_msg)

        try:
            score = float(arguments["score"])
        except (ValueError, TypeError) as e:
            error_msg = (
                f"Non-numeric score {arguments['score']!r} in tool call arguments "
                f"from model {model}: expected a number between 0 and 100"
            )
            logger.error(f"❌ {error_msg}")
            logger.debug(f"Arguments: {arguments}")
            raise ValueError(error_msg) from e

        justification = str(arguments["justification"])

        # Models occasionally emit corrupted numeric tool arguments despite the
        # 0-100 range stated in the tool schema (e.g. gemini-2.5-flash returning
        # 989898 or 950). Unvalidated, such a value poisons every run-level
        # aggregate downstream, so reject it and let the evaluation surface as
        # an error instead of recording a fabricated score.
        if not math.isfinite(score) or score < 0.0 or score > 100.0:
            error_msg = (
                f"Invalid score {score!r} in tool call arguments from model {model}: "
                f"expected a number between 0 and 100"
            )
            logger.error(f"❌ {error_msg}")
            raise ValueError(error_msg)

        logger.debug(
            f"✅ Extracted score: {score}, justification length: {len(justification)} chars"
        )

        return LLMResponse(score=score, justification=justification)

    except (KeyError, IndexError, AttributeError) as e:
        error_msg = f"Failed to extract tool call response from model {model}: {str(e)}"
        logger.error(f"❌ {error_msg}")
        logger.debug(f"Response: {response}")
        raise ValueError(error_msg) from e


def _tool_call_arguments_preview(response: Any) -> str:
    """Best-effort, truncated rendering of the first tool call's arguments."""
    try:
        arguments = response.choices[0].message.tool_calls[0].arguments
    except (AttributeError, IndexError, TypeError):
        return "<no tool call>"
    return repr(arguments)[:_ARGUMENTS_PREVIEW_CHARS]


async def request_evaluation(
    llm: Any,
    request_data: dict[str, Any],
    model: str,
    max_attempts: int = MAX_EVALUATION_ATTEMPTS,
) -> LLMResponse:
    """Call the judge model and parse its submit_evaluation tool call.

    A response whose tool call is malformed (no tool call, missing or
    non-numeric score, out-of-range score) is retried with a fresh request, up
    to ``max_attempts`` in total. Transport errors are not retried here; the
    LLM client owns those.

    Args:
        llm: Chat service exposing an async ``chat_completions(**request_data)``
        request_data: Keyword arguments for ``chat_completions``
        model: The model name (for error logging)
        max_attempts: Total number of judge calls allowed

    Returns:
        LLMResponse parsed from the first well-formed tool call

    Raises:
        ValueError: If every attempt returned a malformed tool call
    """
    last_error: ValueError | None = None
    for attempt in range(1, max_attempts + 1):
        response = await llm.chat_completions(**request_data)
        try:
            return extract_tool_call_response(response, model)
        except ValueError as e:
            last_error = e
            logger.warning(
                f"Malformed submit_evaluation response from model {model} "
                f"(attempt {attempt}/{max_attempts}): {e}. "
                f"Tool call arguments: {_tool_call_arguments_preview(response)}"
            )
    assert last_error is not None
    raise last_error
