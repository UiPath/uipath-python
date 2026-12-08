"""Cleanup for the runtime layers a command or eval run builds."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from uipath.runtime.base import UiPathDisposableProtocol

logger = logging.getLogger(__name__)


async def dispose_all(
    *disposables: UiPathDisposableProtocol | None,
    error: BaseException | None = None,
) -> None:
    """Dispose each object in order, even when an earlier one fails.

    ``error`` is the failure, cancellation included, that the run itself is
    already raising. When it is set, every cleanup failure is logged and
    nothing is raised here, so ``error`` reaches the caller. Otherwise the
    first cleanup failure is raised once everything has been disposed, and
    later ones are logged.

    A stop never cuts cleanup short. Whether it cancels this task or is
    raised by a dispose call, every object is still disposed, then the first
    ``CancelledError`` is raised. Other ``BaseException`` types, such as
    ``KeyboardInterrupt``, propagate at once.
    """
    cleanup = asyncio.ensure_future(
        _dispose_in_order([d for d in disposables if d is not None], error)
    )
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        await _finish(cleanup)
        raise


async def _dispose_in_order(
    pending: list[UiPathDisposableProtocol], error: BaseException | None
) -> None:
    failures: list[BaseException] = []
    for index, disposable in enumerate(pending):
        try:
            await disposable.dispose()
        except asyncio.CancelledError as stop:
            _log(failures)
            with contextlib.suppress(asyncio.CancelledError):
                await _dispose_in_order(pending[index + 1 :], stop)
            raise
        except Exception as exc:
            failures.append(exc)
    if error is None and failures:
        _log(failures[1:])
        raise failures[0]
    _log(failures)


async def _finish(cleanup: asyncio.Future[None]) -> None:
    while not cleanup.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait([cleanup])
    if not cleanup.cancelled() and (failure := cleanup.exception()) is not None:
        _log([failure])


def _log(failures: list[BaseException]) -> None:
    for failure in failures:
        logger.warning("Cleanup failed: %s", failure, exc_info=failure)
