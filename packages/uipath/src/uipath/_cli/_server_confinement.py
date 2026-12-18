"""Confines a process to a set of paths with Linux Landlock ABI 3 or later."""

import os
import posixpath
import stat
import sys
from collections.abc import Iterable, Sequence
from typing import Any

from ._server_contract import PythonServerRunRequest

__all__ = [
    "MIN_LANDLOCK_ABI",
    "ConfinementUnavailable",
    "confine",
    "confinement_paths",
    "landlock_abi",
    "thread_count",
]

# ABI 3 is the first version that can restrict file truncation.
MIN_LANDLOCK_ABI = 3

_SYSCALL_CREATE_RULESET = 444
_SYSCALL_ADD_RULE = 445
_SYSCALL_RESTRICT_SELF = 446
_CREATE_RULESET_VERSION = 1 << 0
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_EXECUTE = 1 << 0
_WRITE_FILE = 1 << 1
_READ_FILE = 1 << 2
_READ_DIR = 1 << 3
_REFER = 1 << 13
_TRUNCATE = 1 << 14
_ABI_1_RIGHTS = (1 << 13) - 1
_WRITABLE_RIGHTS = _ABI_1_RIGHTS | _REFER | _TRUNCATE
_IOCTL_DEV = 1 << 15
_IOCTL_DEV_ABI = 5
_READ_RIGHTS = _EXECUTE | _READ_FILE | _READ_DIR
_FILE_RIGHTS = _EXECUTE | _WRITE_FILE | _READ_FILE | _TRUNCATE

_SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
_SCOPE_SIGNAL = 1 << 1
_SCOPE_ABI = 6
_SCOPE_ATTRIBUTE_BYTES = 24
_FILE_SYSTEM_ATTRIBUTE_BYTES = 8

# Directory rules cover the whole subtree. Grant individual system configuration
# files and let _certificate_paths select the interpreter's trust store.
_SYSTEM_READABLE = (
    "/usr",
    "/lib",
    "/lib32",
    "/lib64",
    "/bin",
    "/sbin",
    "/etc/ld.so.cache",
    "/etc/nsswitch.conf",
    "/etc/host.conf",
    "/etc/gai.conf",
    "/etc/resolv.conf",
    "/etc/hosts",
    "/etc/services",
    "/etc/protocols",
    "/etc/localtime",
    "/etc/timezone",
    "/etc/mime.types",
    "/etc/os-release",
    "/etc/ssl/openssl.cnf",
    "/etc/pki/tls/openssl.cnf",
    "/sys/fs/cgroup",
    "/sys/devices/system/cpu",
    "/dev/urandom",
    "/dev/random",
    "/dev/zero",
)
_SYSTEM_WRITABLE = ("/dev/null",)
_CERTIFICATE_DIRECTORY = "/etc/ssl/certs"


class ConfinementUnavailable(RuntimeError):
    """Raised with the reason a job cannot be confined here."""


def _libc() -> Any:
    import ctypes

    return ctypes.CDLL(None, use_errno=True)


def _error_text() -> str:
    import ctypes

    return os.strerror(ctypes.get_errno())


def landlock_abi() -> int:
    """The kernel's Landlock version; 0 when there is none or the platform is not Linux."""
    if sys.platform != "linux":
        return 0
    try:
        version = int(
            _libc().syscall(_SYSCALL_CREATE_RULESET, None, 0, _CREATE_RULESET_VERSION)
        )
    except (OSError, AttributeError):
        return 0
    return max(version, 0)


def thread_count() -> int:
    """The number of threads of this process (Linux: entries of /proc/self/task)."""
    if sys.platform == "linux":
        return len(os.listdir("/proc/self/task"))
    import threading

    return threading.active_count()


def _existing(paths: Iterable[str | None]) -> list[str]:
    return list(
        dict.fromkeys(
            p
            for p in paths
            if p and (os.path.isabs(p) or posixpath.isabs(p)) and os.path.exists(p)
        )
    )


def _certificate_paths() -> list[str | None]:
    import ssl

    defaults = ssl.get_default_verify_paths()
    return [os.path.realpath(_CERTIFICATE_DIRECTORY), defaults.cafile, defaults.capath]


def _interpreter_paths() -> list[str | None]:
    return [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
        os.path.realpath(sys.executable),
        *sys.path,
    ]


def confinement_paths(request: PythonServerRunRequest) -> tuple[list[str], list[str]]:
    """The paths a confined job may read, and those it may also write.

    Readable: the system and interpreter directories, the certificate store, and what
    the typed job names (``packageDirectory``, ``governanceDirectory``, ``sslCertFile``,
    ``sslCertDir``, an absolute ``configPath`` and ``readablePaths``). Writable: the
    request's ``workingDirectory``, the job's ``jobWorkingDirectory``, ``writablePaths``
    and ``/dev/null``. Duplicates and paths that do not exist are left out.

    Args:
        request: The request of the job to confine.

    Returns:
        The readable paths and the writable paths.
    """
    # Nothing here comes from the job's variables: they are merged into the job's
    # environment, so a path read from there would let a job widen its rule set. The
    # interpreter's search path and the certificate locations are those of the server
    # process, which this runs in before the job's environment is applied. A string that
    # is not an absolute path makes no rule: it would resolve against the worker's
    # directory, not the job's.
    job = request.job
    readable: list[str | None] = [
        *_SYSTEM_READABLE,
        *_interpreter_paths(),
        *_certificate_paths(),
    ]
    writable: list[str | None] = [request.workingDirectory, *_SYSTEM_WRITABLE]
    if job is not None:
        readable += [
            job.packageDirectory,
            job.governanceDirectory,
            job.sslCertFile,
            job.sslCertDir,
            *(job.readablePaths or []),
        ]
        if job.configPath and (
            os.path.isabs(job.configPath) or posixpath.isabs(job.configPath)
        ):
            readable.append(job.configPath)
        writable += [job.jobWorkingDirectory, *(job.writablePaths or [])]
    return _existing(readable), _existing(writable)


