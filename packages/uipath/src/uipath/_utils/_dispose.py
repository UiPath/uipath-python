"""Cleanup for the runtime layers a command or eval run builds."""

from __future__ import annotations

import asyncio
import logging

from uipath.runtime.base import UiPathDisposableProtocol

logger = logging.getLogger(__name__)


async def dispose_all(
    *disposables: UiPathDisposableProtocol | None,
    error: BaseException | None = None,
) -> None:
    """Dispose each object in order, in the caller's task, even when one fails.

    ``error`` is the failure, cancellation included, that the run itself is
    already raising. When it is set, every cleanup failure is logged and
    nothing is raised here, so ``error`` reaches the caller. Otherwise the
    first cleanup failure is raised once everything has been disposed, and
    later ones are logged.

    The first stop interrupts only the dispose call it lands in: the rest
    still run, then that stop is raised. A later stop, such as a force-stop
    after the run was already stopped, ends cleanup at once and raises the
    first stop. Other ``BaseException`` types, such as ``KeyboardInterrupt``,
    propagate at once.
    """
    await _dispose_in_order([d for d in disposables if d is not None], error)


async def _dispose_in_order(
    pending: list[UiPathDisposableProtocol], error: BaseException | None
) -> None:
    failures: list[BaseException] = []
    for index, disposable in enumerate(pending):
        try:
            await disposable.dispose()
        except asyncio.CancelledError as stop:
            _log(failures)
            if isinstance(error, asyncio.CancelledError):
                raise error from stop
            await _dispose_in_order(pending[index + 1 :], stop)
            raise
        except Exception as exc:
            failures.append(exc)
    if error is None and failures:
        _log(failures[1:])
        raise failures[0]
    _log(failures)


def _log(failures: list[BaseException]) -> None:
    for failure in failures:
        logger.warning("Cleanup failed: %s", failure, exc_info=failure)
