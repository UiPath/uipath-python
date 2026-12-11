import asyncio
import contextlib
import importlib
import io
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
from typing import Any, Iterator

import pytest
from click.testing import CliRunner, Result

from tests.cli.utils.supervisor import (  # noqa: F401
    HEAVY,
    no_default_event_loop,
    unique_pipe,
    with_proxy,
)
from uipath._cli import _telemetry, cli_server
from uipath._cli._server_admission import Admission
from uipath._cli._server_contract import (
    Capability,
    PythonJobSettings,
    PythonServerRunRequest,
)
from uipath._cli._supervisor import _app, _resources, _template, _worker
from uipath._cli._supervisor._config import (
    COOPERATIVE_STOP_TIMEOUT_SECONDS,
    SUPERVISOR_ENV,
    SupervisorConfig,
    take_worker_environment,
)
from uipath._cli._supervisor._pool import WorkerUnavailable
from uipath._cli._supervisor._process_tree import remove_stale_pipe, server_command

_SUPERVISOR_LOGGER = "uipath._cli._supervisor"
_real_run_supervisor = _app.run_supervisor


def test_resolve_reads_defaults_arguments_and_environment() -> None:
    assert SupervisorConfig.resolve("p", None, None, {}) == SupervisorConfig(
        "p", 8, 1, "auto", 1
    )
    assert (
        SupervisorConfig.resolve(
            "p", 3, 9, {"UIPATH_SERVER_WORKER_MODEL": "spawn"}
        ).spares
        == 3
    )


def test_resolve_defaults_the_stop_timeout_to_the_cooperative_one() -> None:
    config = SupervisorConfig.resolve("p", None, None, {})

    assert config.stop_timeout == COOPERATIVE_STOP_TIMEOUT_SECONDS


def test_resolve_reads_every_environment_variable() -> None:
    config = SupervisorConfig.resolve(
        "p",
        None,
        None,
        {
            "UIPATH_SERVER_MAX_JOBS": "4",
            "UIPATH_SERVER_SPARES": "2",
            "UIPATH_SERVER_WORKER_MODEL": "fork",
            "UIPATH_SERVER_WORKER_REUSE_LIMIT": "7",
            "UIPATH_SERVER_STOP_TIMEOUT_SECONDS": "1.5",
        },
    )

    assert config == SupervisorConfig("p", 4, 2, "fork", 7, 1.5)


def test_resolve_prefers_arguments_over_the_environment() -> None:
    environ = {"UIPATH_SERVER_MAX_JOBS": "4", "UIPATH_SERVER_SPARES": "3"}

    config = SupervisorConfig.resolve("p", 6, 0, environ)

    assert (config.max_jobs, config.spares) == (6, 0)


