from typing import Any

from socketio import AsyncClient  # type: ignore[import-untyped]

from tests.conftest import START_TOKEN, FakeJobTokenHost, host_token
from uipath._cli._utils._auth_header import headers_on_connect


async def _sent_on_connect(headers: Any) -> dict[str, str]:
    """The headers python-socketio sends on a connect attempt when given ``headers``."""
    return await AsyncClient()._get_real_value(headers)


async def test_headers_on_connect_send_the_hosts_answer_of_each_attempt(
    job_token_host: FakeJobTokenHost,
) -> None:
    headers = {"Authorization": f"Bearer {START_TOKEN}", "X-Other": "kept"}
    on_connect = headers_on_connect(headers)

    first = await _sent_on_connect(on_connect)
    reconnect = await _sent_on_connect(on_connect)

    assert first == {"Authorization": f"Bearer {host_token(1)}", "X-Other": "kept"}
    assert reconnect == {"Authorization": f"Bearer {host_token(2)}", "X-Other": "kept"}
    assert headers["Authorization"] == f"Bearer {START_TOKEN}"


async def test_headers_on_connect_add_no_token_to_headers_without_one(
    job_token_host: FakeJobTokenHost,
) -> None:
    sent = await _sent_on_connect(headers_on_connect({"X-Other": "kept"}))

    assert sent == {"X-Other": "kept"}


def _host_fails(scopes: str | None) -> str:
    raise RuntimeError("host gone")


async def test_headers_on_connect_keep_the_last_answer_while_the_host_fails(
    job_token_host: FakeJobTokenHost,
) -> None:
    on_connect = headers_on_connect({"Authorization": f"Bearer {START_TOKEN}"})
    first = await _sent_on_connect(on_connect)
    job_token_host.answer = _host_fails

    reconnect = await _sent_on_connect(on_connect)

    assert first == reconnect == {"Authorization": f"Bearer {host_token(1)}"}
