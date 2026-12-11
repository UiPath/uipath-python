import subprocess
import sys
from typing import Any

import pytest

HEAVY = (
    "aiohttp",
    "uipath._cli._server_core",
    "uipath._cli.cli_server_ipc",
    "uipath._cli._telemetry",
    "uipath._cli.cli_run",
    "uipath._cli.cli_debug",
    "uipath._cli.cli_eval",
)


@pytest.mark.timeout(120)
def test_loading_the_server_command_imports_nothing_heavy() -> None:
    code = (
        "import sys; from uipath._cli import _load_command; _load_command('server');"
        f"print([m for m in {HEAVY!r} if m in sys.modules])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


def test_names_other_modules_import_from_cli_server_still_resolve() -> None:
    from uipath._cli import _server_contract, _server_http, cli_server, cli_server_ipc
    from uipath._cli.cli_server import (
        IPythonRuntimeServer,
        PythonRuntimeService,
        PythonServerRunJobResult,
        create_app,
        start_ipc_server,
        start_tcp_server,
    )

    assert IPythonRuntimeServer is _server_contract.IPythonRuntimeServer
    assert PythonServerRunJobResult is _server_contract.PythonServerRunJobResult
    assert PythonRuntimeService is cli_server_ipc.PythonRuntimeService
    assert cli_server.send_ack is _server_http.send_ack
    assert cli_server.handle_start is _server_http.handle_start
    assert cli_server.ALLOWED_HOSTS is _server_http.ALLOWED_HOSTS
    assert cli_server.generate_socket_path is _server_http.generate_socket_path
    assert cli_server.get_field is _server_http.get_field
    assert callable(create_app)
    assert callable(start_ipc_server)
    assert callable(start_tcp_server)
    assert create_app().router is not None


def test_a_star_import_of_cli_server_binds_the_runtime_service() -> None:
    from uipath._cli import cli_server, cli_server_ipc

    namespace: dict[str, Any] = {}
    exec("from uipath._cli.cli_server import *", namespace)

    assert namespace["PythonRuntimeService"] is cli_server_ipc.PythonRuntimeService
    assert all(name in namespace for name in cli_server.__all__)
