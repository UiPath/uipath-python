"""Temperature is dropped for models that reject it, per LLM Gateway discovery.

Regression coverage for Sonnet 5 evals: the judge sent `temperature` on every
normalized chat completion, and the gateway answered 400 "`temperature` is
deprecated for this model."
"""

from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.chat import UiPathLlmChatService, UiPathOpenAIService
from uipath.platform.chat._model_capabilities import _reset_cache
from uipath.platform.errors import EnrichedException

SKIP_TEMPERATURE_MODEL = "anthropic.claude-sonnet-5"

SKIP_TEMPERATURE_DISCOVERY = [
    {
        "modelName": SKIP_TEMPERATURE_MODEL,
        "modelDetails": {"shouldSkipTemperature": True},
    }
]


def _discovery_response(models: list[dict[str, Any]]) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = models
    return response


def _completion_response(model: str) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1234567890,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Hello"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    return response


def _responder(discovery: list[dict[str, Any]] | Exception, model: str = "test-model"):
    """Answer by endpoint, so assertions don't depend on call ordering."""

    async def respond(_method, endpoint, **_kwargs):
        if "discovery" in str(endpoint):
            if isinstance(discovery, Exception):
                raise discovery
            return _discovery_response(discovery)
        return _completion_response(model)

    return respond


def _is_discovery(call) -> bool:
    return "discovery" in str(call.args[1])


def _discovery_calls(mock_request: MagicMock) -> list[Any]:
    return [c for c in mock_request.call_args_list if _is_discovery(c)]


def _completion_body(mock_request: MagicMock) -> dict[str, Any]:
    completions = [c for c in mock_request.call_args_list if not _is_discovery(c)]
    assert completions, "no chat completion request was sent"
    return completions[-1][1]["json"]


class TestSkipTemperatureFromDiscovery:
    @pytest.fixture(autouse=True)
    def clear_discovery_cache(self):
        # The cache is process-wide; keep it from leaking in either direction.
        _reset_cache()
        yield
        _reset_cache()

    @pytest.fixture
    def config(self):
        return UiPathApiConfig(base_url="https://example.com", secret="test_secret")

    @pytest.fixture
    def execution_context(self):
        return UiPathExecutionContext()

    @pytest.fixture
    def llm_service(self, config, execution_context):
        return UiPathLlmChatService(config=config, execution_context=execution_context)

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_omits_temperature_when_discovery_sets_flag(
        self, mock_request, llm_service
    ):
        mock_request.side_effect = _responder(
            SKIP_TEMPERATURE_DISCOVERY, SKIP_TEMPERATURE_MODEL
        )

        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}],
            model=SKIP_TEMPERATURE_MODEL,
            temperature=0,
        )

        assert "temperature" not in _completion_body(mock_request)

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_keeps_temperature_when_flag_absent(self, mock_request, llm_service):
        mock_request.side_effect = _responder(
            [
                {
                    "modelName": "gpt-4o-2024-11-20",
                    "modelDetails": {"maxOutputTokens": 4096},
                }
            ],
            "gpt-4o-2024-11-20",
        )

        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}],
            model="gpt-4o-2024-11-20",
            temperature=0.3,
        )

        assert _completion_body(mock_request)["temperature"] == 0.3

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_keeps_temperature_for_model_missing_from_discovery(
        self, mock_request, llm_service
    ):
        mock_request.side_effect = _responder(
            SKIP_TEMPERATURE_DISCOVERY, "some-other-model"
        )

        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}],
            model="some-other-model",
            temperature=0,
        )

        assert _completion_body(mock_request)["temperature"] == 0

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_keeps_temperature_when_discovery_unavailable(
        self, mock_request, llm_service
    ):
        """Discovery being down must not fail or silently alter the LLM call."""
        mock_request.side_effect = _responder(
            RuntimeError("discovery unreachable"), SKIP_TEMPERATURE_MODEL
        )

        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}],
            model=SKIP_TEMPERATURE_MODEL,
            temperature=0,
        )

        assert _completion_body(mock_request)["temperature"] == 0

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_discovery_fetched_once_for_repeated_calls(
        self, mock_request, llm_service
    ):
        mock_request.side_effect = _responder(
            SKIP_TEMPERATURE_DISCOVERY, SKIP_TEMPERATURE_MODEL
        )

        for _ in range(2):
            await llm_service.chat_completions(
                messages=[{"role": "user", "content": "Hello"}],
                model=SKIP_TEMPERATURE_MODEL,
                temperature=0,
            )

        assert len(_discovery_calls(mock_request)) == 1
        assert "temperature" not in _completion_body(mock_request)

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_discovery_scoped_by_agenthub_config(
        self, mock_request, config, execution_context
    ):
        service = UiPathLlmChatService(
            config=config,
            execution_context=execution_context,
            agenthub_config="agentsevals",
        )
        mock_request.side_effect = _responder([], SKIP_TEMPERATURE_MODEL)

        await service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}],
            model=SKIP_TEMPERATURE_MODEL,
        )

        discovery_headers = _discovery_calls(mock_request)[0][1]["headers"]
        assert discovery_headers["x-uipath-agenthub-config"] == "agentsevals"

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathOpenAIService.request_async"
    )
    @pytest.mark.asyncio
    async def test_openai_compatible_path_omits_temperature(
        self, mock_request, config, execution_context
    ):
        service = UiPathOpenAIService(
            config=config, execution_context=execution_context
        )
        mock_request.side_effect = _responder(
            SKIP_TEMPERATURE_DISCOVERY, SKIP_TEMPERATURE_MODEL
        )

        await service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}],
            model=SKIP_TEMPERATURE_MODEL,
            temperature=0,
        )

        assert "temperature" not in _completion_body(mock_request)


