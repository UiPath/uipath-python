"""The job's access token: the host's answer on every call, else the environment's token."""

from __future__ import annotations

import logging
import os
import threading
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
    start_token: str | None = field(repr=False)
    request: TokenRequest


_source: _JobTokenSource | None = None
_source_lock = threading.Lock()


def install_job_access_token(job_key: str, request: TokenRequest) -> Callable[[], None]:
    """Answer the job's token requests through ``request`` until the returned function is called.

    The job's starting token is the one in the environment now. ``request`` returns at
    once, with a future that another thread settles.
    """
    global _source
    source = _JobTokenSource(job_key, _environment_token(), request)
    with _source_lock:
        _source = source
    return lambda: _forget(source)


def get_access_token(scopes: str | None = None) -> str:
    """Return a current access token for the job.

    In a job connected to its host, each call asks the host for a token. Elsewhere, and
    on a host that does not issue tokens, it returns the token in the environment.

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
    if source is None:
        return _environment_token_or_raise()
    future = source.request(wire_scopes)
    try:
        error = future.exception(timeout=_REQUEST_TIMEOUT_S)
    except TimeoutError:
        future.cancel()
        raise TimeoutError(
            "The host did not answer the access token request within "
            f"{_REQUEST_TIMEOUT_S:g} seconds."
        ) from None
    if error is not None:
        if getattr(error, "type_name", None) in _HOST_CANNOT_ISSUE:
            return _environment_token_or_raise()
        raise error
    answer = future.result()
    if not isinstance(answer, str) or not answer:
        raise RuntimeError("The host answered the access token request with no token.")
    return answer


async def get_access_token_async(scopes: str | None = None) -> str:
    """Return a current access token for the job, as ``get_access_token`` does.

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
    # A worker thread: ``request`` may refuse to run on an event loop's thread.
    return await to_thread.run_sync(get_access_token, scopes, abandon_on_cancel=True)


def follow_job_access_token(token: str, *, from_job_environment: bool = False) -> str:
    """The job's current token in place of ``token``, or ``token`` itself.

    The job's token replaces ``token`` when it is the job's starting token, or when the
    caller took it from this job's environment. A failure keeps ``token``.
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
    """The job's current token in place of ``token``, or ``token`` itself.

    The job's token replaces ``token`` when it is the job's starting token, or when the
    caller took it from this job's environment. A failure keeps ``token``.
    """
    if not _should_follow(token, from_job_environment):
        return token
    try:
        return await get_access_token_async()
    except Exception as e:
        return _keep(token, e)


def _forget(source: _JobTokenSource) -> None:
    global _source
    with _source_lock:
        if _source is source:
            _source = None


def _forget_in_forked_child() -> None:
    """A forked child has none of its parent's threads, so it cannot reach the host."""
    global _source, _source_lock
    _source = None
    _source_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_in_forked_child)


def _current_source() -> _JobTokenSource | None:
    source = _source
    if source is None or os.environ.get(ENV_JOB_KEY) != source.job_key:
        return None
    return source


def _should_follow(token: str, from_job_environment: bool) -> bool:
    source = _current_source()
    if source is None or not token:
        return False
    return from_job_environment or token == source.start_token


def _keep(token: str, error: Exception) -> str:
    logger.warning(
        "Could not get the job's current access token (%s: %s); sending the token "
        "it had.",
        type(error).__name__,
        error,
    )
    return token


def _wire_scopes(scopes: str | None) -> str | None:
    if scopes is not None and not isinstance(scopes, str):
        raise TypeError("scopes must be one space-separated string")
    return scopes if scopes and scopes.strip() else None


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
