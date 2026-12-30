"""UiPath LLM Gateway Services.

This module provides services for interacting with UiPath's LLM (Large Language Model) Gateway,
offering both OpenAI-compatible and normalized API interfaces for chat completions and embeddings.

The module includes:
- UiPathOpenAIService: OpenAI-compatible API for chat completions and embeddings
- UiPathLlmChatService: UiPath's normalized API with advanced features like tool calling
- ChatModels: Constants for available chat models
- EmbeddingModels: Constants for available embedding models

Classes:
    ChatModels: Container for supported chat model identifiers
    EmbeddingModels: Container for supported embedding model identifiers
    UiPathOpenAIService: Service using OpenAI-compatible API format
    UiPathLlmChatService: Service using UiPath's normalized API format
"""

import math
from typing import Any, Optional

from httpx import ReadTimeout, Timeout
from opentelemetry import trace
from pydantic import BaseModel
from tenacity import retry_if_exception, retry_if_result
from uipath.core.tracing import traced

from uipath.platform.constants import (
    HEADER_AGENTHUB_CONFIG,
    HEADER_LLMGATEWAY_TIMEOUT_SECONDS,
)

from ..common._base_service import BaseService
from ..common._config import UiPathApiConfig
from ..common._endpoints_manager import EndpointManager
from ..common._execution_context import UiPathExecutionContext
from ..common._models import Endpoint
from ..common.retry import is_retryable_response, is_retryable_unless_read_timeout
from ..errors import EnrichedException
from ._forced_tool_choice import with_tool_choice_fallback
from ._model_capabilities import (
    drop_rejected_temperature,
    rejects_reasoning_with_tools,
    remember_rejected_reasoning_with_tools,
    remember_rejected_temperature,
    should_skip_temperature,
    turn_off_rejected_reasoning,
)
from .llm_gateway import (
    ChatCompletion,
    SpecificToolChoice,
    TextEmbedding,
    ToolChoice,
    ToolDefinition,
)
from .llm_throttle import get_llm_semaphore
from .llm_trace_context import build_trace_context_headers

# Common constants
API_VERSION = "2024-10-21"  # Standard API version for OpenAI-compatible endpoints
NORMALIZED_API_VERSION = (
    "2024-08-01-preview"  # API version for UiPath's normalized endpoints
)

DEFAULT_REQUESTING_PRODUCT = "uipath-python-sdk"
DEFAULT_REQUESTING_FEATURE = "llm-call"

_LLM_GATEWAY_MAX_RETRY_AFTER_DELAY: float = 600.0

# Models that only accept function tools with a specific reasoning effort (keyed by
# lowercase model name). gpt-5.6-terra requires reasoning_effort "none" when tools
# are present; see SRE-636507 / SRE-639489.
TOOL_CALL_MODEL_REASONING_EFFORT = {"gpt-5.6-terra": "none"}

# Connecting keeps the client's default wait when a caller sets the response wait.
_CONNECT_TIMEOUT_SECONDS = 30.0

# Statuses that say the gateway, or a proxy in front of it, gave up waiting.
_TIMEOUT_STATUS_CODES: frozenset[int] = frozenset({408, 504, 524})


def _is_timeout_status(exception: BaseException) -> bool:
    return (
        isinstance(exception, EnrichedException)
        and exception.status_code in _TIMEOUT_STATUS_CODES
    )


def _is_retryable_unless_timed_out(exception: BaseException) -> bool:
    return not _is_timeout_status(exception) and is_retryable_unless_read_timeout(
        exception
    )


# The retries of ``BaseService.request_async``, minus the ones after a timeout,
# whether the client or the gateway stopped waiting: sending the request again
# makes the model write the same answer over, under the same wait.
_request_async_without_timeout_retry = BaseService.request_async.retry_with(  # type: ignore[attr-defined]
    retry=(
        retry_if_exception(_is_retryable_unless_timed_out)
        | retry_if_result(is_retryable_response)
    )
)


