"""Cleanup for the runtime layers a command or eval run builds."""

from __future__ import annotations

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
    """
    first: BaseException | None = None
    for disposable in disposables:
        if disposable is None:
            continue
        try:
            await disposable.dispose()
        except BaseException as exc:
            if error is None and first is None:
                first = exc
            else:
                logger.warning("Cleanup failed: %s", exc, exc_info=exc)
    if first is not None:
        raise first
