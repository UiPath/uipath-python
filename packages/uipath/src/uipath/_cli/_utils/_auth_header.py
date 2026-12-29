"""Authorization headers that carry the job's current access token."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping

from uipath.platform.common._job_access_token import (
    follow_job_access_token,
    follow_job_access_token_async,
)

# The chat and voice bridges give their connect, which awaits the first headers, 10 s or
# more: its lookup gets this long, and the handshake the rest. Reconnects have no deadline.
_FIRST_LOOKUP_S = 5.0


def bearer_header(token: str) -> dict[str, str]:
    """``Authorization`` with the job's current token when ``token`` is the job's, else with ``token``."""
    return {"Authorization": f"Bearer {follow_job_access_token(token) or token}"}


def headers_on_connect(
    headers: Mapping[str, str],
) -> Callable[[], Awaitable[dict[str, str]]]:
    """``headers`` as python-socketio's ``connect`` takes them, with their bearer token following the job's."""
    last: str | None = None
    first = True

    # python-socketio calls this on every connect and reconnect, and awaits it only as an async def.
    async def current() -> dict[str, str]:
        nonlocal last, first
        capped, first = first, False
        result = dict(headers)
        scheme, _, token = result.get("Authorization", "").partition(" ")
        if scheme == "Bearer" and token:
            lookup = follow_job_access_token_async(token)
            answer = await (_within(lookup, _FIRST_LOOKUP_S) if capped else lookup)
            last = answer or last
            result["Authorization"] = f"Bearer {last or token}"
        return result

    return current


async def _within(lookup: Awaitable[str | None], seconds: float) -> str | None:
    try:
        return await asyncio.wait_for(lookup, seconds)
    except TimeoutError:
        return None
