"""Cleanup for the runtime layers a command or eval run builds."""

from __future__ import annotations

import asyncio
import logging

from uipath.runtime import UiPathRuntimeResult, UiPathRuntimeStatus
from uipath.runtime.base import UiPathDisposableProtocol

logger = logging.getLogger(__name__)

_KEPT_STATUSES = (UiPathRuntimeStatus.FAULTED, UiPathRuntimeStatus.SUSPENDED)


async def dispose_all(
    *disposables: UiPathDisposableProtocol | None,
    error: BaseException | None = None,
    result: UiPathRuntimeResult | None = None,
) -> None:
    """Dispose each object in order, in the caller's task, even when one fails.

    ``error`` is the failure, cancellation included, that the run itself is
    already raising, and ``result`` is what the run returned. When the run
    raised ``error``, or returned a ``FAULTED`` or ``SUSPENDED`` result, every
    cleanup failure is logged and nothing is raised here, so the caller still
    reports the run's own outcome. Otherwise the first cleanup failure is
    raised once everything has been disposed, and later ones are logged.

    The first stop interrupts only the dispose call it lands in: the rest
    still run, then that stop is raised. A later stop, such as a force-stop
    after the run was already stopped, ends cleanup at once. Other
    ``BaseException`` types, such as ``KeyboardInterrupt``, propagate at once.
    """
    keep_result = result is not None and result.status in _KEPT_STATUSES
    await _dispose_in_order(
        [d for d in disposables if d is not None], error, keep_result=keep_result
    )


async def _dispose_in_order(
    pending: list[UiPathDisposableProtocol],
    error: BaseException | None,
    *,
    keep_result: bool = False,
) -> None:
    failures: list[BaseException] = []
    for index, disposable in enumerate(pending):
        try:
            await disposable.dispose()
        except asyncio.CancelledError as stop:
            _log(failures)
            if isinstance(error, asyncio.CancelledError):
                raise
            await _dispose_in_order(pending[index + 1 :], stop)
            raise
        except Exception as exc:
            failures.append(exc)
    if error is None and not keep_result and failures:
        _log(failures[1:])
        raise failures[0]
    _log(failures)


def _log(failures: list[BaseException]) -> None:
    for failure in failures:
        logger.warning("Cleanup failed: %s", failure, exc_info=failure)
