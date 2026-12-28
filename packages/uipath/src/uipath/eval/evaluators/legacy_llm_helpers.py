"""Helper functions for legacy LLM evaluators using function calling."""

import logging
import math
from collections.abc import Callable
from typing import Any, TypeVar

from uipath.platform.chat.llm_gateway import (
    ToolDefinition,
    ToolFunctionDefinition,
    ToolParametersDefinition,
    ToolPropertyDefinition,
)

from ..models.models import LLMResponse
from ._judge_retry import MAX_JUDGE_ATTEMPTS, RETRY_INSTRUCTION, recover_score

logger = logging.getLogger(__name__)

T = TypeVar("T")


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
        arguments = recover_score(tool_call.arguments)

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


async def ask_until_usable(
    llm: Any,
    request_data: dict[str, Any],
    read: Callable[[Any, str], T],
    retry_instruction: str,
) -> T:
    """Send a judge request, asking again when `read` raises ValueError for the answer."""
    model = request_data["model"]
    for attempt in range(1, MAX_JUDGE_ATTEMPTS + 1):
        response = await llm.chat_completions(**request_data)
        try:
            return read(response, model)
        except ValueError:
            if attempt == MAX_JUDGE_ATTEMPTS:
                raise
            logger.warning(
                f"Judge answer from {model} was unusable, asking again "
                f"({attempt} of {MAX_JUDGE_ATTEMPTS} calls used)"
            )
            if attempt == 1:
                request_data = {
                    **request_data,
                    "messages": [
                        *request_data["messages"],
                        {"role": "user", "content": retry_instruction},
                    ],
                }

    raise AssertionError("unreachable")


async def ask_judge(llm: Any, request_data: dict[str, Any]) -> LLMResponse:
    """Send a judge request, asking again when the answer is unusable.

    Args:
        llm: The LLM chat service
        request_data: The chat completion arguments, with the evaluation tool

    Returns:
        LLMResponse: Parsed response with score and justification

    Raises:
        ValueError: If no answer was usable
    """
    return await ask_until_usable(
        llm, request_data, extract_tool_call_response, RETRY_INSTRUCTION
    )
