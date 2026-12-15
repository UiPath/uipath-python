"""The job's access token: the one it holds while fresh, otherwise one from its host."""

from __future__ import annotations

import base64
import copy
import functools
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

from anyio import CapacityLimiter, to_thread
from anyio.lowlevel import RunVar

from uipath.platform.constants import (
    ENV_JOB_KEY,
    ENV_UIPATH_ACCESS_TOKEN,
    ENV_UNATTENDED_USER_ACCESS_TOKEN,
)

from ..errors import SecretMissingError

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_S = 30.0
_PATIENCE_S = 2.0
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
    patience: float
    outcome: str | BaseException | None = field(default=None, repr=False)
    settled: threading.Event = field(default_factory=threading.Event, repr=False)


@dataclass
class _JobTokenSource:
    job_key: str
    start_token: str | None = field(repr=False)
    request: TokenRequest
    held: str | None = field(default=None, repr=False)
    held_exp: float | None = None
    pending: _PendingRequest | None = None
    quiet_until: float = 0.0
    last_error: BaseException | None = None
    dropped: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass
class _Joined:
    """A default-scope caller's place on the request it waits for."""

    source: _JobTokenSource
    pending: _PendingRequest
    until: float
    fallback: str | None = field(repr=False)


_source: _JobTokenSource | None = None
_source_lock = threading.Lock()
_waiting_thread: RunVar[CapacityLimiter] = RunVar("uipath_job_access_token_waits")


def install_job_access_token(job_key: str, request: TokenRequest) -> Callable[[], None]:
    """Answer the job's token requests through ``request`` until the returned function is called.

    The job's starting token is the one in the environment now. ``request`` returns at
    once, with a future that another thread settles.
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
    one request shared by concurrent callers, and holds the answer unless the answer
    expires before the held token. While the held token has not expired, a call waits
    for the answer at most 2 seconds after the request was sent, then returns the held
    token. After a failed request, or an answer with 5 minutes or less left, calls
    return the held token for 30 seconds before asking again. A token without an
    expiry counts as unexpired, never as fresh. A call with scopes always asks the
    host. Elsewhere, and on a host that does not issue tokens, it returns the token in
    the environment.

    Args:
        scopes: Space-separated scopes. Without them, the token carries the job's
            default scopes.

    Returns:
        The access token.

    Raises:
        TypeError: ``scopes`` is not a string.
        TimeoutError: The host did not answer within 30 seconds, and there is no
            unexpired held token to return.
        RuntimeError: The held token expired after the host failed to issue a new
            one, or the host answered with no token.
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
    one request shared by concurrent callers, and holds the answer unless the answer
    expires before the held token. While the held token has not expired, a call waits
    for the answer at most 2 seconds after the request was sent, then returns the held
    token. After a failed request, or an answer with 5 minutes or less left, calls
    return the held token for 30 seconds before asking again. A token without an
    expiry counts as unexpired, never as fresh. A call with scopes always asks the
    host. Elsewhere, and on a host that does not issue tokens, it returns the token in
    the environment.

    Args:
        scopes: Space-separated scopes. Without them, the token carries the job's
            default scopes.

    Returns:
        The access token.

    Raises:
        TypeError: ``scopes`` is not a string.
        TimeoutError: The host did not answer within 30 seconds, and there is no
            unexpired held token to return.
        RuntimeError: The held token expired after the host failed to issue a new
            one, or the host answered with no token.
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
            token = await _ask_default_async(source)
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
    joined = _join_default(source)
    if not isinstance(joined, _Joined):
        return joined
    _await(joined)
    return _joined_answer(joined)


async def _ask_default_async(source: _JobTokenSource) -> str | None:
    # Sent from a worker thread: ``request`` may refuse to run on an event loop's thread.
    joined = await to_thread.run_sync(_join_default, source)
    if not isinstance(joined, _Joined):
        return joined
    await to_thread.run_sync(
        _await, joined, abandon_on_cancel=True, limiter=_waiting_limiter()
    )
    return _joined_answer(joined)


def _join_default(source: _JobTokenSource) -> str | _Joined | None:
    """The held token, or a place on the shared request; None when the host cannot issue tokens."""
    with source.lock:
        if source.dropped:
            return None
        held = _held_answer(source)
        if held is not None:
            return held
        pending, sent = source.pending, source.pending is None
        if pending is None:
            pending = source.pending = _send(source, None)
        fallback = _unexpired_held(source)
    if sent:
        _watch(source, pending)
    until = pending.deadline if fallback is None else pending.patience
    return _Joined(source, pending, until, fallback)


def _await(joined: _Joined) -> None:
    """Block until the request settles or the caller stops waiting. Blocks."""
    if _wait_settled(joined.pending, joined.until) or joined.fallback is not None:
        return
    _time_out(joined.source, joined.pending)


def _wait_settled(pending: _PendingRequest, until: float) -> bool:
    """Whether ``pending`` settled by ``until`` on the monotonic clock. Blocks."""
    return pending.settled.wait(max(0.0, until - time.monotonic()))


def _joined_answer(joined: _Joined) -> str | None:
    source = joined.source
    with source.lock:
        outcome = joined.pending.outcome
        held = _unexpired_held(source)
    if outcome is None:
        return joined.fallback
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
        with source.lock:
            report = _drop(source)
        if report:
            _log_dropped(outcome)
        return None
    raise outcome


def _held_answer(source: _JobTokenSource) -> str | None:
    """The held token when the host is not to be asked now, else None. Needs ``source.lock``."""
    if _is_fresh(source.held_exp):
        return source.held
    if time.monotonic() >= source.quiet_until:
        return None
    if source.last_error is None:
        # The host has just issued the held token, whatever the local clock says.
        return source.held
    held = _unexpired_held(source)
    if held is None:
        raise RuntimeError(_EXPIRED_MESSAGE) from source.last_error
    return held


def _send(source: _JobTokenSource, scopes: str | None) -> _PendingRequest:
    sent = time.monotonic()
    try:
        future = source.request(scopes)
    except Exception as e:
        future = Future()
        future.set_exception(e)
    return _PendingRequest(future, sent + _REQUEST_TIMEOUT_S, sent + _PATIENCE_S)


def _watch(source: _JobTokenSource, pending: _PendingRequest) -> None:
    """Settle ``pending`` when the host answers, or at its deadline, waited on or not."""
    future = pending.future
    if not future.done():
        timer = threading.Timer(
            max(0.0, pending.deadline - time.monotonic()),
            _time_out,
            (source, pending),
        )
        timer.name = "uipath-access-token-deadline"
        timer.daemon = True
        timer.start()
        future.add_done_callback(lambda _: timer.cancel())
    future.add_done_callback(lambda done: _conclude(source, pending, _answer_of(done)))


def _time_out(source: _JobTokenSource, pending: _PendingRequest) -> None:
    _conclude(source, pending, TimeoutError(_TIMEOUT_MESSAGE))
    pending.future.cancel()


def _conclude(
    source: _JobTokenSource, pending: _PendingRequest, outcome: str | BaseException
) -> None:
    with source.lock:
        report = _settle(source, pending, outcome)
    if report is not None:
        report()


def _settle(
    source: _JobTokenSource, pending: _PendingRequest, outcome: str | BaseException
) -> Callable[[], None] | None:
    """Record the first outcome of a default-scope request; returns what to log. Needs ``source.lock``."""
    if pending.settled.is_set():
        return None
    installed = _source is source
    if source.pending is pending:
        source.pending = None
    report: Callable[[], None] | None = None
    if isinstance(outcome, str):
        if source.last_error is not None:
            report = functools.partial(
                logger.info, "The job's host issues access tokens again."
            )
        source.last_error = None
        outcome = _hold(source, outcome)
    elif _host_cannot_issue(outcome):
        if _drop(source):
            report = functools.partial(_log_dropped, outcome)
    else:
        if source.last_error is None:
            report = functools.partial(
                logger.warning,
                "The job's host did not issue an access token (%s: %s). Asking again "
                "in %g seconds; further failures are not logged until it issues one.",
                type(outcome).__name__,
                outcome,
                _QUIET_PERIOD_S,
            )
        source.last_error = outcome
        source.quiet_until = time.monotonic() + _QUIET_PERIOD_S
    pending.outcome = outcome
    pending.settled.set()
    return report if installed else None


def _hold(source: _JobTokenSource, answer: str) -> str:
    """Hold ``answer`` unless it expires before the held token; returns the token held. Needs ``source.lock``."""
    exp = _expiry(answer)
    held, held_exp = source.held, source.held_exp
    if exp is not None and held is not None and held_exp is not None and exp < held_exp:
        source.quiet_until = time.monotonic() + _QUIET_PERIOD_S
        return held
    source.held, source.held_exp = answer, exp
    if exp is not None and not _is_fresh(exp):
        source.quiet_until = time.monotonic() + _QUIET_PERIOD_S
    return answer


def _answer_of(future: Future[Any]) -> str | BaseException:
    """The token a settled request answered, or its error."""
    try:
        error = future.exception(timeout=0)
    except CancelledError as e:
        return e
    if error is not None:
        return error
    return _answered_token(future.result())


def _outcome(pending: _PendingRequest) -> str | BaseException:
    """The token the host answered, or the request's error. Blocks until the deadline."""
    remaining = max(0.0, pending.deadline - time.monotonic())
    try:
        pending.future.exception(timeout=remaining)
    except TimeoutError:
        return TimeoutError(_TIMEOUT_MESSAGE)
    except CancelledError:
        pass
    return _answer_of(pending.future)