def confine(readable: Sequence[str], writable: Sequence[str]) -> None:
    """Restrict this process to the given paths.

    After this call the calling thread, every thread it creates and every child
    process can touch only the readable paths (read and execute) and the writable
    paths. From ABI 5 no path grant includes device control. From ABI 6 the process can signal
    only processes inside its own rule set and connect only to abstract unix sockets
    inside it. The restriction cannot be undone, and a thread that exists already is
    not restricted, so the process must have exactly one thread. A path that cannot be
    opened is skipped.

    Args:
        readable: Paths the process may read and execute.
        writable: Paths the process may also write.

    Raises:
        ConfinementUnavailable: When the kernel lacks Landlock ABI 3, when the process
            has more than one thread, or when a system call fails.
    """
    abi = landlock_abi()
    if abi < MIN_LANDLOCK_ABI:
        raise ConfinementUnavailable(
            f"File confinement requires Landlock ABI {MIN_LANDLOCK_ABI} or later "
            f"(detected {abi})"
        )
    threads = thread_count()
    if threads != 1:
        raise ConfinementUnavailable(
            f"Confinement needs a process with one thread; this one has {threads} threads"
        )
    _restrict(abi, readable, writable)


def _restrict(abi: int, readable: Sequence[str], writable: Sequence[str]) -> None:
    if sys.platform != "linux":
        raise ConfinementUnavailable("Landlock is available on Linux only")
    import ctypes

    libc = _libc()
    # Device control is separate from reading or writing a path. Handle the
    # right when the kernel supports it and omit it from every grant.
    handled = _WRITABLE_RIGHTS
    if abi >= _IOCTL_DEV_ABI:
        handled |= _IOCTL_DEV
    if abi >= _SCOPE_ABI:
        attribute: Any = (ctypes.c_uint64 * 3)(
            handled, 0, _SCOPE_ABSTRACT_UNIX_SOCKET | _SCOPE_SIGNAL
        )
        size = _SCOPE_ATTRIBUTE_BYTES
    else:
        attribute = ctypes.c_uint64(handled)
        size = _FILE_SYSTEM_ATTRIBUTE_BYTES
    ruleset = libc.syscall(_SYSCALL_CREATE_RULESET, ctypes.byref(attribute), size, 0)
    if ruleset < 0:
        raise ConfinementUnavailable(f"landlock_create_ruleset failed: {_error_text()}")
    try:
        for paths, rights in ((readable, _READ_RIGHTS), (writable, _WRITABLE_RIGHTS)):
            for path in paths:
                _allow(libc, ruleset, path, rights)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0:
            raise ConfinementUnavailable(f"prctl(no_new_privs) failed: {_error_text()}")
        if libc.syscall(_SYSCALL_RESTRICT_SELF, ruleset, 0) < 0:
            raise ConfinementUnavailable(
                f"landlock_restrict_self failed: {_error_text()}"
            )
    finally:
        os.close(ruleset)


def _check_open_grant(descriptor: int, expected: str) -> None:
    """Recheck the opened object before adding its descriptor to the ruleset."""
    try:
        target = os.readlink(f"/proc/self/fd/{descriptor}")
    except OSError as error:
        raise ConfinementUnavailable("Cannot verify the opened grant") from error
    if target != expected:
        raise ConfinementUnavailable("The grant changed while it was being opened")
    if target in ("/", "/proc") or target.startswith("/proc/"):
        raise ConfinementUnavailable("The opened grant is outside the allowed paths")


def _allow(libc: Any, ruleset: int, path: str, rights: int) -> None:
    if sys.platform != "linux":
        raise ConfinementUnavailable("Landlock is available on Linux only")
    import ctypes

    class PathBeneath(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    expected = os.path.realpath(path)
    try:
        descriptor = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return
    try:
        _check_open_grant(descriptor, expected)
        allowed = (
            rights
            if stat.S_ISDIR(os.fstat(descriptor).st_mode)
            else rights & _FILE_RIGHTS
        )
        rule = PathBeneath(allowed, descriptor)
        if (
            libc.syscall(
                _SYSCALL_ADD_RULE, ruleset, _RULE_PATH_BENEATH, ctypes.byref(rule), 0
            )
            < 0
        ):
            raise ConfinementUnavailable(
                f"landlock_add_rule failed for {path}: {_error_text()}"
            )
    finally:
        os.close(descriptor)
