import asyncio
import importlib
import os
import sys
import time
from importlib.metadata import entry_points
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

import click

from ._server_contract import (
    IPythonRuntimeServer,
    PythonServerRunJobResult,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
)
from ._utils._console import ConsoleLogger

if TYPE_CHECKING:
    from aiohttp import web

__all__ = [
    "server",
    "IPythonRuntimeServer",
    "PythonRuntimeService",  # noqa: F822  (resolved lazily by __getattr__)
    "PythonServerRunJobResult",
    "PythonServerRunRequest",
    "PythonServerStopJobRequest",
    "start_ipc_server",
]

_HTTP_NAMES = frozenset(
    {
        "send_ack",
        "handle_health",
        "handle_start",
        "handle_stop",
        "host_validation_middleware",
        "ALLOWED_HOSTS",
        "generate_socket_path",
        "get_field",
    }
)


def __getattr__(name: str) -> Any:
    if name in _HTTP_NAMES:
        from . import _server_http

        return getattr(_server_http, name)
    if name == "PythonRuntimeService":
        from .cli_server_ipc import PythonRuntimeService

        return PythonRuntimeService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


console = ConsoleLogger()

IS_WINDOWS = sys.platform == "win32"

SOCKET_ENV_VAR = "UIPATH_SERVER_SOCKET"
DEFAULT_SOCKET_PATH = "/tmp/uipath-server.sock"
DEFAULT_PORT = 8765


DEFAULT_PRELOAD_MODULES = [
    # Network/async - slowest to load
    "pysignalr.client",
    "socketio",
    "httpx",
    # Validation/serialization
    "pydantic",
    "pydantic_function_models",
    # CLI/UI
    "click",
    "rich",
]


def preload_modules() -> None:
    """Pre-load modules registered by all uipath packages."""
    console.info("Pre-loading modules...")
    start = time.perf_counter()

    modules_to_load: set[str] = set(DEFAULT_PRELOAD_MODULES)

    for ep in entry_points(group="uipath.preload"):
        try:
            get_modules = ep.load()
            modules_to_load.update(get_modules())
        except Exception as e:
            console.warning(f"Failed to load entry point {ep.name}: {e}")

    for module_name in modules_to_load:
        if module_name in sys.modules:
            continue
        try:
            # find_spec raises ModuleNotFoundError when a parent package is missing
            if find_spec(module_name) is None:
                continue
            importlib.import_module(module_name)
            console.success(f"Pre-loaded module: {module_name}")
        except ImportError as e:
            console.warning(f"Failed to load {module_name}: {e}")

    elapsed = time.perf_counter() - start
    console.success(f"Modules pre-loaded in {elapsed:.2f}s")


def create_app() -> "web.Application":
    """Create the aiohttp application."""
    from . import _server_http

    return _server_http.create_app()


async def start_unix_server(
    ack_socket_path: str, server_socket_path: str | None = None
) -> None:
    """Start Unix domain socket HTTP server."""
    from . import _server_http

    await _server_http.start_unix_server(ack_socket_path, server_socket_path)


async def start_tcp_server(host: str, port: int) -> None:
    """Start TCP HTTP server (Windows fallback)."""
    from . import _server_http

    await _server_http.start_tcp_server(host, port)


async def start_ipc_server(pipe_name: str) -> None:
    """Serve the uipath-ipc channel on the named pipe."""
    from .cli_server_ipc import start_ipc_server as _start_ipc_server

    await _start_ipc_server(pipe_name)


# The uipath-ipc transport (contract, DTOs, service, ``start_ipc_server``) lives
# in ``cli_server_ipc``. ``--ipc-pipe`` alone serves it alone; with any HTTP option it
# is served alongside HTTP. Older servers served HTTP only; the .NET Handler copes.


# --------------------------------------------------------------------------- #
# CLI                                                                         #
# --------------------------------------------------------------------------- #


