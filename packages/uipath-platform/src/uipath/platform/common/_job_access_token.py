"""The job's access token: the host's answer, else the environment's token."""

from __future__ import annotations

import logging
import math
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
_PAUSE_AFTER_FAILURE_S = 30.0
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
    job_key: str | None
    start_tokens: frozenset[str]
    request: TokenRequest
    cannot_issue: bool = False
    # None while the host answers. After a failed request without scopes, the
    # ``time.monotonic()`` time before which calls without scopes do not ask.
    retry_at: float | None = None
    answers_without_scopes: int = 0
    last_answer_without_scopes: str | None = None
    # Guards the three fields above across the threads that call the getter.
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


_source: _JobTokenSource | None = None


def install_job_access_token(request: TokenRequest) -> Callable[[], None]:
    """Answer the job's token requests through ``request`` until the returned function is called.

    The job's key and starting tokens are the ones in the environment now. ``request``
    returns at once, with a future that another thread settles, or raises when it
    sends nothing.
    """
    global _source
    _source = _JobTokenSource(
        os.environ.get(ENV_JOB_KEY), _environment_tokens(), request
    )
    return _forget


def get_access_token(scopes: str | None = None) -> str:
    """Return a current access token for the job.

    In a job connected to its host, each call asks the host for a token. After a failed
    request without scopes, calls without scopes return the host's last answer to such a
    call for 30 seconds without asking, or raise when there is none. Then one of them asks
    again while the others keep getting that answer, or raising, until an answer ends the
    pause. A failure starts no pause when the host answered another request without
    scopes after it was sent.
    Elsewhere, and on a host that does not issue tokens, it returns the token in the
    environment.

    Args:
        scopes: Space-separated scopes. Without them, the token carries the job's
            default scopes.

    Raises:
        TypeError: ``scopes`` is not a string.
        TimeoutError: The host did not answer within 30 seconds.
        RuntimeError: The host answered with no token, or a call without scopes came
            during a pause, before any answer to one.
        SecretMissingError: There is no host to ask and no token in the environment.
        Exception: Any other error the host reports.
    """
    return get_host_access_token(scopes) or _environment_token_or_raise()


async def get_access_token_async(scopes: str | None = None) -> str:
    """Return a current access token for the job, as ``get_access_token`` does."""
    return await get_host_access_token_async(scopes) or _environment_token_or_raise()


def get_host_access_token(scopes: str | None = None) -> str | None:
    """Return the token the job's host gives now, or None without a host that issues tokens.

    It asks, pauses and raises as ``get_access_token`` does, and returns None where
    ``get_access_token`` falls back to the environment.
    """
    wire_scopes = _wire_scopes(scopes)
    source = _current_source()
    if source is None or source.cannot_issue:
        return None
    default_scopes = wire_scopes is None
    with source.lock:
        if default_scopes and (pause_left := _pause_left(source)):
            return _held_answer(source, pause_left)
        ended_pause = _take_turn(source) if default_scopes else None
        turn_ends = source.retry_at
        answers_before = source.answers_without_scopes
    try:
        future = source.request(wire_scopes)
    except Exception:
        # Nothing reached the host: put back the pause this call ended, unless
        # another call's answer or failure has changed it since.
        if ended_pause is not None:
            with source.lock:
                if source.retry_at == turn_ends:
                    source.retry_at = ended_pause
        raise
    try:
        answer = _answer(future)
    except Exception as e:
        if getattr(e, "type_name", None) in _HOST_CANNOT_ISSUE:
            source.cannot_issue = True
            return None
        if default_scopes:
            _pause(source, answers_before, e)
        raise
    if default_scopes:
        _resume(source, answer)
    return answer


async def get_host_access_token_async(scopes: str | None = None) -> str | None:
    """Return the token the job's host gives now, as ``get_host_access_token`` does."""
    # A worker thread: ``request`` may refuse to run on an event loop's thread.
    return await to_thread.run_sync(
        get_host_access_token, scopes, abandon_on_cancel=True
    )


