"""The job's access token: the one it holds while fresh, otherwise one from its host."""

from __future__ import annotations

import base64
import copy
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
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
_FRESH_MARGIN_S = 300.0
_QUIET_PERIOD_S = 30.0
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
class _PendingRequest:
    """A request to the host. Callers without scopes share one, and its first outcome."""

    future: Future[Any]
    deadline: float
    outcome: str | Exception | None = None


@dataclass
class _JobTokenSource:
    job_key: str
    start_token: str | None
    request: TokenRequest
    held: str | None = None
    held_exp: float | None = None
    pending: _PendingRequest | None = None
    quiet_until: float = 0.0
    last_error: Exception | None = None
    dropped: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


_source: _JobTokenSource | None = None
_source_lock = threading.Lock()


def install_job_access_token(job_key: str, request: TokenRequest) -> Callable[[], None]:
    """Answer the job's token requests through ``request`` until the returned function is called.

    The job's starting token is the one in the environment now. ``request`` must not run
    on the thread that calls ``get_access_token``.
    """
    global _source
    start_token = _environment_token()
    source = _JobTokenSource(
        job_key,
        start_token,
        request,
        held=start_token,
        held_exp=_expiry(start_token) if start_token else None,
    )
    with _source_lock:
        _source = source
    return lambda: _forget(source)


def get_access_token(scopes: str | None = None) -> str:
    """Return a current access token for the job.

    In a job connected to its host, a call without scopes returns the token the job
    holds while that token has more than 5 minutes left. Otherwise it asks the host, in
    one request shared by concurrent callers, and holds the answer. When the request
    fails, or the answer itself has 5 minutes or less left, calls return the held token
    until it expires and ask again after 30 seconds. A call with scopes always asks the
    host. Elsewhere, and on a host that does not issue tokens, it returns the token in
    the environment.

    Args:
        scopes: Space-separated scopes. Without them, the token carries the job's
            default scopes.

    Returns:
        The access token.

    Raises:
        TypeError: ``scopes`` is not a string.
        TimeoutError: The host did not answer within 30 seconds.
        RuntimeError: The host answered with no token, or the held token expired
            and the host did not issue a new one.
        SecretMissingError: There is no host to ask and no token in the environment.
        Exception: Any other error the host reports.
    """
    wire_scopes = _wire_scopes(scopes)
    source = _current_source()
    if source is None:
        return _environment_token_or_raise()
    if wire_scopes is None:
        token = _ask_default(source)
    else:
        token = _ask_scoped(source, wire_scopes)
    return token or _environment_token_or_raise()


async def get_access_token_async(scopes: str | None = None) -> str:
    """Return a current access token for the job.

    In a job connected to its host, a call without scopes returns the token the job
    holds while that token has more than 5 minutes left. Otherwise it asks the host, in
    one request shared by concurrent callers, and holds the answer. When the request
    fails, or the answer itself has 5 minutes or less left, calls return the held token
    until it expires and ask again after 30 seconds. A call with scopes always asks the
    host. Elsewhere, and on a host that does not issue tokens, it returns the token in
    the environment.

    Args:
        scopes: Space-separated scopes. Without them, the token carries the job's
            default scopes.

    Returns:
        The access token.

    Raises:
        TypeError: ``scopes`` is not a string.
        TimeoutError: The host did not answer within 30 seconds.
        RuntimeError: The host answered with no token, or the held token expired
            and the host did not issue a new one.
        SecretMissingError: There is no host to ask and no token in the environment.
        Exception: Any other error the host reports.
    """
    wire_scopes = _wire_scopes(scopes)
    source = _current_source()
    if source is None:
        return _environment_token_or_raise()
    if wire_scopes is None:
        with source.lock:
            token = _held_answer(source)
        if token is None:
            token = await to_thread.run_sync(
                _ask_default, source, abandon_on_cancel=True
            )
    else:
        token = await to_thread.run_sync(
            _ask_scoped, source, wire_scopes, abandon_on_cancel=True
        )
    return token or _environment_token_or_raise()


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


_TIMEOUT_MESSAGE = (
    "The host did not answer the access token request within "
    f"{_REQUEST_TIMEOUT_S:g} seconds."
)
_EXPIRED_MESSAGE = (
    "The job's access token expired and the host did not issue a new one."
)