def _build_llm_headers(
    requesting_product: str = DEFAULT_REQUESTING_PRODUCT,
    requesting_feature: str = DEFAULT_REQUESTING_FEATURE,
    agenthub_config: Optional[str] = None,
    action_id: Optional[str] = None,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "X-UIPATH-STREAMING-ENABLED": "false",
        "X-UiPath-LlmGateway-RequestingProduct": requesting_product,
        "X-UiPath-LlmGateway-RequestingFeature": requesting_feature,
    }
    if agenthub_config:
        headers[HEADER_AGENTHUB_CONFIG] = agenthub_config
    if action_id:
        headers["X-UiPath-LlmGateway-ActionId"] = action_id
    return headers


class ChatModels(object):
    """Available chat models for LLM Gateway services.

    This class provides constants for the supported chat models that can be used
    with both UiPathOpenAIService and UiPathLlmChatService.
    """

    gpt_4 = "gpt-4"
    gpt_4_1106_Preview = "gpt-4-1106-Preview"
    gpt_4_32k = "gpt-4-32k"
    gpt_4_turbo_2024_04_09 = "gpt-4-turbo-2024-04-09"
    gpt_4_vision_preview = "gpt-4-vision-preview"
    gpt_4o_2024_05_13 = "gpt-4o-2024-05-13"
    gpt_4o_2024_08_06 = "gpt-4o-2024-08-06"
    gpt_4o_mini_2024_07_18 = "gpt-4o-mini-2024-07-18"
    gpt_4_1_mini_2025_04_14 = "gpt-4.1-mini-2025-04-14"
    o3_mini = "o3-mini-2025-01-31"


class EmbeddingModels(object):
    """Available embedding models for LLM Gateway services.

    This class provides constants for the supported embedding models that can be used
    with the embeddings functionality.
    """

    text_embedding_3_large = "text-embedding-3-large"
    text_embedding_ada_002 = "text-embedding-ada-002"


