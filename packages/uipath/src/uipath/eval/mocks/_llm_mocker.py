"""LLM mocker implementation."""

import json
import logging
from typing import Any, Callable

from opentelemetry.sdk.trace import ReadableSpan
from pydantic import BaseModel, TypeAdapter

from uipath.core.serialization import serialize_defaults
from uipath.core.tracing import traced
from uipath.platform import UiPath
from uipath.platform.chat import UiPathLlmChatService
from uipath.platform.chat._llm_gateway_service import _cleanup_schema

from .._execution_context import (
    eval_set_run_id_context,
    execution_id_context,
    span_collector_context,
)
from ._mock_context import (
    cache_manager_context,
    mocking_context,
)
from ._mocker import (
    Mocker,
    R,
    T,
    UiPathMockResponseGenerationError,
    UiPathNoMockFoundError,
    format_exception_message,
)
from ._simulation_model import (
    SIMULATION_TIMEOUT_SECONDS,
    simulation_completion_kwargs,
)
from ._structured_output import generate_structured_output
from ._types import (
    ExampleCall,
    LLMMockingStrategy,
    MockingContext,
)

PROMPT = """You are simulating a tool call for automated testing purposes of an Agent.
Your task is to provide a realistic response for the tool based on its schema, examples, and context.

SELECTED TOOL INFORMATION:
{toolInfo}

SELECTED TOOL SCHEMA:
{toolSchema}

SELECTED TOOL EXAMPLES:
{toolRunExamples}

CHOSEN TOOL INPUT:
{currentToolInput}

CURRENT AGENT RUN SO FAR:
{testRunHistory}

HERE IS SOME INFORMATION ABOUT THE AGENT: DO NOT USE THIS INFORMATION TO MAKE THE RESPONSE, BUT RATHER TO UNDERSTAND THE CONTEXT IN WHICH THE TOOL IS BEING USED.
{agentInfo}

TEST RUN PROCTOR INSTRUCTIONS:
You will need to simulate a real user's interaction with the tool.  This may require following some run specific instructions. If run instructions are provided, follow them exactly.
Here are the instructions for this run:
{testRunProctorInstructions}

Based on the above information, provide a realistic response for this tool call. Your response should:
1. Match the expected output format according to the tool schema
2. Be very consistent with how the tool has responded in previous examples. Do no omit fields or properties.
3. Always include the entire output regardless of token length.
3. Consider the context of the current test run and the agent being tested.  If the agent is acting on a property, make sure the output includes that property.

Respond ONLY with valid JSON that would be a realistic and complete tool response. Do not include any explanations or markdown.
"""

logger = logging.getLogger(__name__)


