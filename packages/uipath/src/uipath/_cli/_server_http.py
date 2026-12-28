import asyncio
import contextlib
import json
import os
import socket
import sys
import tempfile
from collections.abc import Iterator
from typing import Any

from aiohttp import ClientSession, UnixConnector, web

from ._server_contract import valid_resume_version
from ._server_core import (
    COMMANDS,
    _run_command_isolated,
    _state,
    parse_args,
    stop_execution,
)
from ._utils._console import ConsoleLogger

console = ConsoleLogger()


def generate_socket_path(directory: str | None = None) -> str:
    """Generate a unique socket path for the HTTP server to listen on."""
    return os.path.join(
        directory or tempfile.gettempdir(), f"uipath-server-{os.getpid()}.sock"
    )


def get_field(message: dict[str, Any], *keys: str) -> Any:
    """Get a field from message, trying multiple key variations."""
    for key in keys:
        if key in message:
            return message[key]
    return None


# --------------------------------------------------------------------------- #
# HTTP transport (default) — aiohttp over a Unix socket / TCP, with ready-ACK  #
# --------------------------------------------------------------------------- #


async def send_ack(ack_socket_path: str, server_socket_path: str) -> None:
    """Send acknowledgment via HTTP POST to the ack socket."""
    ack_message: dict[str, str] = {
        "status": "ready",
        "socket": server_socket_path,
    }

    conn = UnixConnector(path=ack_socket_path)
    try:
        async with ClientSession(connector=conn) as session:
            async with session.post(
                "http://localhost/api/python/ack",  # placeholder URL for Unix socket
                json=ack_message,
            ) as response:
                if response.status == 200:
                    console.success(f"Sent ack to {ack_socket_path}")
                else:
                    console.error(f"Ack failed with status {response.status}")
                    raise RuntimeError(f"Ack failed: {response.status}")
    except Exception as e:
        console.error(f"Failed to send ack to {ack_socket_path}: {e}")
        raise


async def handle_health(request: web.Request) -> web.Response:
    """Handle GET /health endpoint."""
    return web.Response(text="OK", status=200)


async def handle_start(request: web.Request) -> web.Response:
    """Handle POST /jobs/{job_key}/start — runs a job via the shared core."""
    job_key = request.match_info.get("job_key")
    if not job_key:
        return web.json_response(
            {"success": False, "error": "Missing job_key"},
            status=400,
        )

    try:
        message = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        message = None
    if not isinstance(message, dict):
        return web.json_response(
            {"success": False, "error": "Invalid JSON"},
            status=400,
        )

    command_name = get_field(message, "command", "Command")
    if not isinstance(command_name, str):
        return web.json_response(
            {"success": False, "error": "Missing or invalid field: 'command'"},
            status=400,
        )

    args = parse_args(get_field(message, "args", "Args"))
    env_vars = get_field(message, "environmentVariables", "EnvironmentVariables")
    working_dir = get_field(message, "workingDirectory", "WorkingDirectory")

    if env_vars is not None and not isinstance(env_vars, dict):
        return web.json_response(
            {
                "success": False,
                "error": "Invalid field: 'environmentVariables' must be a dict",
            },
            status=400,
        )
    env_vars = env_vars or {}

    cmd = COMMANDS.get(command_name)
    if cmd is None:
        return web.json_response(
            {"success": False, "error": f"Unknown command: {command_name}"},
            status=400,
        )

    resume_version = get_field(message, "resumeVersion", "ResumeVersion")
    if not valid_resume_version(resume_version):
        return web.json_response(
            {
                "success": False,
                "error": "Invalid field: 'resumeVersion' must be an int",
            },
            status=400,
        )

    console.info(f"Starting job {job_key}: {command_name} {args}")

    result = await _run_command_isolated(
        cmd,
        args,
        env_vars,
        working_dir,
        job_key=job_key,
        resume_version=resume_version,
    )

    # The .NET peer decides success from ``exitCode`` alone and defaults a missing one to 0.
    exit_code = result["ExitCode"]
    if result["Unexpected"]:
        return web.json_response(
            {
                "success": False,
                "job_key": job_key,
                "exitCode": exit_code,
                "error": result["Error"],
            },
            status=500,
        )
    if result.get("ClientError"):
        # Request-shaped failure (e.g. bad working directory) — 4xx, not 200.
        return web.json_response(
            {
                "success": False,
                "job_key": job_key,
                "exitCode": exit_code,
                "error": result["Error"],
            },
            status=400,
        )
    if exit_code == 0:
        return web.json_response(
            {
                "success": True,
                "job_key": job_key,
                "exitCode": exit_code,
                "result": result["Result"],
            }
        )
    return web.json_response(
        {
            "success": False,
            "job_key": job_key,
            "exitCode": exit_code,
            "error": result["Error"],
        }
    )