def _cleanup_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Clean up a JSON schema for use with LLM Gateway.

    This function converts a JSON schema to a format that's
    compatible with the LLM Gateway's JSON schema requirements by removing
    titles and other metadata that might cause validation issues.

    Args:
        schema (dict[str, Any]): an input JSON schema.

    Returns:
        dict: A cleaned JSON schema dictionary suitable for LLM Gateway response_format.

    Examples:
        ```python
        from pydantic import BaseModel

        class Country(BaseModel):
            name: str
            capital: str
            languages: list[str]

        schema = _cleanup_schema(Country.model_json_schema())
        # Returns a clean schema without titles and unnecessary metadata
        ```
    """

    def clean_type(type_def):
        """Clean property definitions by removing titles and cleaning nested items. Additionally, `additionalProperties` is ensured on all objects."""
        cleaned_type = {}
        for key, value in type_def.items():
            if key == "title" or key == "properties":
                continue
            else:
                cleaned_type[key] = value
        if type_def.get("type") == "object" and "additionalProperties" not in type_def:
            cleaned_type["additionalProperties"] = False

        if "properties" in type_def:
            properties = type_def.get("properties", {})
            for key, value in properties.items():
                properties[key] = clean_type(value)
            cleaned_type["properties"] = properties

        if type_def.get("type") == "object":
            cleaned_type["required"] = list(cleaned_type.get("properties", {}).keys())

        if "$defs" in type_def:
            cleaned_defs = {}
            for key, value in type_def["$defs"].items():
                cleaned_defs[key] = clean_type(value)
            cleaned_type["$defs"] = cleaned_defs
        return cleaned_type

    # Create clean schema
    clean_schema = clean_type(schema)
    return clean_schema


class UiPathOpenAIService(BaseService):
    """Service for calling UiPath's LLM Gateway using OpenAI-compatible API.

    This service provides access to Large Language Model capabilities through UiPath's
    LLM Gateway, including chat completions and text embeddings. It uses the OpenAI-compatible
    API format and is suitable for applications that need direct OpenAI API compatibility.
    """

    _max_retry_after_delay = _LLM_GATEWAY_MAX_RETRY_AFTER_DELAY

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        *,
        requesting_product: str = DEFAULT_REQUESTING_PRODUCT,
        requesting_feature: str = DEFAULT_REQUESTING_FEATURE,
        agenthub_config: Optional[str] = None,
        action_id: Optional[str] = None,
    ) -> None:
        super().__init__(config=config, execution_context=execution_context)
        self._agenthub_config = agenthub_config
        self._llm_headers = _build_llm_headers(
            requesting_product, requesting_feature, agenthub_config, action_id
        )

    @traced(name="llm_embeddings", run_type="uipath")
    async def embeddings(
        self,
        input: str,
        embedding_model: str = EmbeddingModels.text_embedding_ada_002,
        openai_api_version: str = API_VERSION,
    ):
        """Generate text embeddings using UiPath's LLM Gateway service.

        This method converts input text into dense vector representations that can be used
        for semantic search, similarity calculations, and other NLP tasks.

        Args:
            input (str): The input text to embed. Can be a single sentence, paragraph,
                or document that you want to convert to embeddings.
            embedding_model (str, optional): The embedding model to use.
                Defaults to EmbeddingModels.text_embedding_ada_002.
                Available models are defined in the EmbeddingModels class.
            openai_api_version (str, optional): The OpenAI API version to use.
                Defaults to API_VERSION.

        Returns:
            TextEmbedding: The embedding response containing the vector representation
                of the input text along with metadata.

        Examples:
            ```python
            # Basic embedding
            embedding = await service.embeddings("Hello, world!")

            # Using a specific model
            embedding = await service.embeddings(
                "This is a longer text to embed",
                embedding_model=EmbeddingModels.text_embedding_3_large
            )
            ```
        """
        endpoint = EndpointManager.get_embeddings_endpoint().format(
            model=embedding_model, api_version=openai_api_version
        )
        endpoint = Endpoint("/" + endpoint)

        async with get_llm_semaphore():
            response = await self.request_async(
                "POST",
                endpoint,
                json={"input": input},
                params={"api-version": API_VERSION},
                headers={**self._llm_headers, **build_trace_context_headers()},
            )

        return TextEmbedding.model_validate(response.json())

    @traced(name="LLM call", run_type="uipath")
    async def chat_completions(
        self,
        messages: list[dict[str, str]],
        model: str = ChatModels.gpt_4_1_mini_2025_04_14,
        max_tokens: int = 4096,
        temperature: float = 0,
        response_format: dict[str, Any] | type[BaseModel] | None = None,
        api_version: str = API_VERSION,
    ):
        """Generate chat completions using UiPath's LLM Gateway service.

        This method provides conversational AI capabilities by sending a series of messages
        to a language model and receiving a generated response. It supports multi-turn
        conversations and various OpenAI-compatible models.

        Args:
            messages (List[Dict[str, str]]): List of message dictionaries with 'role' and 'content' keys.
                The supported roles are 'system', 'user', and 'assistant'. System messages set
                the behavior/context, user messages are from the human, and assistant messages
                are from the AI.
            model (str, optional): The model to use for chat completion.
                Defaults to ChatModels.gpt_4_1_mini_2025_04_14.
                Available models are defined in the ChatModels class.
            max_tokens (int, optional): Maximum number of tokens to generate in the response.
                Defaults to 4096. Higher values allow longer responses.
            temperature (float, optional): Temperature for sampling, between 0 and 1.
                Lower values (closer to 0) make output more deterministic and focused,
                higher values make it more creative and random. Defaults to 0.
            response_format (Optional[Union[Dict[str, Any], type[BaseModel]]], optional):
                An object specifying the format that the model must output. Can be either:
                - A dictionary with response format configuration (traditional format)
                - A Pydantic BaseModel class (automatically converted to JSON schema)
                Used to enable JSON mode or other structured outputs. Defaults to None.
            api_version (str, optional): The API version to use. Defaults to API_VERSION.

        Returns:
            ChatCompletion: The chat completion response containing the generated message,
                usage statistics, and other metadata.

        Examples:
            ```python
            # Simple conversation
            messages = [
                {"role": "system", "content": "You are a helpful Python programming assistant."},
                {"role": "user", "content": "How do I read a file in Python?"}
            ]
            response = await service.chat_completions(messages)

            # Multi-turn conversation with more tokens
            messages = [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "What is machine learning?"},
                {"role": "assistant", "content": "Machine learning is a subset of AI..."},
                {"role": "user", "content": "Can you give me a practical example?"}
            ]
            response = await service.chat_completions(
                messages,
                max_tokens=200,
                temperature=0.3
            )

            # Using Pydantic model for structured response
            from pydantic import BaseModel

            class Country(BaseModel):
                name: str
                capital: str
                languages: list[str]

            response = await service.chat_completions(
                messages=[
                    {"role": "system", "content": "You are a helpful assistant. Respond with structured JSON."},
                    {"role": "user", "content": "Tell me about Canada."}
                ],
                response_format=Country,  # Pass BaseModel directly
                max_tokens=1000
            )
            ```

        Note:
            The conversation history can be included to provide context to the model.
            Each message should have both 'role' and 'content' keys.
            When using a Pydantic BaseModel as response_format, it will be automatically
            converted to the appropriate JSON schema format for the LLM Gateway.
        """
        span = trace.get_current_span()
        span.set_attribute("model", model)
        span.set_attribute("uipath.custom_instrumentation", True)

        endpoint = EndpointManager.get_passthrough_endpoint().format(
            model=model, api_version=api_version
        )
        endpoint = Endpoint("/" + endpoint)

        is_reasoning_model = model.lower().startswith(("o1", "o3", "o4"))

        # Reasoning models (o1, o3, o4) don't support temperature; newer models
        # reject it too, which only discovery knows about.
        skip_temperature = is_reasoning_model or await should_skip_temperature(
            self, model, self._agenthub_config
        )

        request_body: dict[str, Any] = {
            "messages": messages,
            "max_tokens": max_tokens,
        }

        if not skip_temperature:
            request_body["temperature"] = temperature

        # Handle response_format - convert BaseModel to schema if needed
        if response_format:
            if isinstance(response_format, type) and issubclass(
                response_format, BaseModel
            ):
                # Convert Pydantic model to JSON schema format
                cleaned_schema = _cleanup_schema(response_format.model_json_schema())
                request_body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": response_format.__name__.lower(),
                        "strict": True,
                        "schema": cleaned_schema,
                    },
                }
            else:
                # Use provided dictionary format directly
                request_body["response_format"] = response_format

        dropped_temperature = False
        async with get_llm_semaphore():
            while True:
                try:
                    response = await self.request_async(
                        "POST",
                        endpoint,
                        json=request_body,
                        params={"api-version": API_VERSION},
                        headers={**self._llm_headers, **build_trace_context_headers()},
                    )
                    break
                except EnrichedException as e:
                    if not drop_rejected_temperature(e, model, request_body):
                        raise
                    dropped_temperature = True

        if dropped_temperature:
            remember_rejected_temperature(self, model, self._agenthub_config)

        return ChatCompletion.model_validate(response.json())


class UiPathLlmChatService(BaseService):
    """Service for calling UiPath's normalized LLM Gateway API.

    This service provides access to Large Language Model capabilities through UiPath's
    normalized LLM Gateway API. Unlike the OpenAI-compatible service, this service uses
    UiPath's standardized API format and supports advanced features like tool calling,
    function calling, and more sophisticated conversation control.

    The normalized API provides a consistent interface across different underlying model
    providers and includes enhanced features for enterprise use cases.
    """

    _max_retry_after_delay = _LLM_GATEWAY_MAX_RETRY_AFTER_DELAY

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        *,
        requesting_product: str = DEFAULT_REQUESTING_PRODUCT,
        requesting_feature: str = DEFAULT_REQUESTING_FEATURE,
        agenthub_config: Optional[str] = None,
        action_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        """Create the service.

        Args:
            config: The API configuration.
            execution_context: The execution context.
            requesting_product: Sent as the LLM Gateway requesting product.
            requesting_feature: Sent as the LLM Gateway requesting feature.
            agenthub_config: Sent as the AgentHub config header, when set.
            action_id: Sent as the LLM Gateway action id, when set.
            timeout: Seconds a chat completion waits for the model's answer.
                The gateway is told the same wait, and a call that times out
                waiting, here or at the gateway (408, 504, 524), is not sent
                again and raises ``httpx.ReadTimeout``: a resend has the model
                write the same answer over. Connect failures and the other
                retryable statuses are still retried. ``None``
                keeps the client's default wait (30 s) and its retries.
        """
        super().__init__(config=config, execution_context=execution_context)
        if timeout is not None and timeout <= 0:
            raise ValueError(f"timeout must be positive, got {timeout}")
        self._agenthub_config = agenthub_config
        self._timeout = timeout
        self._llm_headers = _build_llm_headers(
            requesting_product, requesting_feature, agenthub_config, action_id
        )

    @traced(name="LLM call", run_type="uipath")
    @with_tool_choice_fallback
    async def chat_completions(
        self,
        messages: list[dict[str, str]] | list[tuple[str, str]],
        model: str = ChatModels.gpt_4_1_mini_2025_04_14,
        max_tokens: int = 4096,
        temperature: float = 0,
        n: int = 1,
        frequency_penalty: float | None = None,
        presence_penalty: float | None = None,
        top_p: float | None = 1,
        top_k: int | None = None,
        tools: list[ToolDefinition | dict[str, Any]] | None = None,
        tool_choice: ToolChoice | None = None,
        response_format: dict[str, Any] | type[BaseModel] | None = None,
        api_version: str = NORMALIZED_API_VERSION,
    ):
        """Generate chat completions using UiPath's normalized LLM Gateway API.

        This method provides advanced conversational AI capabilities with support for
        tool calling, function calling, and sophisticated conversation control parameters.
        It uses UiPath's normalized API format for consistent behavior across different
        model providers.

        Args:
            messages (List[Dict[str, str]]): List of message dictionaries with 'role' and 'content' keys.
                The supported roles are 'system', 'user', and 'assistant'. System messages set
                the behavior/context, user messages are from the human, and assistant messages
                are from the AI.
            model (str, optional): The model to use for chat completion.
                Defaults to ChatModels.gpt_4_1_mini_2025_04_14.
                Available models are defined in the ChatModels class.
            max_tokens (int, optional): Maximum number of tokens to generate in the response.
                Defaults to 4096. Higher values allow longer responses.
            temperature (float, optional): Temperature for sampling, between 0 and 1.
                Lower values (closer to 0) make output more deterministic and focused,
                higher values make it more creative and random. Defaults to 0.
            n (int, optional): Number of chat completion choices to generate for each input.
                Defaults to 1. Higher values generate multiple alternative responses.
            frequency_penalty (float, optional): Penalty for token frequency between -2.0 and 2.0.
                Positive values reduce repetition of frequent tokens. Left out unless set.
            presence_penalty (float, optional): Penalty for token presence between -2.0 and 2.0.
                Positive values encourage discussion of new topics. Left out unless set.
            top_p (float, optional): Nucleus sampling parameter between 0 and 1.
                Controls diversity by considering only the top p probability mass. Defaults to 1.
            top_k (int, optional): Nucleus sampling parameter.
                Controls diversity by considering only the top k most probable tokens. Defaults to None.
            tools (Optional[List[ToolDefinition | dict]], optional): List of tool definitions
                that the model can call. Tools enable the model to perform actions or retrieve
                information beyond text generation. A tool given as a dict must already be in
                UiPath wire format and is forwarded unchanged, which allows arbitrary nested
                JSON schemas in its parameters. Defaults to None.
            tool_choice (Optional[ToolChoice], optional): Controls which tools the model can call.
                Can be "auto" (model decides), "none" (no tools), or a specific tool choice.
                A model that rejects a forced choice is told to call the tool instead, and
                ToolCallMissingError is raised when it still does not. Defaults to None.
            response_format (Optional[Union[Dict[str, Any], type[BaseModel]]], optional):
                An object specifying the format that the model must output. Can be either:
                - A dictionary with response format configuration (traditional format)
                - A Pydantic BaseModel class (automatically converted to JSON schema)
                Used to enable JSON mode or other structured outputs. Defaults to None.
            api_version (str, optional): The normalized API version to use.
                Defaults to NORMALIZED_API_VERSION.

        Returns:
            ChatCompletion: The chat completion response containing the generated message(s),
                tool calls (if any), usage statistics, and other metadata.

        Examples:
            ```python
            # Basic conversation
            messages = [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "What is the weather like today?"}
            ]
            response = await service.chat_completions(messages)

            # Conversation with tool calling
            tools = [
                ToolDefinition(
                    function=FunctionDefinition(
                        name="get_weather",
                        description="Get current weather for a location",
                        parameters=ParametersDefinition(
                            type="object",
                            properties={
                                "location": PropertyDefinition(
                                    type="string",
                                    description="City name"
                                )
                            },
                            required=["location"]
                        )
                    )
                )
            ]
            response = await service.chat_completions(
                messages,
                tools=tools,
                tool_choice="auto",
                max_tokens=500
            )

            # Advanced parameters for creative writing
            response = await service.chat_completions(
                messages,
                temperature=0.8,
                top_p=0.9,
                frequency_penalty=0.3,
                presence_penalty=0.2,
                n=3  # Generate 3 alternative responses
            )

            # Using Pydantic model for structured response
            from pydantic import BaseModel

            class Country(BaseModel):
                name: str
                capital: str
                languages: list[str]

            response = await service.chat_completions(
                messages=[
                    {"role": "system", "content": "You are a helpful assistant. Respond with structured JSON."},
                    {"role": "user", "content": "Tell me about Canada."}
                ],
                response_format=Country,  # Pass BaseModel directly
                max_tokens=1000
            )
            )
            ```

        Note:
            This service uses UiPath's normalized API format which provides consistent
            behavior across different underlying model providers and enhanced enterprise features.
        """
        span = trace.get_current_span()
        span.set_attribute("model", model)
        span.set_attribute("uipath.custom_instrumentation", True)

        converted_messages = []

        for message in messages:
            if isinstance(message, tuple) and len(message) == 2:
                role, content = message
                converted_messages.append({"role": role, "content": content})
            elif isinstance(message, dict):
                converted_messages.append(message)
            else:
                raise ValueError(
                    f"Invalid message format: {message}. Expected tuple (role, content) or dict with 'role' and 'content' keys."
                )

        endpoint = EndpointManager.get_normalized_endpoint().format(
            model=model, api_version=api_version
        )
        endpoint = Endpoint("/" + endpoint)

        # Build request body - some models don't support certain parameters
        model_lower = model.lower()
        is_claude_model = "claude" in model_lower
        is_reasoning_model = model_lower.startswith(("o1", "o3", "o4"))

        # Reasoning models (o1, o3, o4) don't support temperature; newer models
        # reject it too, which only discovery knows about.
        skip_temperature = is_reasoning_model or await should_skip_temperature(
            self, model, self._agenthub_config
        )

        request_body: dict[str, Any] = {
            "messages": converted_messages,
            "max_tokens": max_tokens,
        }

        if not skip_temperature:
            request_body["temperature"] = temperature

        # Only add OpenAI-specific parameters for non-Claude and non-reasoning models
        if not is_claude_model and not is_reasoning_model:
            request_body["n"] = n
            # Some customer gateways reject these two even at 0, so they are sent
            # only when the caller sets them. An explicit 0 is kept, because a few
            # models have another default.
            if frequency_penalty is not None:
                request_body["frequency_penalty"] = frequency_penalty
            if presence_penalty is not None:
                request_body["presence_penalty"] = presence_penalty
            if top_p is not None:
                request_body["top_p"] = top_p

        if top_k is not None:
            request_body["top_k"] = top_k

        # Handle response_format - convert BaseModel to schema if needed
        if response_format:
            if isinstance(response_format, type) and issubclass(
                response_format, BaseModel
            ):
                # Convert Pydantic model to JSON schema format
                cleaned_schema = _cleanup_schema(response_format.model_json_schema())
                request_body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": response_format.__name__.lower(),
                        "strict": True,
                        "schema": cleaned_schema,
                    },
                }
            else:
                # Use provided dictionary format directly
                request_body["response_format"] = response_format

        # Add tools if provided. A tool already in UiPath wire format (a dict) is
        # passed through unchanged so callers can supply an arbitrary JSON schema
        # for the parameters; ToolDefinition objects are converted as before.
        if tools:
            request_body["tools"] = [
                tool
                if isinstance(tool, dict)
                else self._convert_tool_to_uipath_format(tool)
                for tool in tools
            ]

        # Handle tool_choice
        if tool_choice:
            if isinstance(tool_choice, str):
                request_body["tool_choice"] = tool_choice
            elif isinstance(tool_choice, SpecificToolChoice):
                request_body["tool_choice"] = {"type": "tool", "name": tool_choice.name}
            else:
                request_body["tool_choice"] = tool_choice.model_dump()

        # gpt-5.6 (terra) rejects function tools combined with any reasoning effort
        # other than "none" ("Function tools with reasoning_effort are not supported
        # for gpt-5.6-terra ... set reasoning_effort to 'none'"); with reasoning left
        # on it can also return a reasoning/tool-call choice without message.role or
        # finish_reason, which fails ChatCompletion validation. Force "none" for
        # tool-bearing requests; tool-less requests keep the default behavior.
        if (
            request_body.get("tools")
            and model_lower in TOOL_CALL_MODEL_REASONING_EFFORT
        ):
            request_body["reasoning_effort"] = TOOL_CALL_MODEL_REASONING_EFFORT[
                model_lower
            ]
        elif request_body.get("tools") and rejects_reasoning_with_tools(
            self, model, self._agenthub_config
        ):
            request_body["reasoning_effort"] = "none"

        headers = {
            **self._llm_headers,
            **build_trace_context_headers(),
            "X-UiPath-LlmGateway-NormalizedApi-ModelName": model,
            "X-UiPath-LLMGateway-AllowFull4xxResponse": "true",
        }

        # Log the complete request for debugging
        import json as json_module
        import logging

        logger = logging.getLogger(__name__)

        logger.info("=" * 80)
        logger.info("📤 LLM Gateway Normalized API Request")
        logger.info("=" * 80)
        logger.info(f"Model: {model}")
        logger.info(f"Endpoint: {endpoint}")
        logger.info(f"API Version: {NORMALIZED_API_VERSION}")
        logger.info(f"Is Claude Model: {is_claude_model}")
        logger.info("-" * 80)
        logger.info("Headers:")
        for key, value in headers.items():
            logger.info(f"  {key}: {value}")
        logger.info("-" * 80)
        logger.info("Request Body:")
        # Create a copy for logging with tools truncated for readability
        log_body: dict[str, Any] = request_body.copy()
        tools_list = log_body.get("tools")
        if tools_list and isinstance(tools_list, list):
            log_body["tools"] = f"[{len(tools_list)} tool(s)]"
        messages_list = log_body.get("messages")
        if messages_list and isinstance(messages_list, list):
            log_body["messages"] = [
                {
                    **msg,
                    "content": msg["content"][:100] + "..."
                    if len(msg.get("content", "")) > 100
                    else msg["content"],
                }
                for msg in messages_list
            ]
        logger.info(json_module.dumps(log_body, indent=2))
        logger.info("=" * 80)

        # Sent from here rather than a helper: the user agent names the method
        # that calls request_async.
        dropped_temperature = False
        turned_off_reasoning = False
        async with get_llm_semaphore():
            # Loops at most three times: a model that rejects temperature, or tools
            # with reasoning on, gets the request again without it.
            while True:
                try:
                    if self._timeout is None:
                        response = await self.request_async(
                            "POST",
                            endpoint,
                            json=request_body,
                            params={"api-version": NORMALIZED_API_VERSION},
                            headers=headers,
                        )
                    else:
                        headers[HEADER_LLMGATEWAY_TIMEOUT_SECONDS] = str(
                            math.ceil(self._timeout)
                        )
                        try:
                            response = await _request_async_without_timeout_retry(
                                self,
                                "POST",
                                endpoint,
                                json=request_body,
                                params={"api-version": NORMALIZED_API_VERSION},
                                headers=headers,
                                timeout=Timeout(
                                    _CONNECT_TIMEOUT_SECONDS, read=self._timeout
                                ),
                            )
                        except ReadTimeout as e:
                            # httpx's own message is often empty: say what timed out,
                            # and keep the type so existing handlers still catch it.
                            raise ReadTimeout(
                                f"LLM Gateway did not answer within {self._timeout:g} s "
                                f"(model {model})",
                                request=e.request,
                            ) from e
                        except EnrichedException as e:
                            if not _is_timeout_status(e):
                                raise
                            # The gateway can stop waiting first: it caps the wait it
                            # is told. Raise what a client timeout raises.
                            raise ReadTimeout(
                                f"LLM Gateway timed out waiting for the model "
                                f"(status {e.status_code}, model {model})"
                            ) from e
                    break
                except EnrichedException as e:
                    if drop_rejected_temperature(e, model, request_body):
                        dropped_temperature = True
                    elif turn_off_rejected_reasoning(e, model, request_body):
                        turned_off_reasoning = True
                    else:
                        raise

        if dropped_temperature:
            remember_rejected_temperature(self, model, self._agenthub_config)
        if turned_off_reasoning:
            remember_rejected_reasoning_with_tools(self, model, self._agenthub_config)

        logger.info(f"✅ Response received with status: {response.status_code}")
        return ChatCompletion.model_validate(response.json())

    def _convert_tool_to_uipath_format(self, tool: ToolDefinition) -> dict[str, Any]:
        """Convert an OpenAI-style tool definition to UiPath API format.

        This internal method transforms tool definitions from the standard OpenAI format
        to the format expected by UiPath's normalized LLM Gateway API.

        Args:
            tool (ToolDefinition): The tool definition in OpenAI format containing
                function name, description, and parameter schema.

        Returns:
            Dict[str, Any]: The tool definition converted to UiPath API format
                with the appropriate structure and field mappings.
        """
        parameters = {
            "type": tool.function.parameters.type,
            "properties": {
                name: {
                    "type": prop.type,
                    **({"description": prop.description} if prop.description else {}),
                    **({"enum": prop.enum} if prop.enum else {}),
                }
                for name, prop in tool.function.parameters.properties.items()
            },
        }

        if tool.function.parameters.required:
            parameters["required"] = tool.function.parameters.required

        return {
            "name": tool.function.name,
            "description": tool.function.description,
            "parameters": parameters,
        }
