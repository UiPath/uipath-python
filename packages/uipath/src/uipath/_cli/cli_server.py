import asyncio
import dataclasses
import importlib
import json
import os
import sys
import time
from collections.abc import Iterable, Iterator
from importlib.metadata import entry_points
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

import click
from click.core import ParameterSource

from ._server_contract import (
    RUNTIME_VERSION_ENV,
    IPythonRuntimeServer,
    PythonServerRunJobResult,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
)
from ._supervisor._config import (
    DEFAULT_MAX_JOBS,
    DEFAULT_SPARES,
    MAX_JOBS_ENV,
    SPARES_ENV,
    SUPERVISOR_ENV,
    SupervisorConfig,
    take_worker_environment,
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


def _checked_module_names(names: Iterable[str]) -> Iterator[str]:
    if isinstance(names, (str, bytes)):
        raise TypeError("expected a collection of module names")
    for name in names:
        if not isinstance(name, str) or not name or name.strip() != name:
            raise ValueError(
                "expected a nonempty module name without surrounding spaces"
            )
        yield name


def preload_provider_modules(group: str, *, strict: bool) -> set[str]:
    """Collect module names, requiring a complete list only for the CI check."""
    modules: set[str] = set()
    for provider in entry_points(group=group):
        try:
            names = provider.load()()
            modules.update(_checked_module_names(names) if strict else names)
        except Exception as error:
            if strict:
                raise RuntimeError(
                    f"{group} provider {provider.name} failed: {error}"
                ) from error
            console.warning(f"Failed to load entry point {provider.name}: {error}")
    return modules


def preload_module_names(
    skip: frozenset[str] = frozenset(), *, strict: bool = False
) -> list[str]:
    """The modules the server preloads, sorted, without the skipped ones.

    Args:
        skip: Names of modules to leave out, and of the packages whose submodules
            are left out.
        strict: Fail the preload check if a provider cannot supply its list.
            Server startup logs the failure and continues.

    Returns:
        `DEFAULT_PRELOAD_MODULES` plus the modules returned by every
        `uipath.preload` entry point, sorted.
    """
    modules_to_load: set[str] = set(DEFAULT_PRELOAD_MODULES)
    modules_to_load.update(preload_provider_modules("uipath.preload", strict=strict))

    return sorted(
        module_name
        for module_name in modules_to_load
        if not any(
            module_name == name or module_name.startswith(f"{name}.") for name in skip
        )
    )


def preload_modules(skip: frozenset[str] = frozenset()) -> None:
    """Pre-load modules registered by all uipath packages.

    Args:
        skip: Names of modules to leave out, and of the packages whose submodules
            are left out.
    """
    console.info("Pre-loading modules...")
    start = time.perf_counter()

    for module_name in preload_module_names(skip):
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


@dataclasses.dataclass(frozen=True, kw_only=True)
class _ServerOptions:
    """The values supplied by Click for the server command."""

    client_socket: str | None
    server_socket: str | None
    ipc_pipe: str | None
    port: int | None
    tcp: bool
    supervisor: bool
    max_jobs: int | None
    spares: int | None
    runtime_version: str | None
    check_preload: bool
    as_json: bool
    worker: bool
    fork_template: bool
    control_fd: int | None
    output_socket: str | None
    parent_pid: int | None

    @property
    def explicit_supervisor(self) -> bool:
        source = click.get_current_context().get_parameter_source("supervisor")
        return self.supervisor and source == ParameterSource.COMMANDLINE

    @property
    def http_options(self) -> list[str]:
        return [
            name
            for name, given in (
                ("--client-socket", self.client_socket is not None),
                ("--server-socket", self.server_socket is not None),
                ("--port", self.port is not None),
                ("--tcp", self.tcp),
            )
            if given
        ]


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
@click.option(
    "--supervisor",
    is_flag=True,
    envvar=SUPERVISOR_ENV,
    help="Run each job in a worker process of its own. Serves the IPC channel "
    f"only, so it needs --ipc-pipe (default: off; also switched on by ${SUPERVISOR_ENV}).",
)
@click.option(
    "--max-jobs",
    type=int,
    default=None,
    help="With --supervisor: how many jobs may run at once "
    f"(default: {DEFAULT_MAX_JOBS}; ${MAX_JOBS_ENV}).",
)
@click.option(
    "--spares",
    type=int,
    default=None,
    help="With --supervisor: how many idle workers to keep ready "
    f"(default: {DEFAULT_SPARES}; ${SPARES_ENV}).",
)
@click.option(
    "--runtime-version",
    type=str,
    default=None,
    envvar=RUNTIME_VERSION_ENV,
    help="The version this server reports, and the one a resumed job must have "
    f"started on (default: installed uipath version; ${RUNTIME_VERSION_ENV}).",
)
@click.option(
    "--check-preload",
    is_flag=True,
    help="Check that the preloaded modules leave the fork template fork safe, name "
    "the module that is responsible when they do not, and exit (0: fork safe or "
    "not checked, 1: not fork safe, 2: no result). Linux only.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="With --check-preload: print the report as one JSON object.",
)
@click.option("--worker", is_flag=True, hidden=True)
@click.option("--fork-template", is_flag=True, hidden=True)
@click.option("--control-fd", type=int, default=None, hidden=True)
@click.option("--output-socket", type=str, default=None, hidden=True)
@click.option("--parent-pid", type=int, default=None, hidden=True)
def server(**kwargs: Any) -> None:
    """Serve run/debug/eval over HTTP, uipath-ipc (--ipc-pipe alone), or both."""
    options = _ServerOptions(**kwargs)
    if options.runtime_version:
        os.environ[RUNTIME_VERSION_ENV] = options.runtime_version
    if options.as_json and not options.check_preload:
        raise click.UsageError("--json needs --check-preload")
    if options.check_preload:
        _validate_check_options(options)
        click.get_current_context().exit(_run_preload_check(options.as_json))
    if options.fork_template:
        _start_template(options)
    elif options.worker:
        _start_worker(options)
    elif _use_supervisor(options):
        assert options.ipc_pipe is not None
        _run_supervisor(options.ipc_pipe, options.max_jobs, options.spares)
    else:
        _start_server(options)


def _validate_check_options(options: _ServerOptions) -> None:
    for name, given in (
        ("--supervisor", options.explicit_supervisor),
        ("--worker", options.worker),
        ("--fork-template", options.fork_template),
        ("--ipc-pipe", options.ipc_pipe is not None),
        ("--max-jobs", options.max_jobs is not None),
        ("--spares", options.spares is not None),
        ("--control-fd", options.control_fd is not None),
        ("--output-socket", options.output_socket is not None),
        ("--parent-pid", options.parent_pid is not None),
    ):
        if given:
            raise click.UsageError(f"--check-preload cannot be combined with {name}")
    if http_options := options.http_options:
        raise click.UsageError(
            f"--check-preload cannot be combined with {http_options[0]}"
        )


def _start_template(options: _ServerOptions) -> None:
    if options.control_fd is None:
        raise click.UsageError("--fork-template needs --control-fd")
    if options.worker:
        raise click.UsageError("--fork-template cannot be combined with --worker")
    if options.explicit_supervisor:
        raise click.UsageError("--fork-template cannot be combined with --supervisor")
    if options.http_options:
        raise click.UsageError(
            "--fork-template serves no HTTP: drop --client-socket, "
            "--server-socket, --port and --tcp"
        )
    if not _fork_template_supported():
        raise click.UsageError("--fork-template is supported on Linux only")
    from ._supervisor._template import run_template

    run_template(options.control_fd, options.output_socket, options.parent_pid)


def _start_worker(options: _ServerOptions) -> None:
    if options.explicit_supervisor:
        raise click.UsageError("--worker cannot be combined with --supervisor")
    if not options.ipc_pipe:
        raise click.UsageError("--worker needs --ipc-pipe")
    if options.http_options:
        raise click.UsageError(
            "--worker serves only the pipe: drop --client-socket, "
            "--server-socket, --port and --tcp"
        )
    from . import _ensure_runtime_initialized
    from ._supervisor._worker import run_worker, watch_parent_during_preload

    with watch_parent_during_preload(options.parent_pid):
        _ensure_runtime_initialized()
        preload_modules()
    run_worker(
        options.ipc_pipe,
        parent_pid=options.parent_pid,
        supervisor_pid=options.parent_pid,
    )


def _use_supervisor(options: _ServerOptions) -> bool:
    if not options.supervisor:
        return False
    http_options = options.http_options
    if not options.ipc_pipe:
        reason = "needs --ipc-pipe"
    elif http_options:
        reason = "serves the IPC channel only"
    else:
        return True
    if options.explicit_supervisor:
        if http_options:
            reason = f"{reason}; drop {', '.join(http_options)}"
        raise click.UsageError(f"--supervisor {reason}")
    console.warning(
        f"{SUPERVISOR_ENV} is set but {reason}; "
        "running the server without the supervisor"
    )
    return False


def _start_server(options: _ServerOptions) -> None:
    if options.max_jobs is not None or options.spares is not None:
        console.warning(
            "--max-jobs and --spares are ignored without --supervisor; "
            "running the server without the supervisor"
        )
    from . import _ensure_runtime_initialized
    from ._telemetry import track_command

    _ensure_runtime_initialized()
    track_command("server")(_preload_and_run)(
        options.client_socket,
        options.server_socket,
        options.ipc_pipe,
        options.port,
        options.tcp,
    )


def _run_preload_check(as_json: bool) -> int:
    from ._supervisor._preload_check import (
        PreloadCheckError,
        check_preload,
        format_report,
    )

    try:
        report = check_preload()
    except PreloadCheckError as error:
        click.echo(f"Error: {error}", err=True)
        return 2
    click.echo(
        json.dumps(dataclasses.asdict(report)) if as_json else format_report(report)
    )
    return 0 if report.fork_safe or not report.supported else 1


def _fork_template_supported() -> bool:
    return sys.platform == "linux"


def _run_supervisor(ipc_pipe: str, max_jobs: int | None, spares: int | None) -> None:
    from ._supervisor._app import PipeUnavailable, run_supervisor
    from ._supervisor._pool import WorkerUnavailable

    try:
        config = SupervisorConfig.resolve(ipc_pipe, max_jobs, spares)
        worker_environment = take_worker_environment()
    except ValueError as error:
        raise click.UsageError(str(error)) from None
    if worker_environment:
        config = dataclasses.replace(config, worker_environment=worker_environment)
    try:
        run_supervisor(config)
    except (WorkerUnavailable, PipeUnavailable) as error:
        raise click.ClickException(str(error)) from None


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
