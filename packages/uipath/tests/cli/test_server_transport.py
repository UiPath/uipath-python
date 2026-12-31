"""`uipath server` serves HTTP, plus uipath-ipc when a pipe is named.

The uipath-ipc named-pipe channel is opt-in: it is started when ``--ipc-pipe`` names
a pipe, served verbatim on that name (both sides agree on it out of band). The HTTP
channel (aiohttp over a Unix socket, or TCP on Windows / ``--tcp``) is started
unless ``--ipc-pipe`` is given without any HTTP option (``--client-socket``,
``--server-socket``, ``--port``, ``--tcp``).

These tests stub the three channel runners (so ``_serve``'s ``asyncio.gather``
returns at once instead of serving forever) and assert which channels ``_serve``
composes, how ``_run_server`` resolves its arguments, and that the CLI wires them
through.
"""

import asyncio
import ctypes
import gc
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

import uipath._cli._telemetry as _telemetry
from uipath._cli import _server_core, _server_memory, cli_server


def _stub_channels(monkeypatch) -> dict[str, Any]:
    """Stub the three channel runners + state init; record what ``_serve`` starts.

    Each runner is replaced with an async recorder that returns immediately, so
    ``_serve``'s ``asyncio.gather`` completes instead of blocking in serve-forever.
    ``_state.init`` is stubbed too, so no event-loop-bound lock leaks between the
    per-test loops ``asyncio.run`` creates.
    """
    calls: dict[str, Any] = {}

    async def _rec_unix(ack_socket_path, server_socket_path=None):
        calls["unix"] = (ack_socket_path, server_socket_path)

    async def _rec_tcp(host, port):
        calls["tcp"] = (host, port)

    async def _rec_ipc(pipe_name):
        calls["ipc"] = pipe_name

    monkeypatch.setattr(_server_core._state, "init", lambda: None)
    monkeypatch.setattr(gc, "freeze", lambda: None)
    monkeypatch.setattr(cli_server, "start_unix_server", _rec_unix)
    monkeypatch.setattr(cli_server, "start_tcp_server", _rec_tcp)
    monkeypatch.setattr(cli_server, "start_ipc_server", _rec_ipc)
    return calls


# --------------------------------------------------------------------------- #
# _serve: channel composition                                                 #
# --------------------------------------------------------------------------- #


def test_serve_runs_http_and_ipc_together(monkeypatch):
    calls = _stub_channels(monkeypatch)
    asyncio.run(
        cli_server._serve("/tmp/ack.sock", "/tmp/run-1.sock", "agent.pipe", 8765, False)
    )
    assert calls["unix"] == ("/tmp/ack.sock", "/tmp/run-1.sock")
    assert calls["ipc"] == "agent.pipe"  # served on the explicit --ipc-pipe name
    assert "tcp" not in calls


def test_serve_uses_the_explicit_ipc_pipe_name(monkeypatch):
    """The IPC pipe name is taken verbatim from ``--ipc-pipe``, not derived from the
    HTTP socket path."""
    calls = _stub_channels(monkeypatch)
    asyncio.run(
        cli_server._serve(
            "/tmp/ack.sock",
            "/var/tmp/uipath-server-42.sock",
            "my-agent-pipe",
            8765,
            False,
        )
    )
    assert calls["ipc"] == "my-agent-pipe"  # verbatim, independent of the HTTP socket


def test_serve_ipc_is_independent_of_the_http_socket(monkeypatch):
    """``--ipc-pipe`` drives IPC even when HTTP auto-generates its socket
    (``server_socket`` is ``None``)."""
    calls = _stub_channels(monkeypatch)
    asyncio.run(cli_server._serve("/tmp/ack.sock", None, "agent.pipe", 8765, False))
    assert calls["unix"] == ("/tmp/ack.sock", None)  # HTTP auto-socket
    assert calls["ipc"] == "agent.pipe"


def test_serve_rides_ipc_alongside_tcp(monkeypatch):
    calls = _stub_channels(monkeypatch)
    asyncio.run(
        cli_server._serve("/tmp/ack.sock", "/tmp/run-1.sock", "agent.pipe", 9000, True)
    )
    assert calls["tcp"] == ("127.0.0.1", 9000)
    assert "unix" not in calls
    assert calls["ipc"] == "agent.pipe"  # IPC rides next to TCP too, not only UDS


def test_serve_without_http_runs_ipc_only(monkeypatch):
    calls = _stub_channels(monkeypatch)
    asyncio.run(
        cli_server._serve("/tmp/ack.sock", None, "agent.pipe", 8765, True, False)
    )
    assert calls == {"ipc": "agent.pipe"}


