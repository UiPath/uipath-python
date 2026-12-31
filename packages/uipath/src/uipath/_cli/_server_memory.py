"""Memory upkeep for the warm ``uipath server`` process."""

import contextlib
import gc
import os
import sys

_M_MMAP_THRESHOLD = -3
_MMAP_THRESHOLD_BYTES = 256 * 1024


def fix_mmap_threshold() -> None:
    """Stop glibc from raising its mmap threshold, unless the operator set one."""
    if sys.platform != "linux" or "MALLOC_MMAP_THRESHOLD_" in os.environ:
        return
    if "glibc.malloc.mmap_threshold=" in os.environ.get("GLIBC_TUNABLES", ""):
        return
    with contextlib.suppress(Exception):
        import ctypes

        ctypes.CDLL(None).mallopt(_M_MMAP_THRESHOLD, _MMAP_THRESHOLD_BYTES)


def freeze_startup_objects() -> None:
    """Exclude the objects made at startup from later collections.

    The collection comes first because a frozen object is never freed.
    """
    gc.collect()
    gc.freeze()


def collect_job_garbage() -> None:
    """Free the reference cycles that a job leaves.

    LLM clients in these cycles hold large connection buffers, and automatic full
    collections are too rare to release them.
    """
    gc.collect()
