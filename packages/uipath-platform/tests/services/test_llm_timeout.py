"""A chat completion can wait longer than the client's 30 s, without resends.

Regression coverage for PC-5780: tool simulation asks the normalized chat
endpoint for each simulated response. Every attempt was cut at the client's
default 30 s and sent again, five times, so a model that needed a little over
30 s failed the run with a bare ``ReadTimeout``.
"""

from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.chat import UiPathLlmChatService
from uipath.platform.errors import EnrichedException

MODEL = "gpt-4.1-mini-2025-04-14"

COMPLETION = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "created": 1234567890,
    "model": MODEL,
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Hello"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}

MESSAGES = [{"role": "user", "content": "Hello"}]


@pytest.fixture(autouse=True)
def no_discovery(monkeypatch: pytest.MonkeyPatch):
    """Keep the endpoint and temperature lookups off the wire: only completions
    are sent."""
    monkeypatch.setenv("UIPATH_LLM_SERVICE", "agenthub")
    with patch(
        "uipath.platform.chat._llm_gateway_service.should_skip_temperature",
        AsyncMock(return_value=False),
    ):
        yield


def _service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    timeout: float | None,
) -> UiPathLlmChatService:
    return UiPathLlmChatService(
        config=config, execution_context=execution_context, timeout=timeout
    )


class TestChatCompletionTimeout:
    async def test_waits_the_timeout_and_tells_the_gateway(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
    ) -> None:
        httpx_mock.add_response(status_code=200, json=COMPLETION)

        result = await _service(config, execution_context, 895.0).chat_completions(
            MESSAGES, model=MODEL
        )

        assert result.choices[0].message.content == "Hello"
        request = httpx_mock.get_requests()[0]
        assert request.extensions["timeout"]["read"] == 895.0
        assert request.extensions["timeout"]["connect"] == 30.0
        assert request.headers["x-uipath-llmgateway-timeoutseconds"] == "895"
        # The user agent still names the public method, as without a timeout.
        assert (
            "UiPathLlmChatService.chat_completions"
            in request.headers["x-uipath-user-agent"]
        )

    async def test_rounds_a_fractional_timeout_up_for_the_gateway(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
    ) -> None:
        httpx_mock.add_response(status_code=200, json=COMPLETION)

        await _service(config, execution_context, 90.5).chat_completions(
            MESSAGES, model=MODEL
        )

        request = httpx_mock.get_requests()[0]
        assert request.extensions["timeout"]["read"] == 90.5
        assert request.headers["x-uipath-llmgateway-timeoutseconds"] == "91"

    async def test_does_not_resend_after_a_read_timeout(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
    ) -> None:
        httpx_mock.add_exception(httpx.ReadTimeout(""))

        with pytest.raises(httpx.ReadTimeout) as exc_info:
            await _service(config, execution_context, 895.0).chat_completions(
                MESSAGES, model=MODEL
            )

        assert len(httpx_mock.get_requests()) == 1
        assert str(exc_info.value) == (
            f"LLM Gateway did not answer within 895 s (model {MODEL})"
        )
        assert exc_info.value.request is httpx_mock.get_requests()[0]
        assert type(exc_info.value.__cause__) is httpx.ReadTimeout

    @pytest.mark.parametrize("status", [408, 504, 524])
    async def test_does_not_resend_after_the_gateway_times_out(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        status: int,
    ) -> None:
        """The gateway caps the wait it is told, so it can give up first."""
        httpx_mock.add_response(status_code=status)

        with pytest.raises(httpx.ReadTimeout) as exc_info:
            await _service(config, execution_context, 895.0).chat_completions(
                MESSAGES, model=MODEL
            )

        assert len(httpx_mock.get_requests()) == 1
        assert str(exc_info.value) == (
            "LLM Gateway timed out waiting for the model "
            f"(status {status}, model {MODEL})"
        )

    async def test_another_error_status_is_raised_as_it_is(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
    ) -> None:
        httpx_mock.add_response(status_code=400)

        with pytest.raises(EnrichedException) as exc_info:
            await _service(config, execution_context, 895.0).chat_completions(
                MESSAGES, model=MODEL
            )

        assert exc_info.value.status_code == 400
        assert len(httpx_mock.get_requests()) == 1

    async def test_still_retries_a_failed_connect(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
    ) -> None:
        """A failed connect never reached the gateway, so it is retried as before."""
        httpx_mock.add_exception(httpx.ConnectError("connection reset"))
        httpx_mock.add_response(status_code=200, json=COMPLETION)

        result = await _service(config, execution_context, 895.0).chat_completions(
            MESSAGES, model=MODEL
        )

        assert result.choices[0].message.content == "Hello"
        assert len(httpx_mock.get_requests()) == 2

    @pytest.mark.parametrize("status", [429, 502, 503])
    async def test_still_retries_a_retryable_status(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        status: int,
    ) -> None:
        httpx_mock.add_response(status_code=status, headers={"retry-after": "0"})
        httpx_mock.add_response(status_code=200, json=COMPLETION)

        result = await _service(config, execution_context, 895.0).chat_completions(
            MESSAGES, model=MODEL
        )

        assert result.choices[0].message.content == "Hello"
        assert len(httpx_mock.get_requests()) == 2

    async def test_without_a_timeout_keeps_the_default_and_its_retries(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
    ) -> None:
        """The default service is unchanged: 30 s, no gateway header, and a read
        timeout is retried."""
        httpx_mock.add_exception(httpx.ReadTimeout(""))
        httpx_mock.add_response(status_code=200, json=COMPLETION)

        result = await _service(config, execution_context, None).chat_completions(
            MESSAGES, model=MODEL
        )

        assert result.choices[0].message.content == "Hello"
        requests = httpx_mock.get_requests()
        assert len(requests) == 2
        assert requests[0].extensions["timeout"]["read"] == 30.0
        assert "x-uipath-llmgateway-timeoutseconds" not in requests[0].headers
        assert (
            "UiPathLlmChatService.chat_completions"
            in requests[0].headers["x-uipath-user-agent"]
        )

    @pytest.mark.parametrize("timeout", [0, -1.0])
    def test_rejects_a_timeout_that_is_not_positive(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        timeout: float,
    ) -> None:
        with pytest.raises(ValueError, match="timeout must be positive"):
            _service(config, execution_context, timeout)
