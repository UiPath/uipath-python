from typing import Any

from socketio import AsyncClient  # type: ignore[import-untyped]

from tests.conftest import HOST_TOKEN, START_TOKEN, FakeClock, FakeJobTokenHost
from uipath._cli._utils._auth_header import bearer_header, headers_on_connect


async def _sent_on_connect(headers: Any) -> dict[str, str]:
    """The headers python-socketio sends on a connect attempt when given ``headers``."""
    return await AsyncClient()._get_real_value(headers)


def test_bearer_header_carries_the_jobs_current_token(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    before = bearer_header(START_TOKEN)
    job_clock.advance(3400)
    after = bearer_header(START_TOKEN)

    assert before == {"Authorization": f"Bearer {START_TOKEN}"}
    assert after == {"Authorization": f"Bearer {HOST_TOKEN}"}
    assert job_token_host.requests == [None]


def test_bearer_header_keeps_a_token_other_than_the_jobs(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    job_clock.advance(3400)

    assert bearer_header("caller-token") == {"Authorization": "Bearer caller-token"}
    assert job_token_host.requests == []


async def test_headers_on_connect_send_the_jobs_token_of_each_attempt(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    headers = {"Authorization": f"Bearer {START_TOKEN}", "X-Other": "kept"}
    on_connect = headers_on_connect(headers)

    first = await _sent_on_connect(on_connect)
    job_clock.advance(3400)
    reconnect = await _sent_on_connect(on_connect)

    assert first == {"Authorization": f"Bearer {START_TOKEN}", "X-Other": "kept"}
    assert reconnect == {"Authorization": f"Bearer {HOST_TOKEN}", "X-Other": "kept"}
    assert headers["Authorization"] == f"Bearer {START_TOKEN}"


async def test_headers_on_connect_keep_a_token_other_than_the_jobs(
    job_token_host: FakeJobTokenHost, job_clock: FakeClock
) -> None:
    job_clock.advance(3400)

    sent = await _sent_on_connect(
        headers_on_connect({"Authorization": "Bearer caller-token"})
    )

    assert sent == {"Authorization": "Bearer caller-token"}
    assert job_token_host.requests == []


async def test_headers_on_connect_add_no_token_to_headers_without_one(
    job_token_host: FakeJobTokenHost,
) -> None:
    sent = await _sent_on_connect(headers_on_connect({"X-Other": "kept"}))

    assert sent == {"X-Other": "kept"}
