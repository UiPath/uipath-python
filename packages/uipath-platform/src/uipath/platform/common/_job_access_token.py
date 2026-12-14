"""The job's access token, asked from the job's host on each call."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any

from anyio import to_thread

from uipath.platform.constants import (
    ENV_JOB_KEY,
    ENV_UIPATH_ACCESS_TOKEN,
    ENV_UNATTENDED_USER_ACCESS_TOKEN,
)

from ..errors import SecretMissingError

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_S = 30.0
# After a host fails to answer in time, requests keep their token this long without asking.
_QUIET_AFTER_TIMEOUT_S = 30.0
# Errors meaning the host cannot issue tokens: it predates the call, or it does not offer it.
_HOST_CANNOT_ISSUE = frozenset(
    {
        "UiPath.Ipc.MethodNotFoundException",
        "UiPath.Ipc.EndpointNotFoundException",
        "System.NotSupportedException",
    }
)

TokenRequest = Callable[[str | None], "Future[Any]"]
"""Asks the job's host for a token with the given scopes (None for the job's default)."""


@dataclass
class _JobTokenSource:
    job_key: str
    start_token: str | None
    request: TokenRequest
    quiet_until: float = field(default=0.0)


_source: _JobTokenSource | None = None
_source_lock = threading.Lock()


def install_job_access_token(job_key: str, request: TokenRequest) -> Callable[[], None]:
    """Answer the job's token requests through ``request`` until the returned function is called.

    ``request`` must not run on the thread that calls ``get_access_token``.
    """
    global _source
    source = _JobTokenSource(job_key, _environment_token(), request)
    with _source_lock:
        _source = source
    return lambda: _forget(source)


def get_access_token(scopes: str | None = None) -> str:
    """Return a current access token for the job.

    In a job connected to its host, each call asks the host. Elsewhere, and on a host
    that does not issue tokens, it returns the token in the environment.

    Args:
        scopes: Space-separated scopes. Without them, the token carries the job's
            default scopes.

    Returns:
        The access token.

    Raises:
        TypeError: ``scopes`` is not a string.
        TimeoutError: The host did not answer within 30 seconds.
        RuntimeError: The host answered with no token.
        SecretMissingError: There is no host to ask and no token in the environment.
        Exception: Any other error the host reports.
    """
    wire_scopes = _wire_scopes(scopes)
    source = _current_source()
    token = _ask(source, wire_scopes) if source is not None else None
    return token or _environment_token_or_raise()


async def get_access_token_async(scopes: str | None = None) -> str:
    """Return a current access token for the job.

    In a job connected to its host, each call asks the host. Elsewhere, and on a host
    that does not issue tokens, it returns the token in the environment.

    Args:
        scopes: Space-separated scopes. Without them, the token carries the job's
            default scopes.

    Returns:
        The access token.

    Raises:
        TypeError: ``scopes`` is not a string.
        TimeoutError: The host did not answer within 30 seconds.
        RuntimeError: The host answered with no token.
        SecretMissingError: There is no host to ask and no token in the environment.
        Exception: Any other error the host reports.
    """
    wire_scopes = _wire_scopes(scopes)
    source = _current_source()
    token = (
        await to_thread.run_sync(_ask, source, wire_scopes, abandon_on_cancel=True)
        if source is not None
        else None
    )
    return token or _environment_token_or_raise()


def follow_job_access_token(token: str, *, from_job_environment: bool = False) -> str:
    """A current token from the job's host in place of ``token``, or ``token`` itself.

    The host is asked when ``token`` is the job's starting token, or when the caller
    took it from this job's environment. A failed request keeps ``token``.
    """
    if not _should_follow(token, from_job_environment):
        return token
    try:
        return get_access_token()
    except Exception as e:
        return _keep(token, e)


async def follow_job_access_token_async(
    token: str, *, from_job_environment: bool = False
) -> str:
    """A current token from the job's host in place of ``token``, or ``token`` itself.

    The host is asked when ``token`` is the job's starting token, or when the caller
    took it from this job's environment. A failed request keeps ``token``.
    """
    if not _should_follow(token, from_job_environment):
        return token
    try:
        return await get_access_token_async()
    except Exception as e:
        return _keep(token, e)


_TIMEOUT_MESSAGE = (
    "The host did not answer the access token request within "
    f"{_REQUEST_TIMEOUT_S:g} seconds."
)


def _ask(source: _JobTokenSource, scopes: str | None) -> str | None:
    """The host's token, or None when the host cannot issue tokens. Blocks."""
    future = source.request(scopes)
    try:
        return _checked(future.result(timeout=_REQUEST_TIMEOUT_S))
    except TimeoutError:
        if future.done():
            raise
        future.cancel()
        source.quiet_until = time.monotonic() + _QUIET_AFTER_TIMEOUT_S
        raise TimeoutError(_TIMEOUT_MESSAGE) from None
    except Exception as e:
        if not _host_cannot_issue(e):
            raise
        _forget(source)
        return None


def _forget(source: _JobTokenSource) -> None:
    global _source
    with _source_lock:
        if _source is source:
            _source = None


def _current_source() -> _JobTokenSource | None:
    source = _source
    if source is None or os.environ.get(ENV_JOB_KEY) != source.job_key:
        return None
    return source


def _should_follow(token: str, from_job_environment: bool) -> bool:
    source = _current_source()
    if source is None or not token or time.monotonic() < source.quiet_until:
        return False
    return from_job_environment or token == source.start_token


def _keep(token: str, error: Exception) -> str:
    logger.debug(
        "Could not get a current access token from the job's host (%r); "
        "keeping the token held.",
        error,
    )
    return token


def _wire_scopes(scopes: str | None) -> str | None:
    if scopes is not None and not isinstance(scopes, str):
        raise TypeError("scopes must be one space-separated string")
    return scopes if scopes and scopes.strip() else None


def _checked(token: object) -> str:
    if not isinstance(token, str) or not token:
        raise RuntimeError("The host answered the access token request with no token.")
    return token


def _host_cannot_issue(error: BaseException) -> bool:
    return getattr(error, "type_name", None) in _HOST_CANNOT_ISSUE


def _environment_token() -> str | None:
    return (
        os.environ.get(ENV_UNATTENDED_USER_ACCESS_TOKEN)
        or os.environ.get(ENV_UIPATH_ACCESS_TOKEN)
        or None
    )


def _environment_token_or_raise() -> str:
    token = _environment_token()
    if token is None:
        raise SecretMissingError()
    return token