def test_serve_skips_ipc_without_ipc_pipe(monkeypatch):
    """No ``--ipc-pipe`` ⇒ HTTP only, regardless of the HTTP socket."""
    calls = _stub_channels(monkeypatch)
    asyncio.run(
        cli_server._serve("/tmp/ack.sock", "/tmp/run-1.sock", None, 8765, False)
    )
    assert calls["unix"] == ("/tmp/ack.sock", "/tmp/run-1.sock")
    assert "ipc" not in calls


# --------------------------------------------------------------------------- #
# _run_server: argument resolution + per-OS loop                              #
# --------------------------------------------------------------------------- #


def _capture_serve(monkeypatch) -> dict[str, Any]:
    """Replace ``_serve`` with an async recorder so ``_run_server`` runs to
    completion on its real per-OS loop (Proactor on Windows, ``asyncio.run`` on
    Linux) without actually serving anything."""
    seen: dict[str, Any] = {}

    async def _rec_serve(
        ack_socket_path, server_socket, ipc_pipe, port, use_tcp, serve_http=True
    ):
        seen.update(
            ack=ack_socket_path,
            server_socket=server_socket,
            ipc_pipe=ipc_pipe,
            port=port,
            use_tcp=use_tcp,
            serve_http=serve_http,
        )

    monkeypatch.setattr(cli_server, "_serve", _rec_serve)
    return seen


def test_run_server_defaults_ack_from_env(monkeypatch):
    seen = _capture_serve(monkeypatch)
    monkeypatch.setenv(cli_server.SOCKET_ENV_VAR, "/tmp/from-env.sock")
    cli_server._run_server(None, "/tmp/s.sock", "agent.pipe", None, False)
    assert seen["ack"] == "/tmp/from-env.sock"
    assert seen["server_socket"] == "/tmp/s.sock"
    assert seen["ipc_pipe"] == "agent.pipe"
    assert seen["port"] == cli_server.DEFAULT_PORT
    assert seen["use_tcp"] is cli_server.IS_WINDOWS  # UDS on Linux, TCP on Windows


def test_run_server_prefers_explicit_client_socket(monkeypatch):
    seen = _capture_serve(monkeypatch)
    monkeypatch.setenv(cli_server.SOCKET_ENV_VAR, "/tmp/from-env.sock")
    cli_server._run_server("/tmp/explicit.sock", "/tmp/s.sock", None, 1234, False)
    assert seen["ack"] == "/tmp/explicit.sock"  # explicit arg beats the env var
    assert seen["port"] == 1234


def test_run_server_falls_back_to_default_ack(monkeypatch):
    seen = _capture_serve(monkeypatch)
    monkeypatch.delenv(cli_server.SOCKET_ENV_VAR, raising=False)
    cli_server._run_server(None, "/tmp/s.sock", None, None, False)
    assert seen["ack"] == cli_server.DEFAULT_SOCKET_PATH


def test_run_server_bare_ipc_pipe_serves_ipc_only(monkeypatch):
    seen = _capture_serve(monkeypatch)
    cli_server._run_server(None, None, "agent.pipe", None, False)
    assert seen["serve_http"] is False
    assert seen["ipc_pipe"] == "agent.pipe"


@pytest.mark.parametrize(
    "client_socket, server_socket, port, tcp",
    [
        ("/tmp/ack.sock", None, None, False),
        (None, "/tmp/s.sock", None, False),
        (None, None, 9000, False),
        (None, None, None, True),
        ("/tmp/ack.sock", "/tmp/s.sock", None, False),
    ],
)
def test_run_server_any_http_option_keeps_http(
    monkeypatch, client_socket, server_socket, port, tcp
):
    seen = _capture_serve(monkeypatch)
    cli_server._run_server(client_socket, server_socket, "agent.pipe", port, tcp)
    assert seen["serve_http"] is True
    assert seen["ipc_pipe"] == "agent.pipe"


@pytest.mark.parametrize("ipc_pipe", [None, ""])
def test_run_server_without_ipc_pipe_serves_http(monkeypatch, ipc_pipe):
    seen = _capture_serve(monkeypatch)
    cli_server._run_server(None, None, ipc_pipe, None, False)
    assert seen["serve_http"] is True


def test_run_server_tcp_flag_forces_tcp(monkeypatch):
    seen = _capture_serve(monkeypatch)
    cli_server._run_server("/tmp/a.sock", "/tmp/s.sock", None, None, True)
    assert seen["use_tcp"] is True


# --------------------------------------------------------------------------- #
# CLI wiring                                                                  #
# --------------------------------------------------------------------------- #


