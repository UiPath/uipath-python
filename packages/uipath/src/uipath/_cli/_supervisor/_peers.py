"""Telling who is at the other end of a unix socket, and who is inside the server (Linux)."""

import asyncio
import logging
import os
import socket
import struct
import sys
import time
from collections.abc import Callable
from typing import Literal

from uipath_ipc.transport.base import ConnectionHandler, ServerHandle, ServerTransport

from ._linux_proc import read_stat, stat_fields

logger = logging.getLogger(__name__)

Ancestry = Literal["inside", "outside", "unknown"]

_PR_SET_CHILD_SUBREAPER = 36
_PEER_CREDENTIALS_BYTES = 12
_MAX_PARENT_STEPS = 64
_MAX_WALKS = 3
_PARENT_FIELD = 1
_LOG_INTERVAL_SECONDS = 1.0


def peer_pid(writer: asyncio.StreamWriter) -> int | None:
    """The pid of the process at the other end of a unix socket.

    Args:
        writer: The writer of an accepted connection.

    Returns:
        The pid the kernel recorded when the peer connected; None where it cannot be
        read: another platform, another kind of socket, or an error.
    """
    if sys.platform != "linux":
        return None
    sock = writer.get_extra_info("socket")
    if sock is None or sock.family != socket.AF_UNIX:
        return None
    try:
        credentials = sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, _PEER_CREDENTIALS_BYTES
        )
        return int(struct.unpack("3i", credentials)[0])
    except (OSError, struct.error):
        return None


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


def reap_adopted(own: Callable[[int], bool]) -> int:
    """Reap ended child processes this process did not start itself.

    Args:
        own: Tells whether a pid belongs to a process this process starts and waits
            for itself; such a process is left alone.

    Returns:
        How many processes were reaped.
    """
    if sys.platform != "linux":
        return 0
    me = os.getpid()
    reaped = 0
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            fields = stat_fields(read_stat(pid))
            if fields[0] != "Z" or int(fields[_PARENT_FIELD]) != me or own(pid):
                continue
            done, _ = os.waitpid(pid, os.WNOHANG)
        except (OSError, ValueError, IndexError):
            continue
        if done == pid:
            reaped += 1
    return reaped


class PeerCheckedTransport(ServerTransport):
    """Serves another transport's connections, closing those whose peer is not allowed."""

    def __init__(
        self,
        inner: ServerTransport,
        allowed: Callable[[int | None], bool],
        describe: str | Callable[[int | None], str],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wrap a transport.

        Args:
            inner: The transport that listens.
            allowed: Tells whether the process with this pid, or None when it cannot
                be read, may use the connection.
            describe: Why a connection is refused, for the log; a function receives
                the peer's pid and is called right after `allowed` refused it.
            clock: Seconds, for the limit on how often a refusal is logged. A refusal
                is logged at most once a second per reason; the next line logged for
                that reason says how many were left out.
        """
        self._inner = inner
        self._allowed = allowed
        self._describe = describe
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
            pid = peer_pid(writer)
            if self._allowed(pid):
                return on_connection(reader, writer)
            reason = self._describe(pid) if callable(self._describe) else self._describe
            self._log_refusal(pid, reason)
            writer.close()
            return None

        return await self._inner.serve(checked)