def _ask_default(source: _JobTokenSource) -> str | None:
    """The default-scope token, or None when the host cannot issue tokens. Blocks."""
    with source.lock:
        if source.dropped:
            return None
        held = _held_answer(source)
        if held is not None:
            return held
        if source.pending is None:
            source.pending = _send(source, None)
        pending = source.pending
    outcome = _outcome(pending)
    with source.lock:
        outcome = _settle(source, pending, outcome)
        held = _unexpired_held(source)
    pending.future.cancel()
    if isinstance(outcome, str):
        return outcome
    if _host_cannot_issue(outcome):
        return None
    if held is None:
        raise _own_copy(outcome)
    return held


def _ask_scoped(source: _JobTokenSource, scopes: str) -> str | None:
    """The host's token for ``scopes``, or None when it cannot issue tokens. Blocks."""
    if source.dropped:
        return None
    pending = _send(source, scopes)
    outcome = _outcome(pending)
    pending.future.cancel()
    if isinstance(outcome, str):
        return outcome
    if _host_cannot_issue(outcome):
        _drop(source)
        return None
    raise outcome


def _held_answer(source: _JobTokenSource) -> str | None:
    """The held token when the host is not to be asked now, else None. Needs ``source.lock``."""
    if _is_fresh(source.held_exp):
        return source.held
    if time.monotonic() >= source.quiet_until:
        return None
    held = _unexpired_held(source)
    if held is None:
        raise RuntimeError(_EXPIRED_MESSAGE) from source.last_error
    return held


def _settle(
    source: _JobTokenSource, pending: _PendingRequest, outcome: str | Exception
) -> str | Exception:
    """Record the first outcome of a default-scope request and return it. Needs ``source.lock``."""
    if pending.outcome is not None:
        return pending.outcome
    pending.outcome = outcome
    if source.pending is pending:
        source.pending = None
    if isinstance(outcome, str):
        source.held, source.held_exp = outcome, _expiry(outcome)
        source.last_error = None
        if source.held_exp is not None and not _is_fresh(source.held_exp):
            source.quiet_until = time.monotonic() + _QUIET_PERIOD_S
    elif _host_cannot_issue(outcome):
        _drop(source)
    else:
        source.last_error = outcome
        source.quiet_until = time.monotonic() + _QUIET_PERIOD_S
    return outcome


def _send(source: _JobTokenSource, scopes: str | None) -> _PendingRequest:
    deadline = time.monotonic() + _REQUEST_TIMEOUT_S
    try:
        future = source.request(scopes)
    except Exception as e:
        future = Future()
        future.set_exception(e)
    return _PendingRequest(future, deadline)


def _outcome(pending: _PendingRequest) -> str | Exception:
    """The token the host answered, or the request's error. Blocks until the deadline."""
    remaining = max(0.0, pending.deadline - time.monotonic())
    try:
        error = pending.future.exception(timeout=remaining)
    except TimeoutError:
        return TimeoutError(_TIMEOUT_MESSAGE)
    except CancelledError as e:
        return e
    if error is None:
        return _answered_token(pending.future.result())
    if isinstance(error, Exception):
        return error
    raise error


def _own_copy(error: Exception) -> Exception:
    """``error`` for one caller to raise, so callers that share it keep their own tracebacks."""
    try:
        own = copy.copy(error)
    except Exception:
        return error
    own.__cause__, own.__context__ = error.__cause__, error.__context__
    own.__suppress_context__ = error.__suppress_context__
    return own


def _drop(source: _JobTokenSource) -> None:
    source.dropped = True
    _forget(source)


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
    if source is None or not token:
        return False
    return from_job_environment or token == source.start_token


def _keep(token: str, error: Exception) -> str:
    logger.debug(
        "Could not get a current access token from the job's host (%r); "
        "keeping the token held.",
        error,
    )
    return token


def _is_fresh(exp: float | None) -> bool:
    return exp is not None and exp - time.time() > _FRESH_MARGIN_S


def _unexpired_held(source: _JobTokenSource) -> str | None:
    exp = source.held_exp
    return source.held if exp is not None and time.time() < exp else None


def _expiry(token: str) -> float | None:
    """The JWT's ``exp`` in epoch seconds, read without verifying the token."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
        exp = claims["exp"]
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return None
        seconds = float(exp)
    except (IndexError, KeyError, TypeError, ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) else None


def _wire_scopes(scopes: str | None) -> str | None:
    if scopes is not None and not isinstance(scopes, str):
        raise TypeError("scopes must be one space-separated string")
    return scopes if scopes and scopes.strip() else None


def _answered_token(answer: object) -> str | Exception:
    if isinstance(answer, str) and answer:
        return answer
    return RuntimeError("The host answered the access token request with no token.")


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