def pydantic_to_dict_safe(obj: Any) -> Any:
    """Serialize nested pydantic models to a dict."""
    if isinstance(obj, BaseModel):
        # Convert Pydantic model to dict recursively
        return obj.model_dump(mode="json")
    elif isinstance(obj, dict):
        # Recursively convert dict entries
        return {k: pydantic_to_dict_safe(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        # Recursively convert items in lists
        return [pydantic_to_dict_safe(item) for item in obj]
    return obj  # Return other types as is


# Bounds for the run history in a simulator prompt, in characters before the
# prompt is JSON-encoded (roughly 25K tokens of typical JSON tool output).
MAX_RUN_HISTORY_CHARS = 100_000
MAX_RUN_HISTORY_VALUE_CHARS = 10_000

# Spans whose input is the conversation so far (OpenInference and low-code runtime kinds).
_CONVERSATION_SPAN_KINDS = frozenset({"LLM", "CHAIN", "AGENT", "EMBEDDING", "RERANKER"})
_CONVERSATION_SPAN_TYPES = frozenset(
    {
        "agentRun",
        "agentDefinition",
        "completion",
        "llmCall",
        "llm_call",
        "chain_execution",
    }
)


# The SDK's own chat service spans (@traced on UiPathLlmChatService.chat_completions).
_SDK_LLM_SPAN_NAMES = frozenset({"LLM call"})


def _is_conversation_span(name: str, attributes: dict[str, Any]) -> bool:
    return (
        attributes.get("openinference.span.kind") in _CONVERSATION_SPAN_KINDS
        or attributes.get("span_type") in _CONVERSATION_SPAN_TYPES
        or (attributes.get("run_type") == "uipath" and name in _SDK_LLM_SPAN_NAMES)
    )


def _omitted_notice(omitted: int) -> str:
    return f"({omitted} earlier steps omitted to fit the size limit)\n"


def _truncate(value: str) -> str:
    if len(value) <= MAX_RUN_HISTORY_VALUE_CHARS:
        return value
    dropped = len(value) - MAX_RUN_HISTORY_VALUE_CHARS
    return f"{value[:MAX_RUN_HISTORY_VALUE_CHARS]}... [truncated {dropped} characters]"


class LLMMocker(Mocker):
    """LLM Based Mocker."""

    def __init__(self, context: MockingContext):
        """LLM Mocker constructor."""
        self.context = context
        assert isinstance(self.context.strategy, LLMMockingStrategy)

    @traced(name="__mocker__", recording=False)
    async def response(
        self,
        func: Callable[[T], R],
        params: dict[str, Any],
        invocation: tuple[tuple[Any, ...], dict[str, Any]],
    ) -> R:
        """Respond with mocked response generated by an LLM."""
        assert isinstance(self.context.strategy, LLMMockingStrategy)

        args, kwargs = invocation

        function_name = params.get("name") or func.__name__
        if function_name in [x.name for x in self.context.strategy.tools_to_simulate]:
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
            return_type: Any = func.__annotations__.get("return", None)
            if return_type is None:
                return_type = Any

            output_schema = params.get(
                "output_schema", TypeAdapter(return_type).json_schema()
            )

            cleaned_schema = _cleanup_schema(output_schema)
            try:
                # Safely pull examples from params.
                example_calls = params.get("example_calls", [])
                if not isinstance(example_calls, list):
                    example_calls = []
                example_calls = [
                    call for call in example_calls if isinstance(call, ExampleCall)
                ]

                test_run_history = "(empty)"
                ctx = mocking_context.get()
                span_collector = span_collector_context.get()
                execution_id = execution_id_context.get()
                if ctx and span_collector and execution_id:
                    spans = span_collector.get_spans(execution_id)
                    test_run_history = self.spans_to_llm_context(spans)

                prompt_input: dict[str, Any] = {
                    "toolRunExamples": example_calls,
                    "testRunHistory": test_run_history,
                    "toolInfo": {
                        "name": function_name,
                        "description": params.get("description"),
                        "arguments": params.get(
                            "arguments"
                        ),  # arguments could be passed into tool
                        "settings": params.get(
                            "settings"
                        ),  # settings could be passed into tool
                        "inputSchema": params.get("input_schema"),
                    },
                    "toolSchema": params.get("input_schema"),
                    "currentToolInput": {
                        "args": args,
                        "kwargs": kwargs,
                    },
                    "agentInfo": {  # This is incomplete
                        "agentName": self.context.name,
                        "actionName": self.context.name,  # Not sure if this is right?
                        "userInput": self.context.inputs,
                    },
                    "testRunProctorInstructions": self.context.strategy.prompt,
                }
                prompt_generation_args = {
                    k: json.dumps(pydantic_to_dict_safe(v), default=serialize_defaults)
                    for k, v in prompt_input.items()
                }
                completion_kwargs = simulation_completion_kwargs(
                    self.context.strategy.model
                )
                logger.info(
                    f"Simulating tool '{function_name}' using model: "
                    f"{completion_kwargs['model']}"
                )

                formatted_prompt = PROMPT.format(**prompt_generation_args)

                cache_key_data = {
                    "output_schema": cleaned_schema,
                    "completion_kwargs": completion_kwargs,
                    "prompt_generation_args": prompt_generation_args,
                }

                cache_manager = cache_manager_context.get()
                if cache_manager is not None:
                    cached_response = cache_manager.get(
                        mocker_type="llm_mocker",
                        cache_key_data=cache_key_data,
                        function_name=function_name,
                    )

                    if cached_response is not None:
                        return cached_response

                result = await generate_structured_output(
                    llm,
                    [{"role": "user", "content": formatted_prompt}],
                    schema=cleaned_schema,
                    response_format_name="OutputSchema",
                    description=(
                        "Return the simulated response for tool "
                        f"'{function_name}' matching the required schema."
                    ),
                    completion_kwargs=completion_kwargs,
                )

                if cache_manager is not None:
                    cache_manager.set(
                        mocker_type="llm_mocker",
                        cache_key_data=cache_key_data,
                        response=result,
                        function_name=function_name,
                    )

                return result
            except Exception as e:
                raise UiPathMockResponseGenerationError(
                    format_exception_message(e)
                ) from e
        else:
            raise UiPathNoMockFoundError(f"Method '{function_name}' is not simulated.")

    @staticmethod
    def spans_to_llm_context(spans: list[ReadableSpan]) -> str:
        """Convert spans to a run history string for the simulator prompt.

        Includes tool and function calls with their inputs and outputs. LLM,
        chain and agent-run spans are left out: their input is the whole message
        list, so each one would repeat the system prompt and every earlier turn.
        Values and the whole history are capped; the newest steps are kept.
        """
        entries = []
        for span in spans:
            attributes = dict(span.attributes) if span.attributes else {}

            input_value = attributes.get("input.value")
            output_value = attributes.get("output.value")
            telemetry_filter = attributes.get("telemetry.filter")

            if not input_value or output_value in (None, ""):
                continue
            if telemetry_filter == "drop":
                continue
            if _is_conversation_span(span.name, attributes):
                continue

            entries.append(
                f"Function: {span.name}\n"
                f"Input: {_truncate(str(input_value))}\n"
                f"Output: {_truncate(str(output_value))}\n"
            )

        if not entries:
            return "(empty)"

        history = "\n".join(entries)
        if len(history) <= MAX_RUN_HISTORY_CHARS:
            return history

        # Room for the notice (and the newline after it) when every step but one is dropped.
        budget = MAX_RUN_HISTORY_CHARS - len(_omitted_notice(len(entries))) - 1
        kept: list[str] = []
        size = -1  # n entries are joined by n - 1 newlines.
        for entry in reversed(entries):
            if size + len(entry) + 1 > budget:
                break
            kept.append(entry)
            size += len(entry) + 1
        kept.reverse()

        return "\n".join([_omitted_notice(len(entries) - len(kept)), *kept])
