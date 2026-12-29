"""Tests for what the chat bridge sends to CAS when an exchange fails."""

from typing import Any
from unittest.mock import AsyncMock

import pytest

from uipath._cli._chat._bridge import SocketIOChatBridge
from uipath.runtime.chat import UiPathChatRuntime
from uipath.runtime.errors import UiPathBaseRuntimeError, UiPathErrorCategory

_BLOCKED = "AGENT_RUNTIME.TERMINATION_GUARDRAIL_VIOLATION"
_UNCHECKED = "AGENT_RUNTIME.TERMINATION_GUARDRAIL_ERROR"
_SECRET = "PII detected: Email: jane@example.com"


def _bridge(end_exchange: bool = True) -> SocketIOChatBridge:
    bridge = SocketIOChatBridge(
        websocket_url="wss://test.example.com",
        websocket_path="/socket.io",
        conversation_id="conv-123",
        exchange_id="exch-456",
        headers={},
        end_exchange=end_exchange,
    )
    bridge._client = AsyncMock()
    bridge._connected_event.set()
    return bridge


def _error(code: str, outcome: Any = None) -> UiPathBaseRuntimeError:
    error = UiPathBaseRuntimeError(
        code=code,
        title="Guardrail violation",
        detail=_SECRET,
        category=UiPathErrorCategory.USER,
        include_traceback=False,
    )
    if outcome is not None:
        error.exchange_outcome = outcome  # type: ignore[attr-defined]
    return error


async def _sent(bridge: SocketIOChatBridge, error: Exception) -> dict[str, Any]:
    """The one exchange event the bridge sends for the error."""
    await bridge.emit_exchange_error_event(error)

    assert bridge._client is not None
    bridge._client.emit.assert_awaited_once()
    name, event = bridge._client.emit.await_args.args
    assert name == "ConversationEvent"
    assert event["conversationId"] == "conv-123"
    assert event["exchange"].pop("exchangeId") == "exch-456"
    return event["exchange"]


def _exchange_error(
    error_id: str, message: str, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    start: dict[str, Any] = {"message": message}
    if details is not None:
        start["details"] = details
    return {"exchangeError": {"errorId": error_id, "startError": start}}


_GUARDRAIL_ERRORS = pytest.mark.parametrize(
    ("code", "error_id", "message"),
    [
        (
            _BLOCKED,
            "AGENT_GUARDRAIL_VIOLATION",
            "This request was blocked by a guardrail.",
        ),
        (
            _UNCHECKED,
            "AGENT_GUARDRAIL_ERROR",
            "A guardrail could not be checked. Try again.",
        ),
    ],
    ids=["blocked", "unchecked"],
)


@pytest.mark.anyio
@_GUARDRAIL_ERRORS
async def test_a_reverted_exchange_is_asked_to_be_deleted(
    code: str, error_id: str, message: str
) -> None:
    sent = await _sent(_bridge(), _error(code, "reverted"))

    assert sent == _exchange_error(error_id, message, {"revertExchange": True})


@pytest.mark.anyio
@pytest.mark.parametrize("code", [_BLOCKED, _UNCHECKED])
async def test_a_kept_exchange_ends_normally(code: str) -> None:
    sent = await _sent(_bridge(), _error(code, "kept"))

    assert sent == {"endExchange": {}}


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["reverted", "kept"])
@_GUARDRAIL_ERRORS
async def test_a_bridge_that_does_not_end_the_exchange_never_asks_for_a_revert(
    outcome: str, code: str, error_id: str, message: str
) -> None:
    sent = await _sent(_bridge(end_exchange=False), _error(code, outcome))

    assert sent == _exchange_error(error_id, message)


@pytest.mark.anyio
@pytest.mark.parametrize("end_exchange", [True, False])
@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        (_BLOCKED, None),
        (_BLOCKED, "deleted"),
        (_BLOCKED, True),
        (_BLOCKED, ["reverted"]),
        ("AGENT_RUNTIME.LLM_ERROR", "reverted"),
        ("AGENT_RUNTIME.LLM_ERROR", "kept"),
    ],
)
async def test_without_a_guardrails_known_outcome_the_error_is_sent_as_before(
    code: str, outcome: Any, end_exchange: bool
) -> None:
    sent = await _sent(_bridge(end_exchange), _error(code, outcome))

    assert sent == _exchange_error(
        "AGENT_RUNTIME_ERROR", "An unexpected error has occurred."
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("code", "detail", "message"),
    [
        (
            _BLOCKED,
            "PII (email)",
            "This request was blocked by a guardrail: PII (email).",
        ),
        (_BLOCKED, None, "This request was blocked by a guardrail."),
        (_BLOCKED, "", "This request was blocked by a guardrail."),
        (_BLOCKED, {"found": _SECRET}, "This request was blocked by a guardrail."),
        (_UNCHECKED, "PII (email)", "A guardrail could not be checked. Try again."),
    ],
)
async def test_a_reverted_exchange_says_what_kind_of_content_was_blocked(
    code: str, detail: Any, message: str
) -> None:
    error = _error(code, "reverted")
    error.exchange_block_detail = detail  # type: ignore[attr-defined]

    sent = await _sent(_bridge(), error)

    assert sent["exchangeError"]["startError"]["message"] == message
    assert _SECRET not in str(sent)


class _BlockedRuntime:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def stream(self, input: Any = None, options: Any = None) -> Any:
        raise self.error
        yield


@pytest.mark.anyio
async def test_the_chat_runtime_hands_the_raised_error_to_the_bridge() -> None:
    bridge = _bridge()
    client = bridge._client
    assert client is not None
    bridge.connect = AsyncMock()  # type: ignore[method-assign]
    error = _error(_BLOCKED, "reverted")
    runtime = UiPathChatRuntime(
        delegate=_BlockedRuntime(error),  # type: ignore[arg-type]
        chat_bridge=bridge,
    )

    with pytest.raises(UiPathBaseRuntimeError) as raised:
        async for _ in runtime.stream():
            pass

    assert raised.value is error
    _, event = client.emit.await_args.args
    start = event["exchange"]["exchangeError"]["startError"]
    assert start["details"] == {"revertExchange": True}
    assert _SECRET not in str(event)
