import asyncio
import itertools
import os
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

from uipath_ipc import IpcClient, NamedPipeClientTransport

from uipath._cli._server_contract import IPythonRuntimeServer

T = TypeVar("T")

HEAVY = (
    "aiohttp",
    "uipath._cli._server_core",
    "uipath._cli.cli_server_ipc",
    "uipath._cli._telemetry",
    "uipath._cli.cli_run",
    "uipath._cli.cli_debug",
    "uipath._cli.cli_eval",
)

_pipe_counter = itertools.count(1)


def unique_pipe(prefix: str = "uipath-test") -> str:
    return f"{prefix}-{os.getpid()}-{next(_pipe_counter)}"


async def with_proxy(
    pipe_name: str, fn: Callable[[Any], Awaitable[T]], timeout: float = 30.0
) -> T:
    deadline = time.monotonic() + timeout
    while True:
        client = IpcClient(transport=NamedPipeClientTransport(pipe_name))
        try:
            proxy: Any = client.get_proxy(IPythonRuntimeServer)  # type: ignore[type-abstract]
            await proxy.Register()
        except Exception:
            await client.aclose()
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.05)
            continue
        try:
            return await fn(proxy)
        finally:
            await client.aclose()


def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_uint32()
        kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return code.value == 259
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("State:"):
                    return "Z" not in line.split()[1]
    except OSError:
        return False
    return True


async def gone(pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while pid_alive(pid):
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


async def read_pid(path: Path, timeout: float = 10.0) -> int:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return int(path.read_text())
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"no pid in {path}") from None
            await asyncio.sleep(0.05)


class FakeTree:
    """A `ProcessTree` without a process: it "exits" when told to."""

    def __init__(self, pid: int = 4242, survives_kill: bool = False) -> None:
        self.pid = pid
        self.survives_kill = survives_kill
        self.killed = False
        self.closed = False
        self._code: int | None = None
        self._exited = asyncio.Event()

    def alive(self) -> bool:
        return self._code is None

    def kill(self) -> None:
        self.killed = True
        if not self.survives_kill:
            self.exit(137)

    def exit(self, code: int) -> None:
        if self._code is None:
            self._code = code
        self._exited.set()

    async def wait(self, timeout: float) -> int | None:
        try:
            await asyncio.wait_for(self._exited.wait(), timeout)
        except asyncio.TimeoutError:
            return None
        return self._code

    def close(self) -> None:
        self.closed = True


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)
