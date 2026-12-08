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
    the first ``CancelledError`` is raised once everything has been disposed.
    """
    failures: list[BaseException] = []
    stop: asyncio.CancelledError | None = None
    for disposable in disposables:
        if disposable is None:
            continue
        try:
            await disposable.dispose()
        except asyncio.CancelledError as exc:
            if stop is None:
                stop = exc
            else:
                failures.append(exc)
        except BaseException as exc:
            failures.append(exc)
    raised = stop or error or (failures[0] if failures else None)
    for failure in failures:
        if failure is not raised:
            logger.warning("Cleanup failed: %s", failure, exc_info=failure)
    if stop is not None:
        raise stop
    if error is None and failures:
        raise failures[0]
