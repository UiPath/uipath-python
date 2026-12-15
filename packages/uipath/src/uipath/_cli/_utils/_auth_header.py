"""Authorization headers that carry the job's current access token."""

from collections.abc import Awaitable, Callable, Mapping

from uipath.platform.common._job_access_token import (
    follow_job_access_token,
    follow_job_access_token_async,
)


def bearer_header(token: str) -> dict[str, str]:
    """``Authorization`` with the job's current token when ``token`` is the job's, else with ``token``."""
    return {"Authorization": f"Bearer {follow_job_access_token(token)}"}


def headers_on_connect(
    headers: Mapping[str, str],
) -> Callable[[], Awaitable[dict[str, str]]]:
    """``headers`` as python-socketio's ``connect`` takes them, with their bearer token following the job's."""

    # python-socketio calls this on every connect and reconnect, and awaits it only as an async def.
    async def current() -> dict[str, str]:
        result = dict(headers)
        scheme, _, token = result.get("Authorization", "").partition(" ")
        if scheme == "Bearer" and token:
            token = await follow_job_access_token_async(token)
            result["Authorization"] = f"Bearer {token}"
        return result

    return current
