"""Read the process identity recorded by Linux for a Unix socket."""

import asyncio
import socket
import struct
import sys

_UCRED = struct.Struct("iII")  # pid_t, uid_t, gid_t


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