@click.command()
@click.option(
    "--client-socket",
    type=str,
    default=None,
    help=f"Unix socket to send the ready ACK to (default: ${SOCKET_ENV_VAR} "
    f"or {DEFAULT_SOCKET_PATH}).",
)
@click.option(
    "--server-socket",
    type=str,
    default=None,
    help="Unix socket the HTTP server listens on (default: auto-generated in tmp).",
)
@click.option(
    "--ipc-pipe",
    type=str,
    default=None,
    help="Named pipe for the uipath-ipc channel. Given alone, only uipath-ipc is "
    "served: no HTTP listener and no ready ACK. Given with any HTTP option, HTTP is "
    "served as well.",
)
@click.option(
    "--port",
    type=int,
    default=None,
    help=f"TCP port, used on Windows or with --tcp (default: {DEFAULT_PORT}).",
)
@click.option(
    "--tcp",
    is_flag=True,
    help="Force TCP mode even on Unix systems.",
)
@click.option("--worker", is_flag=True, hidden=True)
def server(
    client_socket: str | None,
    server_socket: str | None,
    ipc_pipe: str | None,
    port: int | None,
    tcp: bool,
    worker: bool,
) -> None:
    """Serve run/debug/eval over HTTP, uipath-ipc (--ipc-pipe alone), or both."""
    from . import _ensure_runtime_initialized

    if worker:
        if not ipc_pipe:
            raise click.UsageError("--worker needs --ipc-pipe")
        if any(
            (
                client_socket is not None,
                server_socket is not None,
                port is not None,
                tcp,
            )
        ):
            raise click.UsageError(
                "--worker serves only the pipe: drop --client-socket, "
                "--server-socket, --port and --tcp"
            )
        from ._supervisor._worker import run_worker

        _ensure_runtime_initialized()
        preload_modules()
        run_worker(ipc_pipe)
        return
    from ._telemetry import track_command

    _ensure_runtime_initialized()
    track_command("server")(_preload_and_run)(
        client_socket, server_socket, ipc_pipe, port, tcp
    )


def _preload_and_run(
    client_socket: str | None,
    server_socket: str | None,
    ipc_pipe: str | None,
    port: int | None,
    tcp: bool,
) -> None:
    preload_modules()
    _run_server(client_socket, server_socket, ipc_pipe, port, tcp)


async def _serve(
    ack_socket_path: str,
    server_socket: str | None,
    ipc_pipe: str | None,
    port: int,
    use_tcp: bool,
    serve_http: bool = True,
) -> None:
    """Run the HTTP channel unless told not to, plus uipath-ipc when a pipe is named."""
    from ._server_core import _state

    _state.init()

    tasks: list[Any] = []
    if serve_http:
        tasks.append(
            start_tcp_server("127.0.0.1", port)
            if use_tcp
            else start_unix_server(ack_socket_path, server_socket)
        )

    # IPC is opt-in and independent of the HTTP socket: it is served only when an
    # explicit pipe name is given, which both sides agree on out of band (the .NET
    # peer connects to the same name it passed — no derivation from the HTTP socket).
    if ipc_pipe:
        tasks.append(start_ipc_server(ipc_pipe))

    await asyncio.gather(*tasks)


def _run_server(
    client_socket: str | None,
    server_socket: str | None,
    ipc_pipe: str | None,
    port: int | None,
    tcp: bool,
) -> None:
    """Drive ``_serve`` on the right event loop for the platform."""
    # Any HTTP option means the caller expects the HTTP channel (and, on Unix, its ACK).
    serve_http = not ipc_pipe or any(
        (client_socket is not None, server_socket is not None, port is not None, tcp)
    )
    use_tcp = IS_WINDOWS or tcp
    ack_socket_path = (
        client_socket or os.environ.get(SOCKET_ENV_VAR) or DEFAULT_SOCKET_PATH
    )
    coro = _serve(
        ack_socket_path,
        server_socket,
        ipc_pipe,
        port or DEFAULT_PORT,
        use_tcp,
        serve_http,
    )
    try:
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
                runner.run(coro)
        else:
            asyncio.run(coro)
    except KeyboardInterrupt:
        console.info("Shutting down")
