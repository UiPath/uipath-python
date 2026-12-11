"""Telling who is at the other end of a unix socket, and who is inside the server (Linux)."""

import asyncio
import logging
import os
import socket
import struct
import sys
from collections.abc import Callable

from uipath_ipc.transport.base import ConnectionHandler, ServerHandle, ServerTransport

from ._linux_proc import read_stat, stat_fields

logger = logging.getLogger(__name__)

_PR_SET_CHILD_SUBREAPER = 36
_PEER_CREDENTIALS_BYTES = 12
_MAX_PARENT_STEPS = 64
_PARENT_FIELD = 1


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


def is_descendant(pid: int, ancestor: int) -> bool:
    """Whether `pid` is `ancestor` or has it among its parents (Linux `/proc`).

    Args:
        pid: The process to look at.
        ancestor: The process it may descend from.

    Returns:
        True when walking up the parent pids from `pid` reaches `ancestor`; False when
        it reaches pid 1 first, when the walk is longer than 64 steps, or when a
        process on the way cannot be read.
    """
    current = pid
    for _ in range(_MAX_PARENT_STEPS):
        if current == ancestor:
            return True
        if current <= 1:
            return False
        try:
            current = int(stat_fields(read_stat(current))[_PARENT_FIELD])
        except (OSError, ValueError, IndexError):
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
        describe: str,
    ) -> None:
        """Wrap a transport.

        Args:
            inner: The transport that listens.
            allowed: Tells whether the process with this pid, or None when it cannot
                be read, may use the connection.
            describe: Why a connection is refused, for the log.
        """
        self._inner = inner
        self._allowed = allowed
        self._describe = describe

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
            logger.warning(
                "Refused a connection from process %s: %s", pid, self._describe
            )
            writer.close()
            return None

        return await self._inner.serve(checked)