def follow_job_access_token(
    token: str, *, from_job_environment: bool = False
) -> str | None:
    """The host's current token in place of ``token``, or None when it gives none.

    The host is asked when ``token`` is one of the job's starting tokens, or when the
    caller took it from this job's environment. Such a caller gets the environment's
    token from a host that cannot issue tokens.
    """
    if not _should_follow(token, from_job_environment):
        return None
    get = get_access_token if from_job_environment else get_host_access_token
    try:
        return get()
    except Exception:
        return None


async def follow_job_access_token_async(
    token: str, *, from_job_environment: bool = False
) -> str | None:
    """The host's current token in place of ``token``, as ``follow_job_access_token`` gives it."""
    if not _should_follow(token, from_job_environment):
        return None
    get = (
        get_access_token_async if from_job_environment else get_host_access_token_async
    )
    try:
        return await get()
    except Exception:
        return None


def _forget() -> None:
    global _source
    _source = None


if hasattr(os, "register_at_fork"):
    # A forked child has none of its parent's threads, so it cannot reach the host.
    os.register_at_fork(after_in_child=_forget)


def _current_source() -> _JobTokenSource | None:
    source = _source
    if source is None or os.environ.get(ENV_JOB_KEY) != source.job_key:
        return None
    return source


def _should_follow(token: str, from_job_environment: bool) -> bool:
    source = _current_source()
    if source is None or not token:
        return False
    return from_job_environment or token in source.start_tokens


def _answer(future: "Future[Any]") -> str:
    try:
        answer = future.result(timeout=_REQUEST_TIMEOUT_S)
    except TimeoutError:
        future.cancel()
        raise TimeoutError(
            f"The host did not answer within {_REQUEST_TIMEOUT_S:g} seconds."
        ) from None
    if not isinstance(answer, str) or not answer:
        raise RuntimeError("The host answered the access token request with no token.")
    return answer


def _pause_left(source: _JobTokenSource) -> float:
    if source.retry_at is None:
        return 0.0
    return max(0.0, source.retry_at - time.monotonic())


def _held_answer(source: _JobTokenSource, pause_left: float) -> str:
    if source.last_answer_without_scopes is None:
        raise RuntimeError(
            "A recent access token request failed, and the host has answered no call "
            "without scopes yet; calls without scopes raise for up to "
            f"{math.ceil(pause_left)} s."
        )
    return source.last_answer_without_scopes


def _take_turn(source: _JobTokenSource) -> float | None:
    """End a pause that is over, holding the turn for this call; return the pause it ended."""
    ended = source.retry_at
    if ended is not None:
        # Outlasts this call's request; its answer or failure sets the next state.
        source.retry_at = time.monotonic() + _REQUEST_TIMEOUT_S + _PAUSE_AFTER_FAILURE_S
    return ended


def _pause(source: _JobTokenSource, answers_before: int, error: Exception) -> None:
    """Pause, unless the host answered a call without scopes since ``answers_before``."""
    with source.lock:
        if source.answers_without_scopes != answers_before:
            return
        starts = source.retry_at is None
        source.retry_at = time.monotonic() + _PAUSE_AFTER_FAILURE_S
    # Logged outside the lock: a log handler may ask for a token too.
    if starts:
        logger.warning(
            "Could not get the job's current access token (%s: %s); for %g seconds, "
            "calls without scopes get the host's last answer to such a call, or raise "
            "without one, then the next one asks the host again.",
            type(error).__name__,
            error,
            _PAUSE_AFTER_FAILURE_S,
        )


def _resume(source: _JobTokenSource, answer: str) -> None:
    with source.lock:
        source.answers_without_scopes += 1
        source.last_answer_without_scopes = answer
        ends = source.retry_at is not None
        source.retry_at = None
    if ends:
        logger.info("The host answered the job's access token request again.")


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


def _environment_tokens() -> frozenset[str]:
    names = (ENV_UNATTENDED_USER_ACCESS_TOKEN, ENV_UIPATH_ACCESS_TOKEN)
    return frozenset(token for name in names if (token := os.environ.get(name)))


def _environment_token_or_raise() -> str:
    token = _environment_token()
    if token is None:
        raise SecretMissingError()
    return token
