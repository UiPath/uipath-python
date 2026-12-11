"""Start one process and end it together with everything it started."""

import asyncio
import contextlib
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from typing import Any, Protocol, cast

from ._linux_proc import (
    ENDED_STATES,
    parse_start_ticks,
    read_stat,
    read_state_and_start,
    stat_fields,
)

_CLI_ENTRY = "from uipath._cli import cli; cli()"
WORKER_OUTPUT_ENCODING = "utf-8"
_SAVED_ENCODING = "_UIPATH_SERVER_SAVED_PYTHONIOENCODING"
_WORKER_BOOTSTRAP = f"""
import os, sys
saved = os.environ.pop("{_SAVED_ENCODING}", None)
if saved is None:
    os.environ.pop("PYTHONIOENCODING", None)
else:
    os.environ["PYTHONIOENCODING"] = saved
if sys.flags.ignore_environment:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="{WORKER_OUTPUT_ENCODING}", errors=stream.errors)
"""
_KILLED_EXIT_CODE = 137
_SCAN_MAX_AGE_SECONDS = 0.25


def interpreter_options() -> list[str]:
    """Command-line options that start an interpreter configured like this one.

    Returns:
        The options that reproduce `sys.flags`, `sys.warnoptions` and every `-X`
        option of the running interpreter.
    """
    options: list[str] = subprocess._args_from_interpreter_flags()  # type: ignore[attr-defined]
    carried = {
        value.partition("=")[0]
        for flag, value in zip(options, options[1:], strict=False)
        if flag == "-X"
    }
    for key, value in sys._xoptions.items():
        if key not in carried:
            options += ["-X", key if value is True else f"{key}={value}"]
    return options


def worker_entry(env: dict[str, str], entry: str) -> str:
    """Capture UTF-8 from startup, then restore the child environment before import."""
    saved = env.get("PYTHONIOENCODING")
    if saved is not None:
        env[_SAVED_ENCODING] = saved
    else:
        env.pop(_SAVED_ENCODING, None)
    errors = (saved or "").partition(":")[2]
    env["PYTHONIOENCODING"] = WORKER_OUTPUT_ENCODING + (":" + errors if errors else "")
    return _WORKER_BOOTSTRAP + entry


def server_command(
    *server_args: str, extra_environment: Mapping[str, str] | None = None
) -> tuple[list[str], dict[str, str] | None]:
    """Command and environment (None: inherit) that run `uipath server <args>`.

    Args:
        *server_args: Arguments passed to `uipath server`.
        extra_environment: Variables set over the inherited environment.

    Returns:
        The command line and the environment to start it with, or None to inherit.
    """
    executable = sys.executable
    env: dict[str, str] | None = None
    base = getattr(sys, "_base_executable", None)
    # In a Windows venv sys.executable is a launcher that runs the real interpreter
    # as its child, which would leave the caller holding the launcher's handle and pid.
    if (  # pragma: no cover
        sys.platform == "win32"
        and base
        and os.path.normcase(base) != os.path.normcase(sys.executable)
    ):
        executable = base
        env = dict(os.environ)
        env["__PYVENV_LAUNCHER__"] = sys.executable
    if extra_environment:
        from uipath._cli._server_contract import RUNTIME_VERSION_ENV

        env = {**(os.environ if env is None else env), **extra_environment}
        # Child CLI startup reloads the launch directory's .env with override
        # enabled. Give the supervisor's resolved runtime command-line priority.
        version = extra_environment.get(RUNTIME_VERSION_ENV)
        if version and "--runtime-version" not in server_args:
            server_args += ("--runtime-version", version)
    entry = _CLI_ENTRY
    if "--worker" in server_args or "--fork-template" in server_args:
        if env is None:
            env = dict(os.environ)
        entry = worker_entry(env, entry)
    return [
        executable,
        *interpreter_options(),
        "-c",
        entry,
        "server",
        *server_args,
    ], env


def pipe_socket_path(pipe_name: str) -> str | None:
    """The file a pipe's listener binds on POSIX, as `uipath_ipc` builds its path.

    Args:
        pipe_name: The pipe name.

    Returns:
        The socket path, or None where pipes are not socket files.
    """
    if sys.platform == "win32":  # pragma: no cover
        return None
    from uipath_ipc import NamedPipeClientTransport

    path = getattr(NamedPipeClientTransport(pipe_name), "_posix_address", None)
    return None if path is None else str(path)


