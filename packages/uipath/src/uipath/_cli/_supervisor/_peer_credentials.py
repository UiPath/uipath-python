"""Read the process identity recorded by Linux for a Unix socket."""

import asyncio
import errno
import os
import select
import socket
import struct
import sys

_UCRED = struct.Struct("iII")  # pid_t, uid_t, gid_t
# Linux asm-generic/socket.h. Some architectures use different option numbers.
_SO_PEERPIDFD = getattr(socket, "SO_PEERPIDFD", 77 if socket.SOL_SOCKET == 1 else None)


def peer_pid(writer: asyncio.StreamWriter) -> int | None:
    """Return the connecting process's PID when Linux can identify it.

    Args:
        writer: The writer of an accepted connection.

    Returns:
        The peer PID at connect time, or None if unavailable.
    """
    if sys.platform != "linux":
        return None
    sock = writer.get_extra_info("socket")
    if sock is None or sock.family != socket.AF_UNIX:
        return None
    try:
        credentials = sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size
        )
        pid = int(_UCRED.unpack(credentials)[0])
    except (OSError, struct.error):
        return None
    return pid if pid > 0 else None


def peer_is_live_if_supported(writer: asyncio.StreamWriter) -> bool:
    """Check the original connector *after* deciding whether to accept its PID.

    A PID opened by number could now refer to another process. SO_PEERPIDFD
    identifies the connector even if another process kept its socket open.

    Args:
        writer: The writer of the accepted connection.

    Returns:
        True for a live connector or a system without SO_PEERPIDFD support.
    """
    if sys.platform != "linux" or _SO_PEERPIDFD is None:
        return True
    sock = writer.get_extra_info("socket")
    if sock is None:
        return False
    try:
        pidfd = sock.getsockopt(socket.SOL_SOCKET, _SO_PEERPIDFD)
    except OSError as error:
        return error.errno == errno.ENOPROTOOPT
    try:
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        return not poller.poll(0)
    except OSError:
        return False
    finally:
        os.close(pidfd)