BYO_MODEL = "byo-gpt-5.6-luna"

AZURE_TEMPERATURE_REJECTION = (
    '{"error": {"message": "Unsupported value: \'temperature\' does not support 0 '
    'with this model. Only the default (1) value is supported.", '
    '"type": "invalid_request_error", "param": "temperature", '
    '"code": "unsupported_value"}}'
)


def _status_error(status: int, body: str) -> EnrichedException:
    request = httpx.Request("POST", "https://example.com/llm")
    response = httpx.Response(status, content=body.encode(), request=request)
    return EnrichedException(
        httpx.HTTPStatusError("error", request=request, response=response)
    )


def _rejecting_responder(errors: list[Exception], model: str = BYO_MODEL):
    """Discovery knows no model; completions raise `errors` in turn, then succeed.

    Bodies are copied as sent: a resend changes the same dict in place.
    """
    pending = list(errors)
    sent: list[dict[str, Any]] = []

    async def respond(_method, endpoint, **kwargs):
        if "discovery" in str(endpoint):
            return _discovery_response([])
        sent.append(dict(kwargs["json"]))
        if pending:
            raise pending.pop(0)
        return _completion_response(model)

    return respond, sent


class TestLearnTemperatureRejection:
    """Temperature is dropped on a 400 naming it, without discovery's help (AE-2003)."""

    @pytest.fixture(autouse=True)
    def clear_cache(self):
        _reset_cache()
        yield
        _reset_cache()

    @pytest.fixture
    def config(self):
        return UiPathApiConfig(base_url="https://example.com", secret="test_secret")

    @pytest.fixture
    def execution_context(self):
        return UiPathExecutionContext()

    @pytest.fixture
    def llm_service(self, config, execution_context):
        return UiPathLlmChatService(config=config, execution_context=execution_context)

    @pytest.fixture
    def openai_service(self, config, execution_context):
        return UiPathOpenAIService(config=config, execution_context=execution_context)

    @pytest.mark.parametrize(
        "body",
        [
            # As the gateway sends them: quotes and backticks JSON-escaped.
            '{"error": {"message": "Unsupported value: \\u0027temperature\\u0027'
            ' does not support 0 with this model.", "code": "unsupported_value"}}',
            '{"message": "\\u0060temperature\\u0060 is deprecated for this model."}',
            # LiteLLM, for a parameter of the provider and for a value of the model.
            '{"error": {"message": "litellm.UnsupportedParamsError: azure does not'
            " support parameters: ['temperature'], for model=gpt-5\"}}",
            '{"error": {"message": "litellm.UnsupportedParamsError: gpt-5 models'
            " don't support temperature=0.0. Only temperature=1 is supported.\"}}",
        ],
    )
    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_resends_for_every_wording_of_the_rejection(
        self, mock_request, llm_service, body
    ):
        respond, sent = _rejecting_responder([_status_error(400, body)])
        mock_request.side_effect = respond

        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}], model=BYO_MODEL
        )

        assert ["temperature" in sent_body for sent_body in sent] == [True, False]

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_resends_without_temperature_and_remembers_the_model(
        self, mock_request, llm_service
    ):
        respond, sent = _rejecting_responder(
            [_status_error(400, AZURE_TEMPERATURE_REJECTION)]
        )
        mock_request.side_effect = respond

        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}], model=BYO_MODEL
        )
        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Again"}], model=BYO_MODEL
        )

        assert ["temperature" in body for body in sent] == [True, False, False]

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathOpenAIService.request_async"
    )
    @pytest.mark.asyncio
    async def test_passthrough_resends_without_temperature(
        self, mock_request, openai_service
    ):
        respond, sent = _rejecting_responder(
            [
                _status_error(
                    400, '{"message": "`temperature` is deprecated for this model."}'
                )
            ]
        )
        mock_request.side_effect = respond

        await openai_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}], model=BYO_MODEL
        )

        assert ["temperature" in body for body in sent] == [True, False]

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_other_400s_are_raised_without_a_resend(
        self, mock_request, llm_service
    ):
        respond, sent = _rejecting_responder(
            [_status_error(400, '{"message": "max_tokens is too large"}')]
        )
        mock_request.side_effect = respond

        with pytest.raises(EnrichedException):
            await llm_service.chat_completions(
                messages=[{"role": "user", "content": "Hello"}], model=BYO_MODEL
            )

        assert len(sent) == 1

    @pytest.mark.parametrize(
        "body",
        [
            '{"error": {"message": "Invalid \'temperature\': decimal above maximum'
            ' value. Expected a value <= 2, but got 5 instead.",'
            ' "param": "temperature", "code": "decimal_above_max_value"}}',
            '{"message": "Your prompt about the temperature was flagged by the'
            ' content filter."}',
            '{"message": "azure does not support parameters: [\'top_k\'], for a'
            ' request with temperature=5"}',
        ],
    )
    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_400s_that_only_mention_temperature_are_raised(
        self, mock_request, llm_service, body
    ):
        respond, sent = _rejecting_responder([_status_error(400, body)])
        mock_request.side_effect = respond

        with pytest.raises(EnrichedException):
            await llm_service.chat_completions(
                messages=[{"role": "user", "content": "Hello"}],
                model=BYO_MODEL,
                temperature=5,
            )

        assert len(sent) == 1

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_a_rejection_is_remembered_per_agenthub_config(
        self, mock_request, config, execution_context
    ):
        respond, sent = _rejecting_responder(
            [_status_error(400, AZURE_TEMPERATURE_REJECTION)]
        )
        mock_request.side_effect = respond
        tenant_a, tenant_b = (
            UiPathLlmChatService(
                config=config,
                execution_context=execution_context,
                agenthub_config=name,
            )
            for name in ("tenant-a", "tenant-b")
        )

        await tenant_a.chat_completions(
            messages=[{"role": "user", "content": "Hello"}], model=BYO_MODEL
        )
        await tenant_b.chat_completions(
            messages=[{"role": "user", "content": "Hello"}], model=BYO_MODEL
        )

        assert ["temperature" in body for body in sent] == [True, False, True]

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_resends_at_most_once_and_remembers_nothing_if_it_fails(
        self, mock_request, llm_service
    ):
        # Reads like a refusal, but is about a tool schema: dropping temperature
        # doesn't help, so the model must not be remembered.
        rejection = _status_error(
            400, '{"message": "Invalid schema: property temperature is not supported"}'
        )
        respond, sent = _rejecting_responder([rejection, rejection])
        mock_request.side_effect = respond

        with pytest.raises(EnrichedException):
            await llm_service.chat_completions(
                messages=[{"role": "user", "content": "Hello"}], model=BYO_MODEL
            )
        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Again"}], model=BYO_MODEL
        )

        assert ["temperature" in body for body in sent] == [True, False, True]