def remove_stale_pipe(pipe_name: str) -> None:
    """Remove the socket file a killed process left behind for its pipe name.

    Args:
        pipe_name: The pipe name the process listened on.
    """
    path = pipe_socket_path(pipe_name)
    if path is None:
        return
    with contextlib.suppress(OSError):
        os.unlink(path)


def normalize_exit_code(code: int | None) -> int:
    """Map a process exit status to a shell-style exit code.

    Args:
        code: The exit status; negative for a signal, None when unknown.

    Returns:
        1 for None, 128 + N for signal N, otherwise the code itself.
    """
    if code is None:
        return 1
    if code < 0:
        return 128 - code
    return code


_monotonic = time.monotonic
_scan_lock = threading.Condition()
_refresh: object | None = None
_ProcessGroups = dict[int, list[tuple[int, int]]]
_scan: tuple[float, _ProcessGroups] | None = None


def _scan_process_groups() -> _ProcessGroups:
    groups: _ProcessGroups = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            pid = int(name)
            content = read_stat(pid)
            state, _parent, group = stat_fields(content)[:3]
            if state in ENDED_STATES:
                continue
            groups.setdefault(int(group), []).append((pid, parse_start_ticks(content)))
        except (
            FileNotFoundError,
            ProcessLookupError,
            PermissionError,
            IndexError,
            ValueError,
        ):
            continue
    return groups


def forget_process_scan() -> None:
    """Drop the kept scan of `/proc`, so the next `pids()` reads it afresh."""
    global _scan, _refresh
    with _scan_lock:
        _scan = None
        _refresh = None
        _scan_lock.notify_all()


def _process_groups() -> _ProcessGroups:
    global _scan, _refresh
    with _scan_lock:
        # Share a healthy scan, but let a retry take over from a stuck reader.
        if _refresh is not None:
            _scan_lock.wait(timeout=_SCAN_MAX_AGE_SECONDS)
        if _scan is not None and _monotonic() - _scan[0] < _SCAN_MAX_AGE_SECONDS:
            return _scan[1]
        ticket = _refresh = object()

    groups: _ProcessGroups | None = None
    try:
        groups = _scan_process_groups()
        return groups
    finally:
        with _scan_lock:
            # A forced refresh or a newer reader supersedes this scan.
            if _refresh is ticket:
                if groups is not None:
                    _scan = (_monotonic(), groups)
                _refresh = None
                _scan_lock.notify_all()


def process_group_members(leader: int) -> list[int]:
    """The live processes of the group a live leader heads, leader included.

    The scan is reused while it is younger than a fraction of the memory poll
    interval, so sampling many trees reads `/proc` once, not once per tree. A leader
    younger than the scan is not in it, so it is added.

    Args:
        leader: The pid of the process that is also the process group id.

    Returns:
        The pids, leader first.
    """
    children = _process_groups().get(leader, [])
    # A cached PID can have been reassigned to a different job.
    members = [leader]
    for pid, start in children:
        if pid != leader:
            seen = read_state_and_start(pid)
            if seen is not None and seen[0] not in ENDED_STATES and seen[1] == start:
                members.append(pid)
    return members


_own_pids: set[int] = set()
_starting = 0


def is_own_process(pid: int) -> bool:
    """Whether this process starts and waits for the process `pid` itself.

    Args:
        pid: The process id.

    Returns:
        True for a process started by `spawn_tree` whose exit has not been seen yet,
        and for every pid while a process is being started, because its pid is known
        only once its start has completed.
    """
    return _starting > 0 or pid in _own_pids


class ProcessTree(Protocol):
    """A process together with everything it started."""

    pid: int

    def alive(self) -> bool:
        """Whether the first process of the tree is still running."""
        ...

    def pids(self) -> list[int]:
        """The processes of the tree that are alive; empty once it has exited."""
        ...

    def kill(self) -> None:
        """End the process and everything it started; harmless after exit."""
        ...

    async def wait(self, timeout: float) -> int | None:
        """Wait for the process to exit.

        Returns:
            The normalized exit code, or None when the timeout passed first.
        """
        ...

    def close(self) -> None:
        """End whatever is left of the tree and free handles; idempotent."""
        ...


class SpawnedTree(ProcessTree, Protocol):
    """A process tree started by `spawn_tree`."""

    output: asyncio.StreamReader
    exited: asyncio.Future[int]


