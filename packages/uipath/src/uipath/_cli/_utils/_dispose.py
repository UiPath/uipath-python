"""Cleanup for the runtime layers a CLI command builds."""

from __future__ import annotations

import logging

from uipath.runtime.base import UiPathDisposableProtocol

logger = logging.getLogger(__name__)


async def dispose_all(*runtimes: UiPathDisposableProtocol | None) -> None:
    """Dispose each runtime in order, even when an earlier one fails.

    The first failure, cancellation included, is raised once every runtime has
    been disposed. Later failures are logged, so they don't replace it.
    """
    error: BaseException | None = None
    for runtime in runtimes:
        if runtime is None:
            continue
        try:
            await runtime.dispose()
        except BaseException as exc:
            if error is None:
                error = exc
            else:
                logger.warning(
                    "Runtime cleanup failed after an earlier cleanup error: %s",
                    exc,
                    exc_info=exc,
                )
    if error is not None:
        raise error
