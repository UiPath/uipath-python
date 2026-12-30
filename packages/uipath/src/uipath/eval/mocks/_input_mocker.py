"""LLM Input Mocker implementation."""

import json
import logging
from datetime import datetime
from typing import Any

from opentelemetry import trace

from uipath.core.tracing import traced
from uipath.platform import UiPath
from uipath.platform.chat import UiPathLlmChatService

from .._execution_context import eval_set_run_id_context
from ._file_inputs import FileInputs
from ._mock_context import cache_manager_context
from ._mocker import UiPathInputMockingError, format_exception_message
from ._simulation_model import (
    SIMULATION_TIMEOUT_SECONDS,
    simulation_completion_kwargs,
)
from ._structured_output import coerce_to_schema, generate_structured_output
from ._types import (
    InputMockingStrategy,
)

logger = logging.getLogger(__name__)


def _require_object(result: Any) -> dict[str, Any]:
    """Enforce that a simulated input is a JSON object.

    ``generate_llm_input`` feeds ``EvaluationItem.inputs``, which must be a
    dict. Without this guard a non-dict value would still be caught when the
    eval runtime re-validates the item, but that ``ValidationError`` would not
    say *why* the input was malformed. Failing here instead produces an
    actionable error that names the mocking step as the source and shows the
    value the model actually returned (SRE-655743).
    """
    if isinstance(result, dict):
        return result
    preview = repr(result)
    if len(preview) > 200:
        preview = preview[:200] + "..."
    raise UiPathInputMockingError(
        "Simulated input must be a JSON object matching the agent input schema, "
        f"but the model returned {type(result).__name__}: {preview}"
    )


def get_input_mocking_prompt(
    input_schema: str,
    input_generation_instructions: str,
    expected_behavior: str,
    expected_output: str,
) -> str:
    """Generate the LLM input mocking prompt."""
    current_datetime = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    return f"""You are simulating input for automated testing purposes of an Agent as part of a simulation run.
You will need to generate realistic input to a LLM agent which will call various tools to achieve a goal. This must be in the exact format of the INPUT_SCHEMA.
You may need to follow specific INPUT_GENERATION_INSTRUCTIONS. If no relevant instructions are provided pertaining to input generation, use the other provided information and your own judgement to generate input.
If the INPUT_GENERATION_INSTRUCTIONS are provided, you MUST follow them exactly. For example if the instructions say to generate a value for a field to be before a certain calendar date, you must generate a value that is before that date.

The current date and time is: {current_datetime}

#INPUT_SCHEMA: You MUST OUTPUT THIS EXACT JSON SCHEMA
{input_schema}
#END_INPUT_SCHEMA

#INPUT_GENERATION_INSTRUCTIONS
{input_generation_instructions}
#END_INPUT_GENERATION_INSTRUCTIONS

#EXPECTED_BEHAVIOR
{expected_behavior}
#END_EXPECTED_BEHAVIOR

#EXPECTED_OUTPUT
{expected_output}
#END_EXPECTED_OUTPUT

Based on the above information, provide a realistic input to the LLM agent. Your response should:
1. Match the expected input format according to the INPUT_SCHEMA exactly
2. Be consistent with the style and level of detail in the example inputs
3. Consider the context of the the agent being tested
4. Be realistic and representative of what a real user might say or ask

OUTPUT: ONLY the simulated agent input in the exact format of the INPUT_SCHEMA in valid JSON. Do not include any explanations, quotation marks, or markdown."""


@traced(name="Simulate Input")
async def generate_llm_input(
    mocking_strategy: InputMockingStrategy,
    input_schema: dict[str, Any],
    expected_behavior: str,
    expected_output: dict[str, Any],
) -> dict[str, Any]:
    """Generate synthetic input using an LLM based on the evaluation context."""
    # Set custom span attributes to match agents repo pattern
    current_span = trace.get_current_span()
    if current_span and current_span.is_recording():
        current_span.set_attribute("span_type", "simulatedInput")
        current_span.set_attribute("type", "simulatedInput")
        current_span.set_attribute("uipath.custom_instrumentation", True)

    files = FileInputs(input_schema)
    if needed := files.required(input_schema):
        names = ", ".join(f"'{name}'" for name in needed)
        raise UiPathInputMockingError(
            f"The input cannot be generated because it needs a file: {names}. "
            "Set the evaluation's input by hand and add the file."
        )
    input_schema = files.left_out()

    try:
        uipath = UiPath()
        llm = UiPathLlmChatService(
            uipath._config,
            uipath._execution_context,
            requesting_product="agentsplayground",
            requesting_feature="agents-evaluations",
            agenthub_config="agentsevals",
            action_id=eval_set_run_id_context.get(),
            timeout=SIMULATION_TIMEOUT_SECONDS,
        )
        cache_manager = cache_manager_context.get()

        # Ensure additionalProperties is set for strict mode compatibility
        if "additionalProperties" not in input_schema:
            input_schema["additionalProperties"] = False

        prompt_generation_args = {
            "input_schema": json.dumps(input_schema),
            "input_generation_instructions": mocking_strategy.prompt
            if mocking_strategy
            else "",
            "expected_behavior": expected_behavior or "",
            "expected_output": json.dumps(expected_output),
        }

        prompt = get_input_mocking_prompt(**prompt_generation_args)

        completion_kwargs = simulation_completion_kwargs(
            mocking_strategy.model if mocking_strategy else None
        )
        logger.info(
            f"Simulating input generation using model: {completion_kwargs['model']}"
        )

        if cache_manager is not None:
            cache_key_data = {
                "input_schema": input_schema,
                "completion_kwargs": completion_kwargs,
                "prompt_generation_args": prompt_generation_args,
            }

            cached_response = cache_manager.get(
                mocker_type="input_mocker",
                cache_key_data=cache_key_data,
                function_name="generate_llm_input",
            )

            if cached_response is not None:
                # Entries written before stringified objects were unwrapped may
                # hold a JSON string; coerce them the same way a fresh response
                # is, and re-cache the fixed value so the entry heals on flush.
                coerced = coerce_to_schema(cached_response, input_schema)
                if isinstance(coerced, dict):
                    if coerced is not cached_response:
                        cache_manager.set(
                            mocker_type="input_mocker",
                            cache_key_data=cache_key_data,
                            response=coerced,
                            function_name="generate_llm_input",
                        )
                    return coerced
                # A cached value that cannot become an object can never be
                # replayed. Regenerate instead of failing on every run; the
                # write below overwrites the stale entry.
                logger.warning(
                    "Ignoring cached simulated input of type %s: it is not a "
                    "JSON object. Regenerating and replacing the cache entry.",
                    type(cached_response).__name__,
                )

        result = _require_object(
            await generate_structured_output(
                llm,
                [{"role": "user", "content": prompt}],
                schema=input_schema,
                response_format_name="agent_input",
                description="Return the simulated agent input matching the required schema.",
                completion_kwargs=completion_kwargs,
            )
        )

        if cache_manager is not None:
            cache_manager.set(
                mocker_type="input_mocker",
                cache_key_data=cache_key_data,
                response=result,
                function_name="generate_llm_input",
            )

        return result
    except UiPathInputMockingError:
        raise
    except Exception as e:
        raise UiPathInputMockingError(
            f"Failed to generate input: {format_exception_message(e)}"
        ) from e