class _Protocol(asyncio.SubprocessProtocol):
    # asyncio.subprocess.Process.wait() also waits for the output pipe to close,
    # and a child that outlives its parent keeps it open.
    def __init__(self) -> None:
        self.output = asyncio.StreamReader()
        self.exited: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self.transport: asyncio.SubprocessTransport

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast(asyncio.SubprocessTransport, transport)
        pipe = self.transport.get_pipe_transport(1)
        if pipe is not None:
            self.output.set_transport(cast(asyncio.ReadTransport, pipe))

    def pipe_data_received(self, fd: int, data: bytes) -> None:
        self.output.feed_data(data)

    def pipe_connection_lost(self, fd: int, exc: Exception | None) -> None:
        if fd == 1:
            self.output.feed_eof()

    def process_exited(self) -> None:
        if not self.exited.done():
            self.exited.set_result(self.transport.get_returncode() or 0)


class _BaseTree:
    def __init__(
        self, transport: asyncio.SubprocessTransport, protocol: _Protocol
    ) -> None:
        self._transport = transport
        self.exited = protocol.exited
        self.pid: int = transport.get_pid()
        self.output: asyncio.StreamReader = protocol.output
        self.exited.add_done_callback(lambda _: self._on_exit())

    def _on_exit(self) -> None:
        pass

    def alive(self) -> bool:
        return self._transport.get_returncode() is None

    async def wait(self, timeout: float) -> int | None:
        try:
            code = await asyncio.wait_for(asyncio.shield(self.exited), timeout)
        except asyncio.TimeoutError:
            return None
        return normalize_exit_code(code)

    def _release(self) -> None:
        self._transport.close()


