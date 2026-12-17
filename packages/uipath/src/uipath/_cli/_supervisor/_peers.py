"""Telling who is at the other end of a unix socket, and who is inside the server (Linux)."""

import asyncio
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from uipath_ipc.transport.base import ConnectionHandler, ServerHandle, ServerTransport

from ._linux_proc import read_stat, stat_fields
from ._peer_credentials import peer_is_live_if_supported, peer_pid

logger = logging.getLogger(__name__)

Ancestry = Literal["inside", "outside", "unknown"]

_PR_SET_CHILD_SUBREAPER = 36
_SELF_STATUS = Path("/proc/self/status")
_MAX_PARENT_STEPS = 64
_MAX_WALKS = 3
_PARENT_FIELD = 1
_LOG_INTERVAL_SECONDS = 1.0


def _parent_of(pid: int) -> int:
    return int(stat_fields(read_stat(pid))[_PARENT_FIELD])


def _walk_up(
    pid: int, server: int, read_parent: Callable[[int], int]
) -> Ancestry | None:
    current = pid
    for _ in range(_MAX_PARENT_STEPS):
        if current == server:
            return "inside"
        if current <= 1:
            return "outside"
        try:
            current = read_parent(current)
        except (OSError, ValueError, IndexError):
            return None
    return None


def trace_ancestry(
    pid: int, server: int, read_parent: Callable[[int], int] = _parent_of
) -> Ancestry:
    """Follow the parent pids of a process (Linux `/proc`) and say where they lead.

    A walk that fails to read a process is repeated, up to three walks in all. An
    immediate repeat is enough: a parent that ends during a walk has already handed
    its child to a new parent when the next read happens, so the repeated walk reads a
    chain that holds together.

    Args:
        pid: The process to trace.
        server: The pid of the server.
        read_parent: Returns the parent pid of a process; raises `OSError` when it
            cannot be read.

    Returns:
        "inside" when `pid` is `server` or a walk meets it; "outside" when a walk
        reads every process on the way and reaches pid 1 or 0 without meeting it;
        "unknown" when no walk completes, or the chain is longer than 64 steps.
    """
    for _ in range(_MAX_WALKS):
        verdict = _walk_up(pid, server, read_parent)
        if verdict is not None:
            return verdict
    return "unknown"


def procfs_matches_pid_namespace() -> bool:
    """Check that socket PIDs and /proc paths use the same namespace.

    Returns:
        True when NStgid lists just our own process ID. The list starts at
        the namespace of the procfs mount and ends at the calling process.
    """
    try:
        for line in _SELF_STATUS.read_bytes().splitlines():
            if line.startswith(b"NStgid:"):
                return line.split() == [b"NStgid:", str(os.getpid()).encode("ascii")]
    except OSError:
        return False
    return False


def become_subreaper() -> bool:
    """Make orphaned descendants of this process its children (Linux).

    Returns:
        True when the process is a subreaper now; False elsewhere or on failure.
    """
    if sys.platform != "linux":
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        return bool(libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0)
    except (OSError, AttributeError):
        return False


def _ended_children() -> list[int]:
    """Collect zombie children without reading the supervisor's worker registry."""
    me = os.getpid()
    children: list[int] = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            fields = stat_fields(read_stat(pid))
            if fields[0] == "Z" and int(fields[_PARENT_FIELD]) == me:
                children.append(pid)
        except (OSError, ValueError, IndexError):
            continue
    return children


async def reap_adopted(own: Callable[[int], bool]) -> int:
    """Collect exited orphans while leaving worker exit status to asyncio.

    Args:
        own: Whether the supervisor starts and waits for this process itself.

    Returns:
        The number of adopted processes reaped.
    """
    if sys.platform == "linux":
        candidates = await asyncio.to_thread(_ended_children)
        return _reap_exited_orphans(candidates, own)
    return 0


if sys.platform == "linux":

    def _reap_exited_orphans(candidates: list[int], own: Callable[[int], bool]) -> int:
        """Check ownership and collect exit statuses in one event-loop turn.

        The supervisor can register workers while the process scan runs. Keep the
        registry check next to waitpid and use WNOHANG so neither step can suspend
        this task or block on a child that is still running.
        """
        # Keep worker-side transport imports independent of the supervisor.
        from ._fork import clean_up_adopted_worker

        reaped = 0
        for pid in candidates:
            if own(pid):
                continue
            clean_up_adopted_worker(pid)
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
            except OSError:
                continue
            if done == pid:
                reaped += 1
        return reaped


class PeerCheckedTransport(ServerTransport):
    """Serves another transport's connections, closing those whose peer is not allowed."""

    def __init__(
        self,
        inner: ServerTransport,
        refusal: Callable[[int | None], str | None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wrap a transport.

        Args:
            inner: The transport that listens.
            refusal: Return a reason to close this connection or None to accept it.
                The argument is the connecting PID, or None when unavailable.
            clock: Seconds, for the limit on how often a refusal is logged. A refusal
                is logged at most once a second per reason; the next line logged for
                that reason says how many were left out.
        """
        self._inner = inner
        self._refusal = refusal
        self._clock = clock
        self._logged_at: dict[str, float] = {}
        self._left_out: dict[str, int] = {}

    def _log_refusal(self, pid: int | None, reason: str) -> None:
        now = self._clock()
        last = self._logged_at.get(reason)
        if last is not None and now - last < _LOG_INTERVAL_SECONDS:
            self._left_out[reason] = self._left_out.get(reason, 0) + 1
            return
        self._logged_at[reason] = now
        left_out = self._left_out.pop(reason, 0)
        note = (
            f" ({left_out} refusals since the last line were not logged)"
            if left_out
            else ""
        )
        logger.warning("Refused a connection from process %s%s: %s", pid, note, reason)

    async def serve(self, on_connection: ConnectionHandler) -> ServerHandle:
        """Begin accepting connections, handing the allowed ones to `on_connection`.

        Args:
            on_connection: Called with the reader and writer of each allowed connection.

        Returns:
            The inner transport's handle.
        """

        def checked(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> object:
            try:
                pid = peer_pid(writer)
                reason = self._refusal(pid)
                if reason is None and not peer_is_live_if_supported(writer):
                    reason = "the connecting process exited or could not be verified"
            except Exception:
                writer.close()
                raise
            if reason is None:
                return on_connection(reader, writer)
            writer.close()
            self._log_refusal(pid, reason)
            return None

        return await self._inner.serve(checked)