REASONING_WITH_TOOLS_REJECTION = (
    '{"error": {"message": "Function tools with reasoning_effort are not supported '
    "for gpt-5.6-luna in /v1/chat/completions. To use function tools, use "
    "/v1/responses or set reasoning_effort to 'none'.\", "
    '"type": "invalid_request_error", "param": "reasoning_effort"}}'
)

TOOL = {"name": "submit_evaluation", "parameters": {"type": "object"}}


class TestLearnReasoningWithToolsRejection:
    """Reasoning is turned off on a 400 saying function tools need that (AE-2003)."""

    @pytest.fixture(autouse=True)
    def clear_cache(self):
        _reset_cache()
        yield
        _reset_cache()

    @pytest.fixture
    def llm_service(self):
        return UiPathLlmChatService(
            config=UiPathApiConfig(base_url="https://example.com", secret="secret"),
            execution_context=UiPathExecutionContext(),
        )

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_resends_with_reasoning_off_and_remembers_the_model(
        self, mock_request, llm_service
    ):
        respond, sent = _rejecting_responder(
            [
                _status_error(400, AZURE_TEMPERATURE_REJECTION),
                _status_error(400, REASONING_WITH_TOOLS_REJECTION),
            ]
        )
        mock_request.side_effect = respond

        for tools in ([TOOL], [TOOL], None):
            await llm_service.chat_completions(
                messages=[{"role": "user", "content": "Hello"}],
                model=BYO_MODEL,
                tools=tools,
            )

        assert [
            ("temperature" in body, body.get("reasoning_effort")) for body in sent
        ] == [
            (True, None),
            (False, None),
            (False, "none"),
            (False, "none"),
            (False, None),  # no tools, so the model keeps its reasoning
        ]

    @patch(
        "uipath.platform.chat._llm_gateway_service.UiPathLlmChatService.request_async"
    )
    @pytest.mark.asyncio
    async def test_resends_at_most_once_and_remembers_nothing_if_it_fails(
        self, mock_request, llm_service
    ):
        rejection = _status_error(400, REASONING_WITH_TOOLS_REJECTION)
        respond, sent = _rejecting_responder([rejection, rejection])
        mock_request.side_effect = respond

        with pytest.raises(EnrichedException):
            await llm_service.chat_completions(
                messages=[{"role": "user", "content": "Hello"}],
                model=BYO_MODEL,
                tools=[TOOL],
            )
        await llm_service.chat_completions(
            messages=[{"role": "user", "content": "Hello"}],
            model=BYO_MODEL,
            tools=[TOOL],
        )

        assert [body.get("reasoning_effort") for body in sent] == [None, "none", None]