async def handle_stop(request: web.Request) -> web.Response:
    """Handle POST /jobs/{job_key}/stop — 200 with whether it no longer runs."""
    job_key = request.match_info.get("job_key")
    if not job_key:
        return web.json_response(
            {"success": False, "error": "Missing job_key"}, status=400
        )

    message: Any = {}
    if request.can_read_body:
        try:
            message = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            message = None
    if not isinstance(message, dict):
        return web.json_response(
            {"success": False, "error": "Invalid JSON"}, status=400
        )

    resume_version = get_field(message, "resumeVersion", "ResumeVersion")
    if not valid_resume_version(resume_version):
        return web.json_response(
            {
                "success": False,
                "error": "Invalid field: 'resumeVersion' must be an int",
            },
            status=400,
        )
    force = get_field(message, "forceStop", "ForceStop")
    if force is not None and not isinstance(force, bool):
        return web.json_response(
            {"success": False, "error": "Invalid field: 'forceStop' must be a bool"},
            status=400,
        )
    force = force is True

    console.info(f"StopJob requested for {job_key} (force={force})")
    stopped = await stop_execution(job_key, resume_version, force=force)
    return web.json_response({"success": True, "job_key": job_key, "stopped": stopped})


ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


@web.middleware
async def host_validation_middleware(
    request: web.Request, handler: Any
) -> web.StreamResponse:
    """Accept job requests from local runtime clients."""
    host = request.host
    if host:
        host = host.lower()
        # Strip port from bracketed IPv6 (e.g. "[::1]:8765" -> "[::1]")
        if host.startswith("["):
            bracket_end = host.find("]")
            if bracket_end != -1:
                host = host[: bracket_end + 1]
        # Strip port from IPv4/hostname (e.g. "localhost:8765" -> "localhost")
        elif ":" in host:
            host = host.rsplit(":", 1)[0]
        # Strip trailing dot (e.g. "localhost." -> "localhost")
        host = host.rstrip(".")
    if host not in ALLOWED_HOSTS:
        return web.json_response(
            {"error": "Forbidden: invalid Host header"},
            status=403,
        )
    if request.method == "POST":
        if "Origin" in request.headers:
            return web.json_response({"error": "Forbidden origin"}, status=403)
        if request.can_read_body and request.content_type != "application/json":
            return web.json_response({"error": "Expected application/json"}, status=415)
    return await handler(request)


def create_app() -> web.Application:
    """Create the aiohttp application."""
    app = web.Application(middlewares=[host_validation_middleware])
    app.router.add_get("/health", handle_health)
    # aiohttp's default path variable excludes the braces of a braced GUID.
    app.router.add_post("/jobs/{job_key:[^/]+}/start", handle_start)
    app.router.add_post("/jobs/{job_key:[^/]+}/stop", handle_stop)
    return app


@contextlib.contextmanager
def _unix_listener(path: str | None) -> Iterator[tuple[socket.socket, str]]:
    """Bind the socket and restrict access before the server starts listening."""
    if sys.platform == "win32":
        raise RuntimeError("Unix sockets require a POSIX host")
    with contextlib.ExitStack() as stack:
        if not path:
            directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="uip-"))
            path = os.path.join(directory, "s")
            # BSD sockets allow 103 path bytes plus the terminating NUL.
            if len(os.fsencode(path)) > 103:
                short = stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp"))
                path = os.path.join(short, "s")
        elif os.path.exists(path):
            os.unlink(path)
        listener = stack.enter_context(
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        )
        listener.bind(path)
        try:
            os.chmod(path, 0o600)
            yield listener, path
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)


async def start_unix_server(
    ack_socket_path: str, server_socket_path: str | None = None
) -> None:
    """Start Unix domain socket HTTP server."""
    _state.init()

    with _unix_listener(server_socket_path) as (listener, path):
        runner = web.AppRunner(create_app())
        await runner.setup()
        try:
            await web.SockSite(runner, listener).start()
            console.success(f"Server listening on unix://{path}")
            await send_ack(ack_socket_path, path)
            while True:
                await asyncio.sleep(3600)
        finally:
            await runner.cleanup()


async def start_tcp_server(host: str, port: int) -> None:
    """Start TCP HTTP server (Windows fallback)."""
    _state.init()

    app = create_app()
    runner = web.AppRunner(app)
    await runner.setup()

    try:
        site = web.TCPSite(runner, host, port)
        await site.start()

        console.success(f"Server listening on http://{host}:{port}")

        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()
