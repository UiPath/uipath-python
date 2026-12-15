"""How much private memory a set of processes holds."""

import sys
from collections.abc import Iterable

MEMORY_POLL_SECONDS = 0.5

_KIB = 1024
_ROLLUP_FIELDS = ("Private_Clean:", "Private_Dirty:", "Private_Hugetlb:")


def memory_supported() -> bool:
    """Whether the private memory of a process can be measured here."""
    return sys.platform == "win32" or sys.platform.startswith("linux")


def private_bytes(pids: Iterable[int]) -> int | None:
    """Sum the private memory of processes.

    Args:
        pids: The processes to measure.

    Returns:
        The total in bytes, or None if no measurement is available. Processes
        that have exited count as zero. Unreadable processes are skipped.
    """
    if not memory_supported():
        return None
    measurements = [
        value for pid in pids if (value := _private_bytes_of(pid)) is not None
    ]
    return sum(measurements) if measurements else None


def _kib_total(text: str, fields: tuple[str, ...]) -> int:
    total = 0
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] in fields:
            total += int(parts[1])
    return total * _KIB


def _read_proc(pid: int, name: str) -> str:
    with open(f"/proc/{pid}/{name}", encoding="latin-1") as handle:
        return handle.read()


def _linux_private_bytes(pid: int) -> int | None:
    # RssAnon in status includes pages shared with the preload template.
    for name in ("smaps_rollup", "smaps"):
        try:
            return _kib_total(_read_proc(pid, name), _ROLLUP_FIELDS)
        except (FileNotFoundError, ProcessLookupError):
            if name == "smaps":
                return 0
        except (OSError, ValueError, IndexError):
            continue
    return None


if sys.platform == "win32":  # pragma: no cover
    import ctypes
    from ctypes import wintypes

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259

    class _ProcessMemoryCountersEx(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    def _load_kernel32() -> ctypes.WinDLL:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        return kernel32

    _kernel32 = _load_kernel32()

    def _private_bytes_of(pid: int) -> int | None:
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # ERROR_INVALID_PARAMETER means the PID has already gone.
            return 0 if ctypes.get_last_error() == 87 else None
        try:
            exit_code = wintypes.DWORD()
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return None
            if exit_code.value != _STILL_ACTIVE:
                return 0
            counters = _ProcessMemoryCountersEx()
            counters.cb = ctypes.sizeof(counters)
            if not _kernel32.K32GetProcessMemoryInfo(
                handle, ctypes.byref(counters), counters.cb
            ):
                return None
            return int(counters.PrivateUsage)
        finally:
            _kernel32.CloseHandle(handle)

else:

    def _private_bytes_of(pid: int) -> int | None:
        return _linux_private_bytes(pid)