def _stub_cli(monkeypatch) -> dict[str, Any]:
    """Disable telemetry + preload and record the args the CLI hands _run_server."""
    seen: dict[str, Any] = {}
    monkeypatch.setattr(_telemetry, "is_telemetry_enabled", lambda: False)
    monkeypatch.setattr(cli_server, "fix_mmap_threshold", lambda: None)
    monkeypatch.setattr(cli_server, "preload_modules", lambda: None)
    monkeypatch.setattr(
        cli_server,
        "_run_server",
        lambda client_socket, server_socket, ipc_pipe, port, tcp: seen.update(
            client_socket=client_socket,
            server_socket=server_socket,
            ipc_pipe=ipc_pipe,
            port=port,
            tcp=tcp,
        ),
    )
    return seen


def test_cli_passes_socket_args_through(monkeypatch):
    seen = _stub_cli(monkeypatch)
    result = CliRunner().invoke(
        cli_server.server,
        [
            "--client-socket",
            "/tmp/ack.sock",
            "--server-socket",
            "/tmp/run.sock",
            "--ipc-pipe",
            "agent.pipe",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen["client_socket"] == "/tmp/ack.sock"
    assert seen["server_socket"] == "/tmp/run.sock"
    assert seen["ipc_pipe"] == "agent.pipe"
    assert seen["tcp"] is False


def test_cli_ipc_pipe_is_optional(monkeypatch):
    """No ``--ipc-pipe`` ⇒ HTTP only; the server still starts (IPC simply skipped)."""
    seen = _stub_cli(monkeypatch)
    result = CliRunner().invoke(cli_server.server, [])
    assert result.exit_code == 0, result.output
    assert seen["server_socket"] is None
    assert seen["ipc_pipe"] is None


def _start_server(monkeypatch, libc: Any, platform: str = "linux") -> list[Any]:
    """Run the command with a fake libc and record the startup steps in order."""
    events: list[Any] = []

    async def _serve_channel(*args):
        events.append("serve")

    _stub_channels(monkeypatch)
    monkeypatch.setattr(cli_server, "start_unix_server", _serve_channel)
    monkeypatch.setattr(cli_server, "start_tcp_server", _serve_channel)
    monkeypatch.setattr(_telemetry, "is_telemetry_enabled", lambda: False)
    monkeypatch.setattr(cli_server, "preload_modules", lambda: events.append("preload"))
    monkeypatch.setattr(_server_memory, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(ctypes, "CDLL", lambda name: libc(events))
    monkeypatch.setattr(gc, "collect", lambda: events.append("collect"))
    monkeypatch.setattr(gc, "freeze", lambda: events.append("freeze"))

    result = CliRunner().invoke(cli_server.server, [])

    assert result.exit_code == 0, result.output
    return events


def _glibc(events: list[Any]) -> Any:
    return SimpleNamespace(mallopt=lambda *args: events.append(("mallopt", *args)))


def _libc_without_mallopt(events: list[Any]) -> Any:
    return SimpleNamespace()


def _libc_that_cannot_load(events: list[Any]) -> Any:
    raise OSError("no libc")


@pytest.mark.parametrize("tunables", ["", "glibc.malloc.mmap_max=0"])
def test_server_sets_the_mmap_threshold_then_freezes_before_serving(
    monkeypatch, tunables
):
    monkeypatch.delenv("MALLOC_MMAP_THRESHOLD_", raising=False)
    monkeypatch.setenv("GLIBC_TUNABLES", tunables)

    events = _start_server(monkeypatch, _glibc)

    assert events == [("mallopt", -3, 262144), "preload", "collect", "freeze", "serve"]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MALLOC_MMAP_THRESHOLD_", "131072"),
        (
            "GLIBC_TUNABLES",
            "glibc.malloc.mmap_max=9:glibc.malloc.mmap_threshold=131072",
        ),
    ],
)
def test_server_keeps_the_operators_mmap_threshold(monkeypatch, name, value):
    monkeypatch.delenv("MALLOC_MMAP_THRESHOLD_", raising=False)
    monkeypatch.delenv("GLIBC_TUNABLES", raising=False)
    monkeypatch.setenv(name, value)

    events = _start_server(monkeypatch, _glibc)

    assert events == ["preload", "collect", "freeze", "serve"]


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_server_leaves_the_mmap_threshold_alone_off_linux(monkeypatch, platform):
    monkeypatch.delenv("MALLOC_MMAP_THRESHOLD_", raising=False)
    monkeypatch.delenv("GLIBC_TUNABLES", raising=False)

    events = _start_server(monkeypatch, _glibc, platform)

    assert events == ["preload", "collect", "freeze", "serve"]


@pytest.mark.parametrize("libc", [_libc_without_mallopt, _libc_that_cannot_load])
def test_server_starts_when_libc_has_no_mallopt(monkeypatch, libc):
    monkeypatch.delenv("MALLOC_MMAP_THRESHOLD_", raising=False)
    monkeypatch.delenv("GLIBC_TUNABLES", raising=False)

    events = _start_server(monkeypatch, libc)

    assert events == ["preload", "collect", "freeze", "serve"]