@pytest.mark.parametrize(
    "args, message",
    [
        ((0, None), "max_jobs"),
        ((None, -1), "spares"),
    ],
)
def test_resolve_rejects_impossible_values(
    args: tuple[int | None, int | None], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        SupervisorConfig.resolve("p", args[0], args[1], {})


@pytest.mark.parametrize(
    "variable, value",
    [
        ("UIPATH_SERVER_WORKER_REUSE_LIMIT", "0"),
        ("UIPATH_SERVER_STOP_TIMEOUT_SECONDS", "0"),
        ("UIPATH_SERVER_WORKER_MODEL", "threads"),
    ],
)
def test_resolve_rejects_impossible_environment_values(
    variable: str, value: str
) -> None:
    with pytest.raises(ValueError):
        SupervisorConfig.resolve("p", None, None, {variable: value})


@pytest.mark.parametrize(
    "variable",
    [
        "UIPATH_SERVER_MAX_JOBS",
        "UIPATH_SERVER_SPARES",
        "UIPATH_SERVER_WORKER_REUSE_LIMIT",
        "UIPATH_SERVER_STOP_TIMEOUT_SECONDS",
    ],
)
def test_resolve_names_the_variable_that_is_not_a_number(variable: str) -> None:
    with pytest.raises(ValueError, match=variable):
        SupervisorConfig.resolve("p", None, None, {variable: "many"})


_ENVIRONMENT_VARIABLES = [
    "UIPATH_SERVER_MAX_JOBS",
    "UIPATH_SERVER_SPARES",
    "UIPATH_SERVER_WORKER_MODEL",
    "UIPATH_SERVER_WORKER_REUSE_LIMIT",
    "UIPATH_SERVER_STOP_TIMEOUT_SECONDS",
]


@pytest.mark.parametrize("blank", ["", "  "])
@pytest.mark.parametrize("variable", _ENVIRONMENT_VARIABLES)
def test_resolve_treats_blank_environment_values_as_unset(
    variable: str, blank: str
) -> None:
    config = SupervisorConfig.resolve("p", None, None, {variable: blank})

    assert config == SupervisorConfig("p", 8, 1, "auto", 1)


def test_resolve_ignores_whitespace_and_case() -> None:
    config = SupervisorConfig.resolve(
        "p",
        None,
        None,
        {
            "UIPATH_SERVER_MAX_JOBS": " 3 ",
            "UIPATH_SERVER_WORKER_MODEL": " Spawn ",
            "UIPATH_SERVER_STOP_TIMEOUT_SECONDS": " 2.5 ",
        },
    )

    assert (config.max_jobs, config.worker_model, config.stop_timeout) == (
        3,
        "spawn",
        2.5,
    )


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_resolve_rejects_a_stop_timeout_that_is_not_finite(value: str) -> None:
    with pytest.raises(ValueError, match="UIPATH_SERVER_STOP_TIMEOUT_SECONDS"):
        SupervisorConfig.resolve(
            "p", None, None, {"UIPATH_SERVER_STOP_TIMEOUT_SECONDS": value}
        )


def test_take_worker_environment_removes_and_returns_the_settings() -> None:
    environ = {
        "UIPATH_SERVER_WORKER_ENV_PYTHONPATH": "/x",
        "UIPATH_SERVER_WORKER_ENV_": "y",
        "OTHER": "1",
    }

    taken = take_worker_environment(environ)

    assert taken == {"PYTHONPATH": "/x"}
    assert environ == {"OTHER": "1"}


def test_a_config_with_worker_settings_can_be_hashed() -> None:
    config = SupervisorConfig("p", worker_environment={"PYTHONPATH": "/x"})

    assert isinstance(hash(config), int)
    assert config in {config}


class _Calls:
    def __init__(self) -> None:
        self.supervisor: list[SupervisorConfig] = []
        self.classic: list[tuple[Any, ...]] = []
        self.worker: list[tuple[str, int | None]] = []
        self.worker_supervisors: list[int | None] = []
        self.template: list[tuple[int, str | None, int | None]] = []
        self.preload = 0
        self.runtime_initialised = 0


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> _Calls:
    recorded = _Calls()
    monkeypatch.delenv(SUPERVISOR_ENV, raising=False)
    monkeypatch.setattr(_telemetry, "is_telemetry_enabled", lambda: False)

    def preload() -> None:
        recorded.preload += 1

    def initialise() -> None:
        recorded.runtime_initialised += 1

    monkeypatch.setattr(cli_server, "preload_modules", preload)
    monkeypatch.setattr("uipath._cli._ensure_runtime_initialized", initialise)
    monkeypatch.setattr(
        cli_server, "_run_server", lambda *args: recorded.classic.append(args)
    )
    monkeypatch.setattr(_app, "run_supervisor", recorded.supervisor.append)

    def run_worker(
        pipe_name: str, parent_pid: int | None = None, supervisor_pid: int | None = None
    ) -> None:
        recorded.worker.append((pipe_name, parent_pid))
        recorded.worker_supervisors.append(supervisor_pid)

    monkeypatch.setattr(_worker, "run_worker", run_worker)

    def run_template(
        control_fd: int, output_socket: str | None, parent_pid: int | None
    ) -> None:
        recorded.template.append((control_fd, output_socket, parent_pid))

    monkeypatch.setattr(_template, "run_template", run_template)
    monkeypatch.setattr(cli_server, "_fork_template_supported", lambda: True)
    return recorded


@contextlib.contextmanager
def _restored_runtime_version() -> Iterator[None]:
    name = "UIPATH_SERVER_RUNTIME_VERSION"
    before = os.environ.get(name)
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before


@pytest.fixture(autouse=True)
def _keep_runtime_version() -> Iterator[None]:
    with _restored_runtime_version():
        yield


def invoke(args: list[str], env: dict[str, str] | None = None) -> Result:
    return CliRunner().invoke(cli_server.server, args, env=env)


def test_supervisor_needs_a_pipe(calls: _Calls) -> None:
    result = invoke(["--supervisor"])

    assert result.exit_code == 2
    assert "--supervisor needs --ipc-pipe" in result.output
    assert calls.supervisor == []


@pytest.mark.parametrize(
    "option",
    [
        ["--client-socket", "/tmp/c"],
        ["--server-socket", "/tmp/s"],
        ["--port", "1234"],
        ["--tcp"],
    ],
)
def test_supervisor_flag_with_an_http_option_is_a_usage_error(
    calls: _Calls, option: list[str]
) -> None:
    result = invoke(["--supervisor", "--ipc-pipe", "p", *option])

    assert result.exit_code == 2
    assert "--supervisor serves the IPC channel only" in result.output
    assert calls.supervisor == []
    assert calls.classic == []


def test_the_environment_switch_gives_way_to_http_options(calls: _Calls) -> None:
    result = invoke(
        ["--ipc-pipe", "p", "--server-socket", "/tmp/s"], env={SUPERVISOR_ENV: "1"}
    )

    assert result.exit_code == 0, result.output
    assert len(calls.classic) == 1
    assert calls.supervisor == []
    assert "IPC channel only" in result.output


def test_the_environment_switch_gives_way_to_a_missing_pipe(calls: _Calls) -> None:
    result = invoke([], env={SUPERVISOR_ENV: "1"})

    assert result.exit_code == 0, result.output
    assert len(calls.classic) == 1
    assert calls.supervisor == []
    assert "--ipc-pipe" in result.output


def test_the_environment_switch_starts_the_supervisor_with_a_pipe(
    calls: _Calls,
) -> None:
    result = invoke(["--ipc-pipe", "p"], env={SUPERVISOR_ENV: "1"})

    assert result.exit_code == 0, result.output
    assert calls.supervisor == [SupervisorConfig("p")]
    assert calls.classic == []


def test_the_supervisor_command_takes_the_worker_environment(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    present_at_start: list[bool] = []

    def run(config: SupervisorConfig) -> None:
        present_at_start.append("UIPATH_SERVER_WORKER_ENV_PROBE" in os.environ)
        calls.supervisor.append(config)

    monkeypatch.setattr(_app, "run_supervisor", run)

    result = invoke(
        ["--supervisor", "--ipc-pipe", "p"], env={"UIPATH_SERVER_WORKER_ENV_PROBE": "1"}
    )

    assert result.exit_code == 0, result.output
    assert [config.worker_environment for config in calls.supervisor] == [
        {"PROBE": "1"}
    ]
    assert present_at_start == [False]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipes live under TMPDIR")
@pytest.mark.parametrize(
    ("parent", "worker"),
    [("parent", "worker"), (None, "worker"), ("parent", ""), ("", "worker")],
)
def test_a_conflicting_worker_tmpdir_is_rejected_before_startup(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch, parent: str | None, worker: str
) -> None:
    if parent is None:
        monkeypatch.delenv("TMPDIR", raising=False)
    else:
        monkeypatch.setenv("TMPDIR", parent)
    result = invoke(
        ["--supervisor", "--ipc-pipe", "p"],
        env={"UIPATH_SERVER_WORKER_ENV_TMPDIR": worker},
    )

    assert result.exit_code == 2
    assert "UIPATH_SERVER_WORKER_ENV_TMPDIR" in result.output
    assert calls.supervisor == []


def test_an_empty_worker_tmpdir_keeps_the_transport_default() -> None:
    env = {"UIPATH_SERVER_WORKER_ENV_TMPDIR": ""}
    assert take_worker_environment(env) == {"TMPDIR": ""}


def test_the_worker_can_share_the_supervisors_tmpdir(calls: _Calls) -> None:
    directory = os.getcwd()
    result = invoke(
        ["--supervisor", "--ipc-pipe", "p"],
        env={
            "TMPDIR": directory,
            "UIPATH_SERVER_WORKER_ENV_TMPDIR": directory + os.sep,
        },
    )

    assert result.exit_code == 0, result.output
    expected = directory + os.sep if sys.platform == "win32" else directory
    assert calls.supervisor[0].worker_environment == {"TMPDIR": expected}


def test_the_supervisor_mode_does_not_preload(calls: _Calls) -> None:
    result = invoke(["--supervisor", "--ipc-pipe", "p"])

    assert result.exit_code == 0, result.output
    assert calls.supervisor == [SupervisorConfig("p")]
    assert calls.preload == 0
    assert calls.runtime_initialised == 0
    assert calls.classic == []


def test_the_supervisor_gets_the_limits_from_the_command_line(calls: _Calls) -> None:
    result = invoke(
        ["--supervisor", "--ipc-pipe", "p", "--max-jobs", "3", "--spares", "2"]
    )

    assert result.exit_code == 0, result.output
    assert calls.supervisor == [SupervisorConfig("p", max_jobs=3, spares=2)]


@pytest.mark.parametrize(
    "option, message",
    [
        (["--max-jobs", "0"], "max_jobs"),
        (["--spares", "-1"], "spares"),
    ],
)
def test_a_bad_limit_is_a_usage_error_with_the_reason(
    calls: _Calls, option: list[str], message: str
) -> None:
    result = invoke(["--supervisor", "--ipc-pipe", "p", *option])

    assert result.exit_code == 2
    assert message in result.output
    assert calls.supervisor == []


def test_a_variable_that_is_not_a_number_is_a_usage_error(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UIPATH_SERVER_MAX_JOBS", "many")

    result = invoke(["--supervisor", "--ipc-pipe", "p"])

    assert result.exit_code == 2
    assert "UIPATH_SERVER_MAX_JOBS" in result.output


@pytest.mark.parametrize("option", [["--max-jobs", "2"], ["--spares", "0"]])
def test_limits_without_the_supervisor_are_ignored_with_a_warning(
    calls: _Calls, option: list[str]
) -> None:
    result = invoke(["--ipc-pipe", "p", *option])

    assert result.exit_code == 0, result.output
    assert "ignored" in result.output
    assert "--supervisor" in result.output
    assert len(calls.classic) == 1
    assert calls.supervisor == []


def test_no_warning_without_limits(calls: _Calls) -> None:
    result = invoke(["--ipc-pipe", "p"])

    assert "ignored" not in result.output
    assert len(calls.classic) == 1


def test_a_worker_ignores_the_supervisor_environment_switch(calls: _Calls) -> None:
    result = invoke(["--ipc-pipe", "X", "--worker"], env={SUPERVISOR_ENV: "1"})

    assert result.exit_code == 0, result.output
    assert calls.worker == [("X", None)]
    assert calls.supervisor == []
    assert calls.classic == []


def test_the_worker_option_passes_the_parent_pid_on(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("os.getppid", lambda: 4242)
    told = invoke(["--ipc-pipe", "p", "--worker", "--parent-pid", "4242"])
    untold = invoke(["--ipc-pipe", "p", "--worker"])

    assert (told.exit_code, untold.exit_code) == (0, 0)
    assert calls.worker == [("p", 4242), ("p", None)]


def test_the_worker_option_takes_the_parent_pid_for_the_supervisor(
    calls: _Calls,
) -> None:
    told = invoke(["--ipc-pipe", "p", "--worker", "--parent-pid", "4242"])
    untold = invoke(["--ipc-pipe", "p", "--worker"])

    assert (told.exit_code, untold.exit_code) == (0, 0)
    assert calls.worker_supervisors == [4242, None]


def test_a_worker_with_the_supervisor_flag_is_a_usage_error(calls: _Calls) -> None:
    result = invoke(["--ipc-pipe", "X", "--worker", "--supervisor"])

    assert result.exit_code == 2
    assert "--worker" in result.output
    assert "--supervisor" in result.output
    assert calls.worker == []
    assert calls.supervisor == []


def test_the_fork_template_option_runs_the_template(calls: _Calls) -> None:
    result = invoke(
        [
            "--fork-template",
            "--control-fd",
            "7",
            "--output-socket",
            "/s",
            "--parent-pid",
            "4242",
        ]
    )
    bare = invoke(["--fork-template", "--control-fd", "8"])

    assert (result.exit_code, bare.exit_code) == (0, 0)
    assert calls.template == [(7, "/s", 4242), (8, None, None)]
    assert calls.runtime_initialised == 0
    assert calls.preload == 0
    assert calls.supervisor == []
    assert calls.classic == []
    assert calls.worker == []


def test_the_fork_template_ignores_the_supervisor_environment_switch(
    calls: _Calls,
) -> None:
    result = invoke(
        ["--fork-template", "--control-fd", "7", "--ipc-pipe", "p"],
        env={SUPERVISOR_ENV: "1"},
    )

    assert result.exit_code == 0, result.output
    assert calls.template == [(7, None, None)]
    assert calls.supervisor == []
    assert calls.classic == []


@pytest.mark.parametrize(
    "args, message",
    [
        (["--fork-template"], "--fork-template needs --control-fd"),
        (
            ["--fork-template", "--control-fd", "7", "--worker", "--ipc-pipe", "p"],
            "--fork-template cannot be combined with --worker",
        ),
        (
            ["--fork-template", "--control-fd", "7", "--supervisor"],
            "--fork-template cannot be combined with --supervisor",
        ),
        (["--fork-template", "--control-fd", "7", "--port", "1"], "--port"),
        (["--fork-template", "--control-fd", "7", "--tcp"], "--tcp"),
        (["--fork-template", "--control-fd", "7", "--client-socket", "x"], "--client"),
        (["--fork-template", "--control-fd", "7", "--server-socket", "x"], "--server"),
    ],
)
def test_the_fork_template_usage_errors(
    calls: _Calls, args: list[str], message: str
) -> None:
    result = invoke(args)

    assert result.exit_code == 2
    assert message in result.output
    assert calls.template == []
    assert calls.runtime_initialised == 0


def test_the_fork_template_is_refused_off_linux(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_server, "_fork_template_supported", lambda: False)

    result = invoke(["--fork-template", "--control-fd", "7"])

    assert result.exit_code == 2
    assert "--fork-template is supported on Linux only" in result.output
    assert calls.template == []


def test_the_fork_template_is_supported_only_on_linux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert cli_server._fork_template_supported() is False
    monkeypatch.setattr(sys, "platform", "linux")
    assert cli_server._fork_template_supported() is True


def test_preloading_leaves_out_the_skipped_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    imported: list[str] = []
    monkeypatch.setattr(cli_server, "DEFAULT_PRELOAD_MODULES", ["mod_a", "mod_b"])
    monkeypatch.setattr(cli_server, "entry_points", lambda group: [])
    monkeypatch.setattr(cli_server, "find_spec", lambda name: object())
    monkeypatch.setattr(importlib, "import_module", imported.append)

    cli_server.preload_modules(skip=frozenset({"mod_b"}))

    assert imported == ["mod_a"]


def test_the_help_lists_the_supervisor_options() -> None:
    output = CliRunner().invoke(cli_server.server, ["--help"]).output

    assert "--supervisor" in output
    assert "--max-jobs" in output
    assert "--spares" in output


class _Events:
    def __init__(self) -> None:
        self.names: list[str] = []


class _FakePool:
    def __init__(self, events: _Events, start_error: Exception | None = None) -> None:
        self._events = events
        self._start_error = start_error
        self.model = "spawn"
        self.ready_count = 0

    async def start(self) -> None:
        self._events.names.append("pool.start")
        if self._start_error is not None:
            raise self._start_error

    async def aclose(self) -> None:
        self._events.names.append("pool.aclose")


class _FakeHub:
    events: _Events

    async def aclose(self) -> None:
        self.events.names.append("hub.aclose")


class _FakeService:
    events: _Events
    failing = False

    def __init__(
        self,
        source: Any,
        max_jobs: int,
        *,
        stop_timeout: float,
        admission: Any = None,
        memory: Any = None,
    ) -> None:
        self.arguments = (source, max_jobs, stop_timeout)
        self.admission = admission
        self.memory = memory

    async def aclose(self) -> None:
        self.events.names.append("service.aclose")
        if self.failing:
            raise RuntimeError("service close failed")


class _FakeServer:
    events: _Events
    failing = False
    start_error: Exception | None = None

    def __init__(self, pipe_name: str, service: Any) -> None:
        self.pipe_name = pipe_name
        self.service = service

    async def start(self) -> None:
        self.events.names.append("server.start")
        if self.start_error is not None:
            raise self.start_error

    async def serve_forever(self) -> None:
        self.events.names.append("server.serve")
        if self.failing:
            raise RuntimeError("serving failed")

    async def aclose(self) -> None:
        self.events.names.append("server.aclose")


def _install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    events: _Events,
    pool: _FakePool,
    *,
    service_fails: bool = False,
    server_fails: bool = False,
    start_error: Exception | None = None,
) -> list[_FakeServer]:
    servers: list[_FakeServer] = []

    class Hub(_FakeHub):
        pass

    class Service(_FakeService):
        pass

    class Server(_FakeServer):
        def __init__(self, pipe_name: str, service: Any) -> None:
            super().__init__(pipe_name, service)
            servers.append(self)

    Hub.events = Service.events = Server.events = events
    Service.failing = service_fails
    Server.failing = server_fails
    Server.start_error = start_error

    async def create_source(config: SupervisorConfig, output: Any) -> _FakePool:
        events.names.append("create_source")
        return pool

    monkeypatch.setattr(_app, "OutputHub", Hub)
    monkeypatch.setattr(_app, "SupervisorService", Service)
    monkeypatch.setattr(_app, "_new_pipe_server", Server)
    monkeypatch.setattr(_app, "create_source", create_source)
    return servers


@pytest.mark.parametrize(
    "service_fails, server_fails",
    [(False, False), (True, False), (False, True), (True, True)],
)
async def test_shutdown_closes_the_service_then_the_pool_then_the_hub(
    monkeypatch: pytest.MonkeyPatch,
    service_fails: bool,
    server_fails: bool,
) -> None:
    events = _Events()
    _install_fakes(
        monkeypatch,
        events,
        _FakePool(events),
        service_fails=service_fails,
        server_fails=server_fails,
    )

    if service_fails or server_fails:
        with pytest.raises(RuntimeError):
            await _app.start_supervisor(SupervisorConfig("p"))
    else:
        await _app.start_supervisor(SupervisorConfig("p"))

    closing = events.names[events.names.index("server.serve") + 1 :]
    assert closing == ["server.aclose", "service.aclose", "pool.aclose", "hub.aclose"]


async def test_the_pool_starts_before_the_pipe_is_served(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _Events()
    servers = _install_fakes(monkeypatch, events, _FakePool(events))
    config = SupervisorConfig("pipe-name", 3, 1, "auto", 50, 12.5)

    await _app.start_supervisor(config)

    assert events.names[:4] == [
        "create_source",
        "pool.start",
        "server.start",
        "server.serve",
    ]
    assert servers[0].pipe_name == "pipe-name"
    assert servers[0].service.arguments[1:] == (3, 12.5)


async def test_the_service_gets_an_admission_for_this_servers_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "9.9.9")
    events = _Events()
    servers = _install_fakes(monkeypatch, events, _FakePool(events))

    create_source = _app.create_source

    async def check_version(config: SupervisorConfig, output: Any) -> Any:
        assert config.worker_environment["UIPATH_SERVER_RUNTIME_VERSION"] == "9.9.9"
        return await create_source(config, output)

    monkeypatch.setattr(_app, "create_source", check_version)
    await _app.start_supervisor(
        SupervisorConfig(
            "pipe-name",
            3,
            1,
            "auto",
            50,
            worker_environment={"UIPATH_SERVER_RUNTIME_VERSION": "conflict"},
        )
    )

    admission = servers[0].service.admission
    assert isinstance(admission, Admission)
    refusal = admission.refusal(
        PythonServerRunRequest(
            resumeVersion=1, job=PythonJobSettings(runtimeVersion="1.0.0")
        )
    )
    assert refusal is not None
    assert refusal.error is not None and "9.9.9" in refusal.error


@pytest.mark.parametrize("supported", [True, False])
async def test_the_service_gets_a_memory_probe_where_memory_is_measured(
    monkeypatch: pytest.MonkeyPatch, supported: bool
) -> None:
    events = _Events()
    servers = _install_fakes(monkeypatch, events, _FakePool(events))
    monkeypatch.setattr(_app, "memory_supported", lambda: supported)

    await _app.start_supervisor(SupervisorConfig("pipe-name", 3, 1, "auto", 50))

    expected = _resources.private_bytes if supported else None
    assert servers[0].service.memory is expected


async def test_the_listening_line_is_printed_once_the_pipe_is_served(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events = _Events()
    _install_fakes(monkeypatch, events, _FakePool(events))

    await _app.start_supervisor(SupervisorConfig("pipe-name", 3, 1, "auto", 50))

    assert capsys.readouterr().out.splitlines() == [
        "Supervisor listening on pipe 'pipe-name' (spawn workers, up to 3 jobs at once)"
    ]


async def test_a_failed_pool_start_still_closes_the_hub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _Events()
    _install_fakes(
        monkeypatch, events, _FakePool(events, WorkerUnavailable("no worker"))
    )

    with pytest.raises(WorkerUnavailable):
        await _app.start_supervisor(SupervisorConfig("p"))

    assert "server.start" not in events.names
    assert events.names[-1] == "hub.aclose"


async def test_a_pool_that_cannot_start_ends_the_command_with_the_error(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _Events()
    _install_fakes(
        monkeypatch,
        events,
        _FakePool(events, WorkerUnavailable("no worker could be started")),
    )
    monkeypatch.setattr(_app, "run_supervisor", _real_run_supervisor)

    result = await asyncio.to_thread(invoke, ["--supervisor", "--ipc-pipe", "p"])

    assert result.exit_code == 1
    assert "no worker could be started" in result.output
    assert "Traceback" not in result.output
    assert events.names[-1] == "hub.aclose"


async def test_a_pipe_that_cannot_be_served_ends_the_command_with_the_error(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _Events()
    _install_fakes(
        monkeypatch,
        events,
        _FakePool(events),
        start_error=OSError("the pipe is in use"),
    )
    monkeypatch.setattr(_app, "run_supervisor", _real_run_supervisor)

    result = await asyncio.to_thread(invoke, ["--supervisor", "--ipc-pipe", "p"])

    assert result.exit_code == 1
    assert "'p'" in result.output
    assert "the pipe is in use" in result.output
    assert "Traceback" not in result.output
    assert events.names[-2:] == ["pool.aclose", "hub.aclose"]
    assert "server.serve" not in events.names


async def test_an_error_while_serving_is_not_reported_as_an_unservable_pipe(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _Events()
    _install_fakes(monkeypatch, events, _FakePool(events), server_fails=True)
    monkeypatch.setattr(_app, "run_supervisor", _real_run_supervisor)

    result = await asyncio.to_thread(invoke, ["--supervisor", "--ipc-pipe", "p"])

    assert isinstance(result.exception, RuntimeError)
    assert str(result.exception) == "serving failed"


_CHAIN = (_SUPERVISOR_LOGGER, "uipath._cli", "uipath")


@contextlib.contextmanager
def _fresh_logger_chain() -> Iterator[logging.Logger]:
    chain = [logging.getLogger(name) for name in _CHAIN]
    saved = [(item.handlers[:], item.level, item.propagate) for item in chain]
    for item in chain:
        item.handlers.clear()
        item.setLevel(logging.NOTSET)
        item.propagate = True
    children = [
        child
        for name, child in logging.root.manager.loggerDict.items()
        if name.startswith(f"{_SUPERVISOR_LOGGER}.")
        and isinstance(child, logging.Logger)
    ]
    propagation = [child.propagate for child in children]
    for child in children:
        child.propagate = True
    try:
        yield chain[0]
    finally:
        for child, propagates in zip(children, propagation, strict=True):
            child.propagate = propagates
        for item, (kept, kept_level, propagates) in zip(chain, saved, strict=True):
            item.handlers[:] = kept
            item.setLevel(kept_level)
            item.propagate = propagates


@pytest.fixture
def clean_supervisor_logger() -> Iterator[logging.Logger]:
    with _fresh_logger_chain() as logger:
        yield logger


def test_the_fresh_logger_chain_propagates_whatever_ran_before() -> None:
    chain = [logging.getLogger(name) for name in _CHAIN]
    found = [item.propagate for item in chain]
    for item in chain:
        item.propagate = False
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    try:
        with _fresh_logger_chain():
            logging.getLogger("uipath").addHandler(handler)
            logging.getLogger(f"{_SUPERVISOR_LOGGER}._pool").warning("a pool message")
            inside = [item.propagate for item in chain]
        after = [item.propagate for item in chain]
    finally:
        for item, propagates in zip(chain, found, strict=True):
            item.propagate = propagates
        logging.getLogger("uipath").removeHandler(handler)

    assert "a pool message" in stream.getvalue()
    assert inside == [True, True, True]
    assert after == [False, False, False]
    assert handler not in logging.getLogger("uipath").handlers


async def _run_with_idle_supervisor(
    monkeypatch: pytest.MonkeyPatch,
    root_handlers: list[logging.Handler] | None = None,
) -> None:
    monkeypatch.setattr(logging.getLogger(), "handlers", root_handlers or [])

    async def idle(config: SupervisorConfig) -> None:
        return None

    monkeypatch.setattr(_app, "start_supervisor", idle)
    await asyncio.to_thread(_real_run_supervisor, SupervisorConfig("p"))


async def test_the_supervisor_logs_are_shown_on_stderr_at_info(
    monkeypatch: pytest.MonkeyPatch,
    clean_supervisor_logger: logging.Logger,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _run_with_idle_supervisor(monkeypatch)

    logging.getLogger(f"{_SUPERVISOR_LOGGER}._pool").info("a pool message")

    assert "a pool message" in capsys.readouterr().err


async def test_the_log_handler_is_added_once(
    monkeypatch: pytest.MonkeyPatch,
    clean_supervisor_logger: logging.Logger,
) -> None:
    await _run_with_idle_supervisor(monkeypatch)
    await _run_with_idle_supervisor(monkeypatch)

    assert len(clean_supervisor_logger.handlers) == 1


async def test_no_log_handler_is_added_when_the_root_logger_has_one(
    monkeypatch: pytest.MonkeyPatch, clean_supervisor_logger: logging.Logger
) -> None:
    await _run_with_idle_supervisor(monkeypatch, [logging.NullHandler()])

    assert clean_supervisor_logger.handlers == []


async def test_no_log_handler_is_added_when_the_logger_has_one(
    monkeypatch: pytest.MonkeyPatch,
    clean_supervisor_logger: logging.Logger,
) -> None:
    own = logging.NullHandler()
    clean_supervisor_logger.addHandler(own)

    await _run_with_idle_supervisor(monkeypatch)

    assert clean_supervisor_logger.handlers == [own]


def _cli_logging(level: int) -> io.StringIO:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    cli_logger = logging.getLogger("uipath")
    cli_logger.addHandler(handler)
    cli_logger.setLevel(level)
    cli_logger.propagate = False
    return stream


async def test_a_supervisor_record_is_written_once_under_the_cli_logging(
    monkeypatch: pytest.MonkeyPatch,
    clean_supervisor_logger: logging.Logger,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream = _cli_logging(logging.INFO)

    await _run_with_idle_supervisor(monkeypatch)
    logging.getLogger(f"{_SUPERVISOR_LOGGER}._pool").info("a pool message")

    assert stream.getvalue() == "a pool message\n"
    assert "a pool message" not in capsys.readouterr().err
    assert clean_supervisor_logger.handlers == []


async def test_an_info_record_gets_through_when_the_inherited_level_is_higher(
    monkeypatch: pytest.MonkeyPatch, clean_supervisor_logger: logging.Logger
) -> None:
    stream = _cli_logging(logging.WARNING)

    await _run_with_idle_supervisor(monkeypatch)
    logging.getLogger(f"{_SUPERVISOR_LOGGER}._pool").info("a pool message")

    assert stream.getvalue() == "a pool message\n"
    assert clean_supervisor_logger.handlers == []


async def test_an_inherited_debug_level_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, clean_supervisor_logger: logging.Logger
) -> None:
    _cli_logging(logging.DEBUG)

    await _run_with_idle_supervisor(monkeypatch)

    assert clean_supervisor_logger.level == logging.NOTSET
    assert clean_supervisor_logger.getEffectiveLevel() == logging.DEBUG


async def test_an_interrupt_is_a_clean_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def interrupted(config: SupervisorConfig) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(_app, "start_supervisor", interrupted)

    await asyncio.to_thread(_real_run_supervisor, SupervisorConfig("p"))


class _SignalHandlers:
    def __init__(self) -> None:
        self.added: dict[int, Any] = {}
        self.removed: list[int] = []


@pytest.fixture
async def signal_handlers(monkeypatch: pytest.MonkeyPatch) -> _SignalHandlers:
    recorded = _SignalHandlers()
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop,
        "add_signal_handler",
        lambda sig, callback: recorded.added.update({sig: callback}),
    )
    monkeypatch.setattr(loop, "remove_signal_handler", recorded.removed.append)
    return recorded


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM is a POSIX signal")
async def test_sigterm_cancels_the_supervisor_task_once(
    signal_handlers: _SignalHandlers,
) -> None:
    cleaned = False

    async def supervise() -> bool:
        nonlocal cleaned
        with _app._cancel_on_sigterm() as terminated:
            asyncio.get_running_loop().call_later(
                0.05, signal_handlers.added[signal.SIGTERM]
            )
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                signal_handlers.added[signal.SIGTERM]()
                await asyncio.sleep(0.2)
                cleaned = True
                return terminated()
        return False

    assert await asyncio.create_task(supervise()) is True
    assert cleaned is True


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM is a POSIX signal")
async def test_sigterm_while_the_pool_starts_closes_what_was_opened(
    monkeypatch: pytest.MonkeyPatch,
    signal_handlers: _SignalHandlers,
    capsys: pytest.CaptureFixture[str],
) -> None:
    events = _Events()

    class StartingPool(_FakePool):
        async def start(self) -> None:
            await super().start()
            asyncio.get_running_loop().call_soon(signal_handlers.added[signal.SIGTERM])
            await asyncio.sleep(30)

    _install_fakes(monkeypatch, events, StartingPool(events))

    await _app.start_supervisor(SupervisorConfig("p"))

    assert events.names == ["create_source", "pool.start", "pool.aclose", "hub.aclose"]
    assert "Shutting down" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM is a POSIX signal")
async def test_the_sigterm_handler_is_removed_when_the_supervisor_ends(
    signal_handlers: _SignalHandlers,
) -> None:
    with _app._cancel_on_sigterm() as terminated:
        assert list(signal_handlers.added) == [signal.SIGTERM]
        assert signal_handlers.removed == []
    assert signal_handlers.removed == [signal.SIGTERM]
    assert terminated() is False


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM is a POSIX signal")
async def test_sigterm_is_restored_to_what_it_was() -> None:
    def previous(signum: int, frame: Any) -> None:
        return None

    original = signal.signal(signal.SIGTERM, previous)
    try:
        with _app._cancel_on_sigterm():
            assert signal.getsignal(signal.SIGTERM) is not previous
        assert signal.getsignal(signal.SIGTERM) is previous
    finally:
        signal.signal(signal.SIGTERM, original)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows has no SIGTERM handler")
async def test_no_sigterm_handler_is_installed_on_windows() -> None:
    before = signal.getsignal(signal.SIGTERM)
    with _app._cancel_on_sigterm() as terminated:
        assert signal.getsignal(signal.SIGTERM) is before
    assert terminated() is False


async def test_create_source_builds_a_pool_of_spawned_workers() -> None:
    from uipath._cli._supervisor._output import OutputHub
    from uipath._cli._supervisor._spawn import SpawnFactory

    pool = await _app.create_source(
        SupervisorConfig("p", 4, 2, "spawn", 9), OutputHub()
    )

    assert pool.model == SpawnFactory.model
    assert pool.ready_count == 0


@pytest.mark.timeout(120)
def test_the_supervisor_process_imports_nothing_heavy() -> None:
    code = (
        "import sys, uipath._cli.cli_server, uipath._cli._supervisor._app;"
        f"print([m for m in {HEAVY!r} if m in sys.modules])"
    )

    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert out.stdout.strip() == "[]"


@pytest.mark.timeout(120)
def test_the_supervisor_path_imports_nothing_heavy_when_it_runs() -> None:
    code = (
        "import sys\n"
        "from click.testing import CliRunner\n"
        "from uipath._cli import cli_server\n"
        "from uipath._cli._supervisor import _app\n"
        "_app.run_supervisor = lambda config: None\n"
        "result = CliRunner().invoke("
        "cli_server.server, ['--supervisor', '--ipc-pipe', 'p'])\n"
        "assert result.exit_code == 0, result.output\n"
        f"print([m for m in {HEAVY!r} if m in sys.modules])"
    )

    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert out.stdout.strip() == "[]"


@pytest.mark.timeout(120)
async def test_the_supervisor_serves_server_info() -> None:
    pipe = unique_pipe("uipath-supervisor-test")
    command, env = server_command(
        "--ipc-pipe", pipe, "--supervisor", "--max-jobs", "2", "--spares", "1"
    )
    lines: queue.Queue[str | None] = queue.Queue()
    process = subprocess.Popen(
        command,
        env={
            **(os.environ if env is None else env),
            "UIPATH_SERVER_WORKER_MODEL": "spawn",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    def read_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line.rstrip("\r\n"))
        lines.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    try:
        seen: list[str] = []
        while True:
            line = await asyncio.to_thread(lines.get, True, 100)
            assert line is not None, f"the supervisor ended: {seen}"
            seen.append(line)
            if line.startswith("Supervisor listening on pipe"):
                break

        async def ask(proxy: Any) -> Any:
            return await proxy.GetServerInfo()

        info = await with_proxy(pipe, ask)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        reader.join(10)
        if process.stdout is not None:
            process.stdout.close()
        remove_stale_pipe(pipe)

    assert line == (
        f"Supervisor listening on pipe '{pipe}' (spawn workers, up to 2 jobs at once)"
    )
    assert (info.workerModel, info.maxConcurrentJobs, info.readyWorkers) == (
        "spawn",
        2,
        1,
    )
    assert Capability.CONCURRENT_JOBS in info.capabilities
    assert Capability.FORCE_STOP in info.capabilities


def test_the_runtime_version_option_is_exported_to_the_environment(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UIPATH_SERVER_RUNTIME_VERSION", raising=False)

    result = CliRunner().invoke(
        cli_server.server,
        ["--supervisor", "--ipc-pipe", "p", "--runtime-version", "9.9.9"],
    )

    assert result.exit_code == 0, result.output
    assert os.environ["UIPATH_SERVER_RUNTIME_VERSION"] == "9.9.9"
    assert calls.supervisor == [SupervisorConfig("p")]


def test_the_runtime_version_from_the_variable_alone_is_used(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UIPATH_SERVER_RUNTIME_VERSION", raising=False)
    seen: list[str | None] = []
    monkeypatch.setattr(
        _app,
        "run_supervisor",
        lambda config: seen.append(os.environ.get("UIPATH_SERVER_RUNTIME_VERSION")),
    )

    result = CliRunner().invoke(
        cli_server.server,
        ["--supervisor", "--ipc-pipe", "p"],
        env={"UIPATH_SERVER_RUNTIME_VERSION": "8.8.8"},
    )

    assert result.exit_code == 0, result.output
    assert seen == ["8.8.8"]


def test_no_runtime_version_leaves_the_environment_alone(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UIPATH_SERVER_RUNTIME_VERSION", raising=False)

    result = invoke(["--supervisor", "--ipc-pipe", "p"])

    assert result.exit_code == 0, result.output
    assert "UIPATH_SERVER_RUNTIME_VERSION" not in os.environ


def test_the_help_lists_the_runtime_version_option() -> None:
    result = invoke(["--help"])

    assert "--runtime-version" in result.output


def test_the_guard_of_this_module_puts_the_runtime_version_back(
    calls: _Calls,
) -> None:
    name = "UIPATH_SERVER_RUNTIME_VERSION"
    os.environ.pop(name, None)
    seen: list[str | None] = []
    with _restored_runtime_version():
        result = invoke(
            ["--supervisor", "--ipc-pipe", "p", "--runtime-version", "9.9.9"]
        )
        seen.append(os.environ.get(name))
    assert result.exit_code == 0, result.output
    assert seen == ["9.9.9"]
    assert name not in os.environ

    os.environ[name] = "3.3.3"
    with _restored_runtime_version():
        invoke(["--supervisor", "--ipc-pipe", "p", "--runtime-version", "9.9.9"])
    assert os.environ[name] == "3.3.3"


@pytest.mark.parametrize(
    ("option", "environment_variable", "default"),
    [
        ("--supervisor", "UIPATH_SERVER_SUPERVISOR", "off"),
        ("--max-jobs", "UIPATH_SERVER_MAX_JOBS", "8"),
        ("--spares", "UIPATH_SERVER_SPARES", "1"),
        ("--runtime-version", "UIPATH_SERVER_RUNTIME_VERSION", "installed"),
    ],
)
def test_the_help_of_a_supervisor_option_names_its_default_and_variable(
    option: str, environment_variable: str, default: str
) -> None:
    param = next(p for p in cli_server.server.params if option in p.opts)
    entry = getattr(param, "help", None) or ""

    assert f"${environment_variable}" in entry
    assert f"default: {default}" in entry


@pytest.mark.parametrize(
    "option",
    [
        ["--client-socket", "/tmp/c"],
        ["--server-socket", "/tmp/s"],
        ["--port", "1234"],
        ["--tcp"],
    ],
)
def test_the_usage_error_for_http_options_names_the_options_to_drop(
    calls: _Calls, option: list[str]
) -> None:
    result = invoke(["--supervisor", "--ipc-pipe", "p", *option])

    assert result.exit_code == 2
    assert f"drop {option[0]}" in result.output
