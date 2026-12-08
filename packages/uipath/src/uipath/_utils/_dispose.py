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
    """Dispose each object in order, even when an earlier one fails.

    ``error`` is the failure, cancellation included, that the run itself is
    already raising. When it is set, every cleanup failure is logged and
    nothing is raised here, so ``error`` reaches the caller. Otherwise the
    first cleanup failure is raised once everything has been disposed, and
    later ones are logged. A stop that arrives during cleanup always wins:
    the remaining objects are disposed, then its ``CancelledError`` is raised.
    """
    pending = [disposable for disposable in disposables if disposable is not None]
    failures: list[Exception] = []
    for index, disposable in enumerate(pending):
        try:
            await disposable.dispose()
        except asyncio.CancelledError as stop:
            _log(failures)
            await dispose_all(*pending[index + 1 :], error=stop)
            raise
        except Exception as exc:
            failures.append(exc)
    if error is None and failures:
        _log(failures[1:])
        raise failures[0]
    _log(failures)


def _log(failures: list[Exception]) -> None:
    for failure in failures:
        logger.warning("Cleanup failed: %s", failure, exc_info=failure)