def _own_copy(error: BaseException) -> BaseException:
    """``error`` for one caller to raise, so callers that share it keep their own tracebacks."""
    try:
        own = copy.copy(error)
    except Exception:
        return error
    own.__cause__, own.__context__ = error.__cause__, error.__context__
    own.__suppress_context__ = error.__suppress_context__
    return own


def _waiting_limiter() -> CapacityLimiter:
    """One worker thread per event loop waits on the host for its default-scope callers."""
    try:
        return _waiting_thread.get()
    except LookupError:
        limiter = CapacityLimiter(1)
        _waiting_thread.set(limiter)
        return limiter


def _drop(source: _JobTokenSource) -> bool:
    """Stop asking the host; whether this stopped the installed source. Needs ``source.lock``."""
    if source.dropped:
        return False
    source.dropped = True
    installed = _source is source
    _forget(source)
    return installed


def _log_dropped(error: BaseException) -> None:
    logger.info(
        "The job's host cannot issue access tokens (%s); the job uses the token in "
        "its environment.",
        getattr(error, "type_name", None),
    )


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
    logger.debug(
        "Could not get a current access token from the job's host (%r); "
        "keeping the token held.",
        error,
    )
    return token


def _is_fresh(exp: float | None) -> bool:
    return exp is not None and exp - time.time() > _FRESH_MARGIN_S


def _unexpired_held(source: _JobTokenSource) -> str | None:
    """The held token unless its known ``exp`` has passed."""
    exp = source.held_exp
    if exp is not None and time.time() >= exp:
        return None
    return source.held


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