if sys.platform == "win32":  # pragma: no cover
    import ctypes
    from ctypes import wintypes

    _CREATE_SUSPENDED = 0x00000004
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_SUSPEND_RESUME = 0x0800
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
    _ERROR_MORE_DATA = 234
    _INITIAL_JOB_PIDS = 64

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    def _job_pid_list(capacity: int) -> Any:
        class JobPidList(ctypes.Structure):
            _fields_ = [
                ("NumberOfAssignedProcesses", wintypes.DWORD),
                ("NumberOfProcessIdsInList", wintypes.DWORD),
                ("ProcessIdList", ctypes.c_size_t * capacity),
            ]

        return JobPidList()

    def _load_kernel32() -> ctypes.WinDLL:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        return kernel32

    def _load_ntdll() -> ctypes.WinDLL:
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        return ntdll

    class _WindowsTree(_BaseTree):
        def __init__(
            self, transport: asyncio.SubprocessTransport, protocol: _Protocol
        ) -> None:
            super().__init__(transport, protocol)
            self._kernel32 = _load_kernel32()
            self._job: int | None = None
            self._process: int | None = None

        def alive(self) -> bool:
            if self._transport.get_returncode() is not None:
                return False
            if self._process is None:
                return True
            code = wintypes.DWORD()
            if not self._kernel32.GetExitCodeProcess(self._process, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE

        def attach(self) -> None:
            """Put the suspended process in a kill-on-close job, then resume it."""
            kernel32 = self._kernel32
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                raise _win_error("create the job object")
            self._job = job
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            if not kernel32.SetInformationJobObject(
                job,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ):
                raise _win_error("configure the job object")
            handle = kernel32.OpenProcess(
                _PROCESS_TERMINATE
                | _PROCESS_SET_QUOTA
                | _PROCESS_SUSPEND_RESUME
                | _PROCESS_QUERY_LIMITED_INFORMATION,
                False,
                self.pid,
            )
            if not handle:
                raise _win_error("open the process")
            self._process = handle
            try:
                if not kernel32.AssignProcessToJobObject(job, handle):
                    raise _win_error("assign the process to the job object")
                if _load_ntdll().NtResumeProcess(handle) < 0:
                    raise OSError("could not resume the process")
            except BaseException:
                self._process = None
                kernel32.CloseHandle(handle)
                raise

        def pids(self) -> list[int]:
            if not self._job or not self.alive():
                return []
            capacity = _INITIAL_JOB_PIDS
            while True:
                listing = _job_pid_list(capacity)
                if self._kernel32.QueryInformationJobObject(
                    self._job,
                    _JOB_OBJECT_BASIC_PROCESS_ID_LIST,
                    ctypes.byref(listing),
                    ctypes.sizeof(listing),
                    None,
                ):
                    return [
                        int(listing.ProcessIdList[index])
                        for index in range(listing.NumberOfProcessIdsInList)
                    ]
                if (
                    ctypes.get_last_error() != _ERROR_MORE_DATA
                    and listing.NumberOfAssignedProcesses <= capacity
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
                capacity = max(listing.NumberOfAssignedProcesses, capacity * 2)

        def kill(self) -> None:
            if self._job:
                self._kernel32.TerminateJobObject(self._job, _KILLED_EXIT_CODE)

        def close(self) -> None:
            job, self._job = self._job, None
            process, self._process = self._process, None
            if job:
                self._kernel32.CloseHandle(job)
            if process:
                self._kernel32.CloseHandle(process)
            self._release()

    def _win_error(step: str) -> OSError:
        error = ctypes.WinError(ctypes.get_last_error())
        return OSError(f"could not {step}: {error}")

    async def spawn_tree(
        command: list[str],
        env: dict[str, str] | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> SpawnedTree:
        """Start a process that is ended together with everything it starts.

        The process starts suspended and runs only once it is in a kill-on-close job
        object, so it cannot start a child outside the job first.

        Args:
            command: The command line.
            env: The environment, or None to inherit.
            pass_fds: Descriptors the process inherits; Windows accepts none.

        Returns:
            The running tree; its `output` carries stdout and stderr merged.

        Raises:
            ValueError: If `pass_fds` is not empty.
            OSError: If the process cannot be started or placed in its job.
        """
        if pass_fds:
            raise ValueError("pass_fds is not supported on Windows")
        transport, protocol = await asyncio.get_running_loop().subprocess_exec(
            _Protocol,
            *command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=_CREATE_SUSPENDED,
        )
        tree: _WindowsTree | None = None
        try:
            tree = _WindowsTree(transport, protocol)
            tree.attach()
        except BaseException:
            transport.kill()
            if tree is not None:
                tree.close()
            else:
                transport.close()
            raise
        return tree

else:
    import select
    import signal

    def _open_pidfd(pid: int) -> int | None:
        if sys.platform == "linux":
            with contextlib.suppress(AttributeError, OSError):
                return os.pidfd_open(pid)
        return None

    class _PosixTree(_BaseTree):
        def __init__(
            self, transport: asyncio.SubprocessTransport, protocol: _Protocol
        ) -> None:
            super().__init__(transport, protocol)
            self._pidfd = _open_pidfd(self.pid)
            seen = read_state_and_start(self.pid) if self._pidfd is None else None
            self._start_ticks = seen[1] if seen else None
            _own_pids.add(self.pid)

        def alive(self) -> bool:
            if self._transport.get_returncode() is not None:
                return False
            # A pidfd stays bound to this process even if asyncio's child
            # watcher has already reaped it and the PID has been reused.
            pidfd = self._pidfd
            if pidfd is not None:
                poller = select.poll()
                poller.register(pidfd, select.POLLIN)
                return not poller.poll(0) and self._transport.get_returncode() is None

            if self._start_ticks is not None:
                seen = read_state_and_start(self.pid)
                if seen is not None:
                    return seen[1] == self._start_ticks and seen[0] not in ENDED_STATES
            if sys.platform != "linux":
                return self._start_ticks is None
            # An unreadable stat is not proof of exit. Check direct parenthood
            # without consuming the exit status that belongs to asyncio.
            try:
                flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
                return os.waitid(os.P_PID, self.pid, flags) is None
            except OSError:
                return False

        def _signal_group(self) -> None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, signal.SIGKILL)

        def _on_exit(self) -> None:
            # asyncio has reaped the process by now.
            _own_pids.discard(self.pid)
            self._signal_group()
            if self._pidfd is not None:
                os.close(self._pidfd)
                self._pidfd = None

        def pids(self) -> list[int]:
            if not self.alive():
                return []
            return process_group_members(self.pid)

        def kill(self) -> None:
            # The group id is the leader's pid, which may be reused once the leader
            # has been reaped. The group is signalled while the leader runs and once
            # more as its exit is seen (_on_exit), never later.
            if self.alive():
                self._signal_group()

        def close(self) -> None:
            self.kill()
            self._release()

    async def spawn_tree(
        command: list[str],
        env: dict[str, str] | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> SpawnedTree:
        """Start a process in its own session, ended together with its group.

        Args:
            command: The command line.
            env: The environment, or None to inherit.
            pass_fds: Descriptors the process inherits.

        Returns:
            The running tree; its `output` carries stdout and stderr merged.

        Raises:
            OSError: If the process cannot be started.
        """
        global _starting
        _starting += 1
        try:
            transport, protocol = await asyncio.get_running_loop().subprocess_exec(
                _Protocol,
                *command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                pass_fds=pass_fds,
                start_new_session=True,
            )
            return _PosixTree(transport, protocol)
        finally:
            _starting -= 1
