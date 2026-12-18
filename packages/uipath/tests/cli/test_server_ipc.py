"""Tests for the uipath-ipc runtime server channel.

The server hosts ``IPythonRuntimeServer`` (RunJob / StopJob) on a named pipe
alongside the HTTP channel when ``--ipc-pipe`` names one (see
``test_server_transport.py`` for the channel composition). Mirrors
``test_server.py`` (the HTTP path) but drives the pipe with a Python
``uipath-ipc`` client.

Requires ``uipath-ipc`` to be installed. ``RunJob`` success runs the real
runtime (like ``test_server.test_start_job_success``); the rest exercise the IPC
wiring and env isolation without it.
"""

import asyncio
import json
import logging
import os
import sys
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, cast

import click
import pytest
from uipath_ipc import (
    IpcClient,
    IpcServer,
    Message,
    NamedPipeClientTransport,
    NamedPipeServerTransport,
)

from tests.cli.utils.supervisor import (  # noqa: F401
    fresh_server_state,
    no_default_event_loop,
)
from uipath._cli import _server_core
from uipath._cli._job_api import IPythonJobApi
from uipath._cli._server_contract import runtime_version
from uipath._cli.cli_server import (
    IPythonRuntimeServer,
    PythonRuntimeService,
    PythonServerRunJobResult,
    start_ipc_server,
)

_pipe_counter = 0


@pytest.fixture(autouse=True)
def forget_early_stops() -> Any:
    # Every server these tests start shares the process-wide server state.
    yield
    _server_core._state.early_stops.clear()


def _unique_pipe() -> str:
    global _pipe_counter
    _pipe_counter += 1
    return f"uipath-ipc-test-{os.getpid()}-{_pipe_counter}"


def _serve_in_background(pipe_name: str) -> None:
    """Run the IPC server on its own event loop in a daemon thread.

    ``asyncio.new_event_loop()`` yields the per-OS default loop — Proactor on
    Windows (required for named pipes), Selector on Linux (CoreFxPipe UDS).
    """

    def run_server() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(start_ipc_server(pipe_name))
        except asyncio.CancelledError:
            pass
        finally:
            loop.close()

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    _wait_until_ready(pipe_name)


async def _with_proxy(pipe_name: str, fn: Callable[[Any], Awaitable[Any]]) -> Any:
    """Connect a uipath-ipc client to the pipe, run ``fn(proxy)``, then close."""
    client = IpcClient(transport=NamedPipeClientTransport(pipe_name))
    try:
        # get_proxy is by-contract; the abstract interface is exactly what it wants.
        proxy = client.get_proxy(IPythonRuntimeServer)  # type: ignore[type-abstract]
        return await fn(proxy)
    finally:
        await client.aclose()


async def _wait_until_entered(
    entered: threading.Event, job: "asyncio.Task[Any]", timeout: float = 30.0
) -> None:
    """Wait for a job's command to start; fail if the job ends first or time runs out."""
    deadline = time.monotonic() + timeout
    while not entered.is_set():
        if job.done():
            pytest.fail(f"the job ended before its command started: {job.result()!r}")
        if time.monotonic() > deadline:
            pytest.fail(f"the command did not start within {timeout}s")
        await asyncio.sleep(0.01)


def _wait_until_ready(pipe_name: str, timeout: float = 10.0) -> None:
    """Poll the pipe until the IPC server answers, instead of a fixed sleep.

    A fixed ``sleep`` races the server's startup under load; this connects a real
    client and calls ``Register`` until it succeeds (or times out).
    """
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            asyncio.run(_with_proxy(pipe_name, lambda p: p.Register()))
            return
        except Exception as e:  # server not accepting connections yet
            last_err = e
            time.sleep(0.05)
    raise TimeoutError(
        f"IPC server on pipe {pipe_name!r} not ready within {timeout}s: {last_err}"
    )


def create_uipath_json(
    script_path: str, entrypoint_name: str = "main"
) -> dict[str, Any]:
    return {"functions": {entrypoint_name: f"{script_path}:main"}}


SIMPLE_SCRIPT = """
from dataclasses import dataclass

@dataclass
class Input:
    message: str
    repeat: int = 1

def main(input: Input) -> str:
    return (input.message + " ") * input.repeat
"""


JOB_ID = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"


class TestIpcServer:
    @pytest.fixture
    def pipe(self):
        pipe_name = _unique_pipe()
        _serve_in_background(pipe_name)
        # Daemon thread; the server blocks in serve_forever and is torn down when
        # the process exits (mirrors test_server.py's background HTTP server).
        yield pipe_name

    def test_run_job_success(self, pipe, temp_dir):
        """A real 'run' job executes and writes output.json (needs the runtime)."""
        script_file = "entrypoint.py"
        with open(os.path.join(temp_dir, script_file), "w") as f:
            f.write(SIMPLE_SCRIPT)
        with open(os.path.join(temp_dir, "uipath.json"), "w") as f:
            json.dump(create_uipath_json(script_file), f)

        input_file = os.path.join(temp_dir, "input.json")
        with open(input_file, "w") as f:
            json.dump({"message": "Hello", "repeat": 3}, f)
        output_file = os.path.join(temp_dir, "output.json")

        request = {
            "jobKey": "job-123",
            "command": "run",
            "args": ["main", "--input-file", input_file, "--output-file", output_file],
            "workingDirectory": temp_dir,
            "environmentVariables": {},
        }
        result = asyncio.run(_with_proxy(pipe, lambda p: p.RunJob(request)))

        assert result.exitCode == 0
        assert result.error is None
        assert result.reason == "completed"
        assert os.path.exists(output_file)
        with open(output_file, "r") as f:
            assert "Hello" in f.read()

    def test_run_job_unknown_command(self, pipe):
        request = {"jobKey": "job-1", "command": "does_not_exist"}
        result = asyncio.run(_with_proxy(pipe, lambda p: p.RunJob(request)))
        assert result.exitCode != 0
        assert "Unknown command" in (result.error or "")

    def test_run_job_missing_command(self, pipe):
        """Absent/empty Command is rejected before the job core is touched."""
        result = asyncio.run(_with_proxy(pipe, lambda p: p.RunJob({"jobKey": "job-1"})))
        assert result.exitCode != 0
        assert "command" in (result.error or "")

    def test_run_job_accepts_resume_version(self, pipe):
        request = {
            "jobKey": "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
            "resumeVersion": 4,
            "command": "does_not_exist",
        }
        result = asyncio.run(_with_proxy(pipe, lambda p: p.RunJob(request)))

        assert "Unknown command" in (result.error or "")

    def test_stop_job_accepts_resume_version_and_force_stop(self, pipe):
        request = {
            "jobKey": "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
            "resumeVersion": 2,
            "forceStop": True,
        }
        result = asyncio.run(_with_proxy(pipe, lambda p: p.StopJob(request)))

        assert result is True

    def test_stop_job_for_an_unknown_key_reports_it_is_not_running(self, pipe):
        result = asyncio.run(
            _with_proxy(
                pipe, lambda p: p.StopJob({"jobKey": "job-1", "forceStop": True})
            )
        )
        assert result is True

    @pytest.fixture
    def quick_command(self, monkeypatch: pytest.MonkeyPatch) -> str:
        @click.command()
        def quick() -> None:
            pass

        monkeypatch.setitem(_server_core.COMMANDS, "quick", quick)
        return "quick"

    @pytest.mark.parametrize("version", [True, False, 1.0, "1"])
    def test_bad_resume_version_cannot_stop_an_integer_attempt(
        self, pipe, version, quick_command
    ):
        async def drive(proxy: Any) -> Any:
            stopped = await proxy.StopJob({"jobKey": JOB_ID, "resumeVersion": version})
            run = await proxy.RunJob(
                {
                    "jobKey": JOB_ID,
                    "resumeVersion": int(version),
                    "command": quick_command,
                }
            )
            return stopped, run

        stopped, run = asyncio.run(_with_proxy(pipe, drive))
        assert stopped is False
        assert run.reason == "completed"

    def test_early_stop_does_not_pin_the_tenant_of_a_skipped_job(
        self, pipe, quick_command
    ):
        async def drive(proxy: Any) -> Any:
            attempt = {"jobKey": JOB_ID, "resumeVersion": 1}
            assert await proxy.StopJob(attempt)
            first = {**attempt, "command": quick_command, "job": {"tenantId": "a"}}
            stopped = await proxy.RunJob(first)
            other = await proxy.RunJob(
                {"jobKey": "other", "command": quick_command, "job": {"tenantId": "b"}}
            )
            retry = await proxy.RunJob(first)
            return stopped, other, retry

        stopped, other, retry = asyncio.run(_with_proxy(pipe, drive))
        assert stopped.reason == "stopped"
        assert other.reason == "completed"
        assert retry.reason == "tenant_mismatch"

    def test_bad_working_directory_does_not_pin_the_tenant(
        self, pipe, quick_command, tmp_path
    ):
        async def drive(proxy: Any) -> Any:
            bad = await proxy.RunJob(
                {
                    "command": quick_command,
                    "job": {"tenantId": "a"},
                    "workingDirectory": str(tmp_path / "missing"),
                }
            )
            other = await proxy.RunJob(
                {"command": quick_command, "job": {"tenantId": "b"}}
            )
            return bad, other

        bad, other = asyncio.run(_with_proxy(pipe, drive))
        assert "working directory" in bad.error
        assert other.reason == "completed"

    def test_conflicting_organization_variable_does_not_pin_a_tenant(
        self, pipe, quick_command
    ):
        async def drive(proxy: Any) -> Any:
            refused = await proxy.RunJob(
                {
                    "command": quick_command,
                    "job": {"tenantId": "a", "organizationId": "org"},
                    "userVariables": {"UIPATH_ORGANIZATION_ID": "other"},
                }
            )
            accepted = await proxy.RunJob(
                {"command": quick_command, "job": {"tenantId": "b"}}
            )
            return refused, accepted

        refused, accepted = asyncio.run(_with_proxy(pipe, drive))
        assert refused.reason == "tenant_mismatch"
        assert accepted.reason == "completed"

    def test_bad_start_cannot_consume_a_pending_stop(self, pipe):
        async def drive(proxy: Any) -> Any:
            attempt = {"jobKey": JOB_ID, "resumeVersion": 1}
            assert await proxy.StopJob(attempt)
            invalid = await proxy.RunJob(
                {"jobKey": JOB_ID, "resumeVersion": True, "command": "run"}
            )
            valid = await proxy.RunJob({**attempt, "command": "run"})
            return invalid, valid

        invalid, valid = asyncio.run(_with_proxy(pipe, drive))
        assert invalid.reason == "failed"
        assert "resumeVersion" in invalid.error
        assert valid.reason == "stopped"

    @pytest.mark.parametrize("fields", [{"forceStop": "false"}, {"jobKey": 1}])
    def test_stop_rejects_malformed_fields(self, pipe, fields):
        request = {"jobKey": JOB_ID, **fields}
        assert asyncio.run(_with_proxy(pipe, lambda p: p.StopJob(request))) is False

    @pytest.mark.parametrize("key", ["", None])
    def test_stop_for_an_empty_key_cannot_cancel_an_anonymous_run(
        self, pipe, key, quick_command
    ):
        async def drive(proxy: Any) -> Any:
            assert await proxy.StopJob({"jobKey": key}) is True
            return await proxy.RunJob({"jobKey": key, "command": quick_command})

        assert asyncio.run(_with_proxy(pipe, drive)).reason == "completed"

    def test_run_rejects_a_non_string_job_key(self, pipe):
        request = {"jobKey": 1, "command": "run"}
        result = asyncio.run(_with_proxy(pipe, lambda p: p.RunJob(request)))
        assert result.reason == "failed"
        assert "jobKey" in result.error

    def test_get_server_info_describes_a_single_job_server(self, pipe):
        info = asyncio.run(_with_proxy(pipe, lambda p: p.GetServerInfo()))

        assert (info.protocolVersion, info.workerModel, info.maxConcurrentJobs) == (
            2,
            "inline",
            1,
        )
        assert (info.runningJobs, info.readyWorkers) == (0, 1)
        assert info.capabilities == ["completion-reason", "typed-job"]
        assert info.runtimeVersion == runtime_version()

    def test_run_job_names_the_reason_for_a_failure(self, pipe):
        request = {"jobKey": "job-1", "command": "does_not_exist"}
        result = asyncio.run(_with_proxy(pipe, lambda p: p.RunJob(request)))

        assert result.exitCode == 1
        assert result.reason == "failed"

    def test_run_job_names_the_reason_for_a_missing_command(self, pipe):
        result = asyncio.run(_with_proxy(pipe, lambda p: p.RunJob({"jobKey": "job-1"})))

        assert result.exitCode == 1
        assert result.reason == "failed"

    def test_run_job_names_the_reason_for_a_stop_before_the_start(self, pipe):
        job_key = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"

        async def stop_then_run(proxy: Any) -> Any:
            await proxy.StopJob({"jobKey": job_key, "forceStop": True})
            return await proxy.RunJob({"jobKey": job_key, "command": "run"})

        result = asyncio.run(_with_proxy(pipe, stop_then_run))

        assert (result.exitCode, result.reason) == (143, "stopped")

    def test_a_job_that_exits_with_the_stop_code_by_itself_has_failed(self, pipe):
        @click.command()
        def exits_143() -> None:
            raise SystemExit(143)

        original = _server_core.COMMANDS.copy()
        _server_core.COMMANDS["exits_143"] = exits_143
        try:
            result = asyncio.run(
                _with_proxy(pipe, lambda p: p.RunJob({"command": "exits_143"}))
            )
        finally:
            _server_core.COMMANDS.clear()
            _server_core.COMMANDS.update(original)

        assert (result.exitCode, result.reason) == (143, "failed")

    def test_get_server_info_lists_the_job_scope_capability_only_with_a_provider(
        self, pipe
    ):
        @asynccontextmanager
        async def scope() -> AsyncIterator[None]:
            yield

        async def scenario(proxy: Any) -> tuple[Any, Any]:
            without = await proxy.GetServerInfo()
            _server_core.register_job_scope_provider(scope)
            try:
                with_provider = await proxy.GetServerInfo()
            finally:
                _server_core.register_job_scope_provider(None)
            return without, with_provider

        without, with_provider = asyncio.run(_with_proxy(pipe, scenario))

        assert "job-scope" not in without.capabilities
        assert with_provider.capabilities == [
            "completion-reason",
            "typed-job",
            "job-scope",
        ]

    @pytest.mark.timeout(120)
    def test_get_server_info_keeps_the_version_the_server_started_with(
        self, monkeypatch
    ):
        monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "start-label")
        pipe_name = _unique_pipe()
        _serve_in_background(pipe_name)
        entered = threading.Event()
        release = threading.Event()

        @click.command()
        def blocking_cmd() -> None:
            entered.set()
            release.wait(30)

        original = _server_core.COMMANDS.copy()
        _server_core.COMMANDS["blocking"] = blocking_cmd

        async def scenario(proxy: Any) -> tuple[Any, Any]:
            job = asyncio.create_task(
                proxy.RunJob(
                    {
                        "command": "blocking",
                        "environmentVariables": {
                            "UIPATH_SERVER_RUNTIME_VERSION": "job-label"
                        },
                    }
                )
            )
            try:
                await _wait_until_entered(entered, job)
                during = await proxy.GetServerInfo()
            finally:
                release.set()
            await job
            after = await proxy.GetServerInfo()
            return during, after

        try:
            during, after = asyncio.run(_with_proxy(pipe_name, scenario))
        finally:
            release.set()
            _server_core.COMMANDS.clear()
            _server_core.COMMANDS.update(original)

        assert during.runtimeVersion == "start-label"
        assert after.runtimeVersion == "start-label"

    @pytest.mark.timeout(120)
    def test_get_server_info_counts_a_running_job_without_a_key(self, pipe):
        entered = threading.Event()
        release = threading.Event()

        @click.command()
        def blocking_cmd() -> None:
            entered.set()
            release.wait(30)

        original = _server_core.COMMANDS.copy()
        _server_core.COMMANDS["blocking"] = blocking_cmd

        async def scenario(proxy: Any) -> tuple[Any, Any, Any]:
            job = asyncio.create_task(proxy.RunJob({"command": "blocking"}))
            try:
                await _wait_until_entered(entered, job)
                during = await proxy.GetServerInfo()
            finally:
                release.set()
            result = await job
            after = await proxy.GetServerInfo()
            return during, result, after

        try:
            during, result, after = asyncio.run(_with_proxy(pipe, scenario))
        finally:
            release.set()
            _server_core.COMMANDS.clear()
            _server_core.COMMANDS.update(original)

        assert (during.runningJobs, during.readyWorkers) == (1, 0)
        assert result.exitCode == 0
        assert (after.runningJobs, after.readyWorkers) == (0, 1)


class TestIpcServerEnvIsolation:
    """Env vars must not leak between sequential jobs (as on the HTTP path)."""

    @pytest.fixture
    def pipe_with_spy(self):
        env_snapshots: list[dict[str, str]] = []

        @click.command()
        def spy_cmd() -> None:
            env_snapshots.append(dict(os.environ))

        original = _server_core.COMMANDS.copy()
        _server_core.COMMANDS["spy"] = spy_cmd

        pipe_name = _unique_pipe()
        _serve_in_background(pipe_name)
        try:
            yield pipe_name, env_snapshots
        finally:
            _server_core.COMMANDS.clear()
            _server_core.COMMANDS.update(original)

    def test_env_vars_do_not_leak_between_jobs(self, pipe_with_spy):
        pipe_name, env_snapshots = pipe_with_spy

        async def run_two(proxy: Any) -> None:
            await proxy.RunJob(
                {
                    "jobKey": "job-1",
                    "command": "spy",
                    "environmentVariables": {"TEST_VAR_A": "a"},
                }
            )
            await proxy.RunJob(
                {
                    "jobKey": "job-2",
                    "command": "spy",
                    "environmentVariables": {"TEST_VAR_B": "b"},
                }
            )

        asyncio.run(_with_proxy(pipe_name, run_two))

        assert len(env_snapshots) == 2
        run1, run2 = env_snapshots
        assert run1["TEST_VAR_A"] == "a"
        assert "TEST_VAR_B" not in run1
        assert run2["TEST_VAR_B"] == "b"
        assert "TEST_VAR_A" not in run2


class TestIpcContractFieldTransit:
    @staticmethod
    def _serve_spy(pipe_name: str, service: IPythonRuntimeServer) -> None:
        def run_server() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def main() -> None:
                server = IpcServer(
                    transport=NamedPipeServerTransport(pipe_name),
                    services={IPythonRuntimeServer: service},
                    request_timeout=None,
                )
                async with server:
                    await server.serve_forever()

            try:
                loop.run_until_complete(main())
            except asyncio.CancelledError:
                pass
            finally:
                loop.close()

        threading.Thread(target=run_server, daemon=True).start()
        _wait_until_ready(pipe_name)

    def test_all_wire_fields_arrive_intact(self):
        received: list[Any] = []

        class SpyService(IPythonRuntimeServer):
            async def Register(self, message: Any) -> bool:
                return True

            async def RunJob(
                self, request: Any, *, message: Any = None
            ) -> PythonServerRunJobResult:
                received.append(request)
                return PythonServerRunJobResult(exitCode=0)

            async def StopJob(self, request: Any) -> bool:
                received.append(request)
                return True

        pipe = _unique_pipe()
        self._serve_spy(pipe, SpyService())
        received.clear()  # drop the readiness probe's StopJob

        job_key = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"

        async def drive(proxy: Any) -> None:
            await proxy.RunJob(
                {
                    "jobKey": job_key,
                    "resumeVersion": 5,
                    "command": "run",
                    "args": "main --input-file in.json",
                    "workingDirectory": "/tmp/wd",
                    "environmentVariables": {"A": "1"},
                }
            )
            await proxy.StopJob(
                {"jobKey": job_key, "resumeVersion": 5, "forceStop": True}
            )

        asyncio.run(_with_proxy(pipe, drive))

        run_request, stop_request = received
        assert run_request.jobKey == job_key
        assert run_request.resumeVersion == 5
        assert run_request.command == "run"
        assert run_request.args == "main --input-file in.json"
        assert run_request.workingDirectory == "/tmp/wd"
        assert run_request.environmentVariables == {"A": "1"}

        assert stop_request.jobKey == job_key
        assert stop_request.resumeVersion == 5
        assert stop_request.forceStop is True


class TestPooledSinks:
    """Register is a readiness probe; RunJob derives the callback per request and installs sinks."""

    def test_register_is_a_readiness_probe(self):
        service = PythonRuntimeService()

        async def scenario() -> None:
            assert await service.Register(Message(client=cast(Any, object()))) is True

        asyncio.run(scenario())

    def test_register_without_a_client_is_a_noop(self):
        service = PythonRuntimeService()

        async def scenario() -> None:
            assert await service.Register(Message()) is True

        asyncio.run(scenario())

    def test_runjob_fails_loud_when_not_invoked_over_ipc(self, monkeypatch):
        """Only reachable by a direct call: the dispatcher always injects a Message with a client."""
        from uipath._cli import cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        ran: list[bool] = []

        async def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
            ran.append(True)
            return {"ExitCode": 0, "Error": None}

        monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)

        message: "Message[None]"
        message = Message()

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=JOB_ID, command="run", args=[], streamOutputOverIpc=True
        )

        async def scenario() -> Any:
            return await service.RunJob(request, message=message)

        result = asyncio.run(scenario())
        assert result.exitCode == 1
        assert "over IPC" in (result.error or "")
        assert ran == []

    @pytest.mark.parametrize(
        "job_key", ["", "job-9", "00000000-0000-0000-0000-000000000000"]
    )
    def test_runjob_without_a_real_job_key_fails_loudly(self, monkeypatch, job_key):
        from uipath._cli import _job_api, cli_server_ipc
        from uipath._cli.cli_server_ipc import (
            PythonRuntimeService,
            PythonServerRunRequest,
        )

        events: list[Any] = []
        monkeypatch.setattr(
            _job_api,
            "install_runtime_sinks",
            lambda jid, rv, cb, loop: events.append(("install", jid)),
        )

        async def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
            events.append("run")
            return {"ExitCode": 0, "Error": None}

        monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)

        class _Client:
            def get_callback(self, contract: Any) -> Any:
                return "CALLBACK"

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=job_key, command="run", args=[], streamOutputOverIpc=True
        )

        async def scenario() -> Any:
            return await service.RunJob(
                request, message=Message(client=cast(Any, _Client()))
            )

        result = asyncio.run(scenario())
        assert result.exitCode == 1
        assert "jobKey" in (result.error or "")
        assert events == []

    def test_runjob_without_streaming_does_not_need_a_job_key(self, monkeypatch):
        from uipath._cli import cli_server_ipc
        from uipath._cli.cli_server_ipc import (
            PythonRuntimeService,
            PythonServerRunRequest,
        )

        ran: list[bool] = []

        async def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
            ran.append(True)
            return {"ExitCode": 0, "Error": None}

        monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)

        service = PythonRuntimeService()
        request = PythonServerRunRequest(jobKey="", command="run", args=[])

        async def scenario() -> Any:
            return await service.RunJob(request)

        result = asyncio.run(scenario())
        assert result.exitCode == 0
        assert ran == [True]

    def test_pooled_streaming_works_over_a_real_pipe(self, monkeypatch):
        """No hand-fed ``message``: the dispatcher must inject it from the contract."""
        from uipath._cli import _job_api, cli_server_ipc

        installed: list[tuple[str, int | None]] = []
        real_install = _job_api.install_runtime_sinks

        def _record(
            jid: str, rv: int | None, cb: Any, loop: asyncio.AbstractEventLoop
        ) -> Any:
            installed.append((jid, rv))
            # Install for real: patching this away would leave the callback unused, so nothing
            # would notice if RunJob asked the peer for the wrong contract.
            return real_install(jid, rv, cb, loop)

        monkeypatch.setattr(_job_api, "install_runtime_sinks", _record)

        async def _fake_run(
            cmd, args, env, wd, on_run_start=None, on_run_end=None, **_: Any
        ):
            if on_run_start:
                on_run_start()
            # Emit through the installed sink, so a log line actually crosses the pipe.
            from uipath.runtime import output_sinks

            handler = cast(Any, output_sinks.get_log_handler())
            assert handler is not None, "the sinks were not installed for this job"
            handler.emit(
                logging.LogRecord(
                    "job", logging.INFO, "p", 1, "pooled %s", ("line",), None
                )
            )
            handler.flush_pending(timeout=10.0)
            if on_run_end:
                on_run_end()
            return {"ExitCode": 0, "Error": None}

        monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)

        delivered: list[tuple[str, Any]] = []

        class _Callback:
            async def SendLog(self, log: Any) -> None:
                delivered.append((log.jobKey, log))

            async def SetResult(self, result: Any) -> bool:
                return True

        pipe = _unique_pipe()
        _serve_in_background(pipe)

        async def scenario() -> Any:
            client = IpcClient(
                transport=NamedPipeClientTransport(pipe),
                callbacks={IPythonJobApi: _Callback()},
            )
            try:
                proxy = client.get_proxy(IPythonRuntimeServer)  # type: ignore[type-abstract]
                return await proxy.RunJob(
                    cast(
                        Any,
                        {
                            "jobKey": JOB_ID,
                            "resumeVersion": 2,
                            "command": "run",
                            "args": [],
                            "streamOutputOverIpc": True,
                        },
                    )
                )
            finally:
                await client.aclose()

        result = asyncio.run(scenario())
        assert result.error is None, result.error
        assert result.exitCode == 0
        assert installed == [(JOB_ID, 2)]
        # The contract passed to get_callback IS the endpoint key on the wire: ask for the wrong
        # one and every send is addressed to something the peer does not host.
        assert len(delivered) == 1, "no log line crossed the pooled callback"
        assert (delivered[0][1].jobKey, delivered[0][1].resumeVersion) == (JOB_ID, 2)
        assert delivered[0][1].message == "pooled line"

    def test_runjob_installs_the_sinks_from_the_request_callback(self, monkeypatch):
        from uipath._cli import _job_api, cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[tuple[Any, ...]] = []
        monkeypatch.setattr(
            _job_api,
            "install_runtime_sinks",
            lambda jid, rv, cb, loop: events.append(("install", jid, cb)),
        )
        monkeypatch.setattr(
            _job_api, "clear_runtime_sinks", lambda: events.append(("clear",))
        )

        async def _fake_run(
            cmd, args, env, wd, on_run_start=None, on_run_end=None, **_: Any
        ):
            if on_run_start:
                on_run_start()
            events.append(("run",))
            if on_run_end:
                on_run_end()
            return {"ExitCode": 0, "Error": None}

        monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)

        class _Client:
            def get_callback(self, contract: Any) -> Any:
                return "CALLBACK"

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=JOB_ID, command="run", args=[], streamOutputOverIpc=True
        )

        async def scenario() -> None:
            await service.RunJob(request, message=Message(client=_Client()))

        asyncio.run(scenario())
        assert events == [("install", JOB_ID, "CALLBACK"), ("run",), ("clear",)]

    def test_runjob_drains_pending_sends_before_returning(self, monkeypatch):
        from uipath._cli import _job_api, cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[str] = []

        class _Handler:
            async def aflush_pending(self, *a: Any, **k: Any) -> None:
                events.append("flush")

        monkeypatch.setattr(
            _job_api, "install_runtime_sinks", lambda jid, rv, cb, loop: _Handler()
        )
        monkeypatch.setattr(_job_api, "clear_runtime_sinks", lambda: None)

        async def _fake_run(
            cmd, args, env, wd, on_run_start=None, on_run_end=None, **_: Any
        ):
            if on_run_start:
                on_run_start()
            events.append("run")
            if on_run_end:
                on_run_end()
            return {"ExitCode": 0, "Error": None}

        monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)

        class _Client:
            def get_callback(self, contract: Any) -> Any:
                return "CALLBACK"

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=JOB_ID, command="run", args=[], streamOutputOverIpc=True
        )

        async def scenario() -> None:
            await service.RunJob(request, message=Message(client=_Client()))

        asyncio.run(scenario())
        assert events == ["run", "flush"]

    def test_runjob_skips_sinks_when_not_opted_in(self, monkeypatch):
        from uipath._cli import _job_api, cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[tuple[Any, ...]] = []
        monkeypatch.setattr(
            _job_api,
            "install_runtime_sinks",
            lambda jid, rv, cb, loop: events.append(("install",)),
        )
        monkeypatch.setattr(
            _job_api, "clear_runtime_sinks", lambda: events.append(("clear",))
        )

        async def _fake_run(
            cmd, args, env, wd, on_run_start=None, on_run_end=None, **_: Any
        ):
            if on_run_start:
                on_run_start()
            events.append(("run",))
            if on_run_end:
                on_run_end()
            return {"ExitCode": 0, "Error": None}

        monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)

        service = PythonRuntimeService()
        request = PythonServerRunRequest(jobKey="job-9", command="run", args=[])

        async def scenario() -> None:
            await service.RunJob(request, message=Message(client=None))

        asyncio.run(scenario())
        assert events == [("run",)]


class TestPooledTokenRefresh:
    """Every job run over IPC with a real job key renews its token, unasked."""

    @staticmethod
    def _fake_run(events: list[Any]) -> Any:
        async def run(
            cmd: Any,
            args: Any,
            env: Any,
            wd: Any,
            on_run_start: Any = None,
            on_run_end: Any = None,
            **_: Any,
        ) -> dict[str, Any]:
            if on_run_start:
                on_run_start()
            events.append(("run",))
            if on_run_end:
                on_run_end()
            return {"ExitCode": 0, "Error": None}

        return run

    @staticmethod
    def _spy_token_refresher(
        monkeypatch: pytest.MonkeyPatch, events: list[Any]
    ) -> None:
        from uipath._cli import _job_token

        class _Refresher:
            def stop(self) -> None:
                events.append(("stop-token",))

        def install(jid: str, rv: int | None, cb: Any, loop: Any) -> _Refresher:
            events.append(("install-token", jid, rv, cb))
            return _Refresher()

        monkeypatch.setattr(_job_token, "install_job_token_refresher", install)

    def test_runjob_installs_the_refresher_inside_the_run_and_removes_it_after(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from uipath._cli import _job_api, cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[Any] = []
        self._spy_token_refresher(monkeypatch, events)
        monkeypatch.setattr(
            _job_api,
            "install_runtime_sinks",
            lambda *a: events.append(("install-sinks",)),
        )
        monkeypatch.setattr(
            cli_server_ipc, "_run_command_isolated", self._fake_run(events)
        )

        class _Client:
            def get_callback(self, contract: Any) -> Any:
                return "CALLBACK"

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=JOB_ID,
            resumeVersion=4,
            command="run",
            args=[],
        )

        async def scenario() -> Any:
            return await service.RunJob(
                request, message=Message(client=cast(Any, _Client()))
            )

        result = asyncio.run(scenario())
        assert result.exitCode == 0, result.error
        # No sinks without streamOutputOverIpc; the refresher lives exactly as long as the run.
        assert events == [
            ("install-token", JOB_ID, 4, "CALLBACK"),
            ("run",),
            ("stop-token",),
        ]

    def test_both_opt_ins_install_both(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from uipath._cli import _job_api, cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[Any] = []
        self._spy_token_refresher(monkeypatch, events)
        monkeypatch.setattr(
            _job_api,
            "install_runtime_sinks",
            lambda *a: events.append(("install-sinks",)),
        )
        monkeypatch.setattr(
            _job_api, "clear_runtime_sinks", lambda: events.append(("clear",))
        )
        monkeypatch.setattr(
            cli_server_ipc, "_run_command_isolated", self._fake_run(events)
        )

        class _Client:
            def get_callback(self, contract: Any) -> Any:
                return "CALLBACK"

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=JOB_ID,
            command="run",
            args=[],
            streamOutputOverIpc=True,
        )

        async def scenario() -> Any:
            return await service.RunJob(
                request, message=Message(client=cast(Any, _Client()))
            )

        result = asyncio.run(scenario())
        assert result.exitCode == 0, result.error
        assert events == [
            ("install-sinks",),
            ("install-token", JOB_ID, None, "CALLBACK"),
            ("run",),
            ("clear",),
            ("stop-token",),
        ]

    @pytest.mark.parametrize(
        "job_key", ["", "job-9", "00000000-0000-0000-0000-000000000000"]
    )
    def test_a_bad_job_key_runs_the_job_without_renewal(
        self, monkeypatch: pytest.MonkeyPatch, job_key: str
    ) -> None:
        from uipath._cli import cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[Any] = []
        self._spy_token_refresher(monkeypatch, events)
        monkeypatch.setattr(
            cli_server_ipc, "_run_command_isolated", self._fake_run(events)
        )

        class _Client:
            def get_callback(self, contract: Any) -> Any:
                return "CALLBACK"

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=job_key,
            command="run",
            args=[],
        )

        async def scenario() -> Any:
            return await service.RunJob(
                request, message=Message(client=cast(Any, _Client()))
            )

        result = asyncio.run(scenario())
        # Renewal is optional: the job runs, without a refresher.
        assert result.exitCode == 0, result.error
        assert events == [("run",)]

    def test_without_ipc_the_job_runs_without_renewal(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from uipath._cli import cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[Any] = []
        self._spy_token_refresher(monkeypatch, events)
        monkeypatch.setattr(
            cli_server_ipc, "_run_command_isolated", self._fake_run(events)
        )

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey=JOB_ID,
            command="run",
            args=[],
        )

        async def scenario() -> Any:
            return await service.RunJob(request, message=Message())

        result = asyncio.run(scenario())
        assert result.exitCode == 0, result.error
        assert events == [("run",)]

    def test_stream_output_still_needs_a_real_job_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from uipath._cli import cli_server_ipc
        from uipath._cli.cli_server_ipc import PythonServerRunRequest

        events: list[Any] = []
        self._spy_token_refresher(monkeypatch, events)
        monkeypatch.setattr(
            cli_server_ipc, "_run_command_isolated", self._fake_run(events)
        )

        service = PythonRuntimeService()
        request = PythonServerRunRequest(
            jobKey="job-9",
            command="run",
            args=[],
            streamOutputOverIpc=True,
        )

        async def scenario() -> Any:
            return await service.RunJob(request, message=Message())

        result = asyncio.run(scenario())
        assert result.exitCode == 1
        assert (result.error or "").startswith("streamOutputOverIpc needs a 'jobKey'")
        assert events == []


async def test_todays_server_refuses_a_resume_from_another_runtime() -> None:
    from uipath._cli._server_admission import Admission
    from uipath._cli._server_contract import PythonJobSettings

    service = PythonRuntimeService(Admission("2.0.0"))
    request = _server_core_request(
        resumeVersion=1, job=PythonJobSettings(runtimeVersion="1.0.0")
    )

    result = await service.RunJob(request)

    assert (result.exitCode, result.reason) == (78, "runtime_mismatch")
    assert result.error is not None and "1.0.0" in result.error


async def test_the_inline_service_admits_by_the_version_it_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uipath._cli._server_contract import PythonJobSettings

    monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "9.9.9")
    service = PythonRuntimeService()
    monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "1.0.0")
    other = _server_core_request(
        resumeVersion=1, job=PythonJobSettings(runtimeVersion="1.0.0")
    )
    same = _server_core_request(
        resumeVersion=1, job=PythonJobSettings(runtimeVersion="9.9.9")
    )

    info = await service.GetServerInfo()
    refused = await service.RunJob(other)

    assert info.runtimeVersion == "9.9.9"
    assert (refused.exitCode, refused.reason) == (78, "runtime_mismatch")
    assert service._admission.refusal(same) is None


@pytest.mark.parametrize("private", [False, True])
async def test_queued_stop_releases_only_the_pending_reservation(
    monkeypatch: pytest.MonkeyPatch, private: bool
) -> None:
    from uipath._cli._server_admission import WORKER_START_FAILED
    from uipath._cli._server_contract import PythonJobSettings

    state = _server_core._ServerState()
    monkeypatch.setattr(_server_core, "_state", state)
    state.init()
    assert state.lock is not None
    service = PythonRuntimeService(report_start_failure=private)
    first = _server_core_request(job=PythonJobSettings(tenantId="a"))
    other = _server_core_request(jobKey="other", job=PythonJobSettings(tenantId="b"))
    async with state.lock:
        task = asyncio.create_task(service.RunJob(first))
        async with asyncio.timeout(5):
            while not state.executions:
                await asyncio.sleep(0)
            assert (await service.RunJob(other)).reason == "tenant_mismatch"
            assert await _server_core.stop_execution(first.jobKey)
            result = await task
            assert result.exitCode == 143
            assert result.reason == (WORKER_START_FAILED if private else "stopped")
    assert not service._pending
    assert service._admission.refusal(other) is None


async def test_todays_server_refuses_another_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uipath._cli import cli_server_ipc
    from uipath._cli._server_admission import Admission
    from uipath._cli._server_contract import PythonJobSettings

    async def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["on_admit"]()
        kwargs["on_run_start"]()
        return {"ExitCode": 0, "Error": None}

    monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", _fake_run)
    service = PythonRuntimeService(Admission("2.0.0"))
    first = _server_core_request(job=PythonJobSettings(tenantId="t1"))
    other = _server_core_request(job=PythonJobSettings(tenantId="t2"))

    await service.RunJob(first)
    result = await service.RunJob(other)

    assert (result.exitCode, result.reason) == (78, "tenant_mismatch")


async def test_todays_server_does_not_pin_a_request_it_answers_without_running() -> (
    None
):
    from uipath._cli._server_admission import Admission
    from uipath._cli._server_contract import PythonJobSettings

    service = PythonRuntimeService(Admission("2.0.0"))
    first = _server_core_request(
        command="does_not_exist", job=PythonJobSettings(tenantId="a")
    )
    other = _server_core_request(
        command="does_not_exist", job=PythonJobSettings(tenantId="b")
    )

    answered = await service.RunJob(first)
    result = await service.RunJob(other)

    assert answered.reason == "failed"
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error is not None and "Unknown command" in result.error


async def test_an_untyped_resume_is_not_refused() -> None:
    from uipath._cli._server_admission import Admission

    service = PythonRuntimeService(Admission("2.0.0"))
    request = _server_core_request(resumeVersion=1, command="does_not_exist")

    result = await service.RunJob(request)

    assert result.reason == "failed"
    assert "Unknown command" in (result.error or "")


def _server_core_request(**fields: Any) -> Any:
    from uipath._cli._server_contract import PythonServerRunRequest

    return PythonServerRunRequest(**{"jobKey": "job-1", "command": "run", **fields})


@pytest.mark.parametrize("value", ["text", ["a"], 3])
async def test_todays_server_answers_a_job_that_is_not_a_description(
    value: Any,
) -> None:
    service = PythonRuntimeService()

    result = await service.RunJob(_server_core_request(job=value))

    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error is not None and "'job'" in result.error


class _RunRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["on_admit"]()
        kwargs["on_run_start"]()
        self.calls.append(args)
        return {"ExitCode": 0, "Error": None}


def _confined_request(directory: Any, **fields: Any) -> Any:
    from uipath._cli._server_contract import PythonJobSettings

    return _server_core_request(
        workingDirectory=str(directory),
        job=PythonJobSettings(confineFileAccess=True),
        **fields,
    )


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _RunRecorder:
    from uipath._cli import cli_server_ipc

    recording = _RunRecorder()
    monkeypatch.setattr(cli_server_ipc, "_run_command_isolated", recording)
    return recording


@pytest.fixture
def confined(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    from uipath._cli import cli_server_ipc

    calls: list[tuple[Any, Any]] = []
    monkeypatch.setattr(
        cli_server_ipc, "confine", lambda read, write: calls.append((read, write))
    )
    return calls


async def test_a_classic_service_refuses_a_confined_job_without_running_it(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    service = PythonRuntimeService()

    result = await service.RunJob(_confined_request(tmp_path))

    assert (result.exitCode, result.reason) == (78, "confinement_unavailable")
    assert result.error
    assert recorder.calls == []
    assert confined == []


async def test_a_classic_service_does_not_list_file_confinement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uipath._cli import cli_server_ipc

    monkeypatch.setattr(cli_server_ipc, "landlock_abi", lambda: 7)
    monkeypatch.setattr(cli_server_ipc, "thread_count", lambda: 1)

    info = await PythonRuntimeService().GetServerInfo()

    assert "file-confinement" not in info.capabilities


@pytest.mark.parametrize(
    ("abi", "threads", "listed"),
    [
        (7, 1, True),
        (3, 1, True),
        (2, 1, False),
        (1, 1, False),
        (0, 1, False),
        (7, 2, False),
    ],
)
async def test_a_single_use_service_lists_file_confinement_where_it_can_confine(
    monkeypatch: pytest.MonkeyPatch, abi: int, threads: int, listed: bool
) -> None:
    from uipath._cli import cli_server_ipc

    monkeypatch.setattr(cli_server_ipc, "landlock_abi", lambda: abi)
    monkeypatch.setattr(cli_server_ipc, "thread_count", lambda: threads)

    info = await PythonRuntimeService(single_use=True).GetServerInfo()

    assert ("file-confinement" in info.capabilities) is listed


async def test_an_unreadable_thread_count_disables_only_confinement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uipath._cli import cli_server_ipc

    def unavailable() -> int:
        raise PermissionError("cannot count threads")

    monkeypatch.setattr(cli_server_ipc, "landlock_abi", lambda: 3)
    monkeypatch.setattr(cli_server_ipc, "thread_count", unavailable)
    info = await PythonRuntimeService(single_use=True).GetServerInfo()
    assert "file-confinement" not in info.capabilities
    assert "typed-job" in info.capabilities


async def test_a_single_use_service_refuses_a_job_it_cannot_confine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, recorder: _RunRecorder
) -> None:
    from uipath._cli import cli_server_ipc
    from uipath._cli._server_confinement import ConfinementUnavailable

    def refuse(read: Any, write: Any) -> None:
        raise ConfinementUnavailable("3 threads")

    monkeypatch.setattr(cli_server_ipc, "confine", refuse)

    result = await PythonRuntimeService(single_use=True).RunJob(
        _confined_request(tmp_path)
    )

    assert (result.exitCode, result.reason, result.error) == (
        78,
        "confinement_unavailable",
        "3 threads",
    )
    assert recorder.calls == []


async def test_a_single_use_service_runs_its_step_before_it_confines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, recorder: _RunRecorder
) -> None:
    from uipath._cli import cli_server_ipc

    events: list[str] = []
    monkeypatch.setattr(
        cli_server_ipc, "confine", lambda read, write: events.append("confine")
    )
    service = PythonRuntimeService(
        single_use=True, before_confine=lambda: events.append("step")
    )

    result = await service.RunJob(_confined_request(tmp_path))

    assert result.reason == "completed"
    assert events == ["step", "confine"]


async def test_a_job_is_refused_without_confinement_when_the_step_fails(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    def fail() -> None:
        raise PermissionError("no removal here")

    service = PythonRuntimeService(single_use=True, before_confine=fail)

    result = await service.RunJob(_confined_request(tmp_path))

    assert (result.exitCode, result.reason) == (78, "confinement_unavailable")
    assert "no removal here" in str(result.error)
    assert confined == []
    assert recorder.calls == []


async def test_a_job_that_does_not_ask_for_confinement_skips_the_step(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    steps: list[str] = []
    service = PythonRuntimeService(
        single_use=True, before_confine=lambda: steps.append("step")
    )

    result = await service.RunJob(_server_core_request(workingDirectory=str(tmp_path)))

    assert result.reason == "completed"
    assert steps == []


async def test_a_single_use_service_confines_with_the_paths_of_the_request(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    request = _confined_request(tmp_path)

    result = await PythonRuntimeService(single_use=True).RunJob(request)

    assert result.reason == "completed"
    ((readable, writable),) = confined
    assert str(tmp_path) in writable
    assert sys.prefix in readable
    assert len(recorder.calls) == 1


async def test_confined_worker_creates_temporary_directory_only_after_confinement(
    tmp_path: Any, recorder: _RunRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uipath._cli import cli_server_ipc

    temporary = tmp_path / "__uipath" / "tmp"

    def apply_rules(read: Any, write: Any) -> None:
        assert not temporary.exists()

    monkeypatch.setattr(cli_server_ipc, "confine", apply_rules)
    service = PythonRuntimeService(single_use=True)
    result = await service.RunJob(_confined_request(tmp_path))
    assert result.reason == "completed"
    assert temporary.is_dir()


async def test_temp_setup_failure_fails_the_job_and_retires_the_confined_worker(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    (tmp_path / "__uipath").write_text("not a directory")
    service = PythonRuntimeService(single_use=True)
    result = await service.RunJob(_confined_request(tmp_path))
    assert (result.exitCode, result.reason) == (1, "failed")
    assert "Cannot create job temporary directory" in str(result.error)
    assert len(confined) == 1
    assert "file-confinement" not in (await service.GetServerInfo()).capabilities
    second = await service.RunJob(_server_core_request(jobKey="job-2"))
    assert second.reason == "confinement_unavailable"
    assert recorder.calls == []


async def test_a_confined_job_gets_a_temp_directory_in_its_working_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    recorder: _RunRecorder,
    confined: list[tuple[Any, Any]],
) -> None:
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", "/previously/cached")

    await PythonRuntimeService(single_use=True).RunJob(_confined_request(tmp_path))

    expected = os.path.join(str(tmp_path), "__uipath", "tmp")
    assert recorder.calls[0][2]["TMPDIR"] == expected
    assert os.path.isdir(expected)
    assert tempfile.tempdir is None


async def test_relative_job_directory_resolves_from_the_attempt_before_chdir(
    tmp_path: Any,
    recorder: _RunRecorder,
    confined: list[tuple[Any, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = tmp_path / "launch"
    attempt = tmp_path / "attempt"
    for parent in (launch, attempt):
        (parent / "work").mkdir(parents=True)
    monkeypatch.chdir(launch)
    request = _confined_request(attempt)
    request.job.jobWorkingDirectory = "work"

    result = await PythonRuntimeService(single_use=True).RunJob(request)

    assert result.exitCode == 0
    assert recorder.calls[0][2]["TMPDIR"] == str(attempt / "work" / "__uipath" / "tmp")
    assert not (launch / "work" / "__uipath").exists()


async def test_confined_jobs_sharing_a_package_get_private_temp_directories(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    for index in range(2):
        work = tmp_path / str(index)
        work.mkdir()
        request = _confined_request(package)
        request.job.jobWorkingDirectory = str(work)
        result = await PythonRuntimeService(single_use=True).RunJob(request)
        assert result.exitCode == 0
        assert recorder.calls[index][2]["TMPDIR"] == str(work / "__uipath" / "tmp")
    assert not (package / "__uipath").exists()


async def test_a_confined_job_keeps_its_own_temp_directory(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    own = str(tmp_path / "own")
    request = _confined_request(tmp_path, environmentVariables={"TMPDIR": own})

    await PythonRuntimeService(single_use=True).RunJob(request)

    assert recorder.calls[0][2]["TMPDIR"] == own
    assert not (tmp_path / "__uipath").exists()


async def test_a_confined_job_keeps_the_temp_directory_of_its_user_variables(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    own = str(tmp_path / "own")
    request = _confined_request(tmp_path, userVariables={"TMPDIR": own})

    await PythonRuntimeService(single_use=True).RunJob(request)

    assert recorder.calls[0][2]["TMPDIR"] == own


@pytest.mark.usefixtures("fresh_server_state")
async def test_early_stop_precedes_irreversible_worker_setup(
    tmp_path: Any, confined: list[tuple[Any, Any]]
) -> None:
    _server_core._state.init()
    steps: list[str] = []
    service = PythonRuntimeService(
        single_use=True, before_confine=lambda: steps.append("prepare")
    )
    await _server_core.stop_execution("job-1", resume_version=2)
    result = await service.RunJob(_confined_request(tmp_path, resumeVersion=2))

    assert result.reason == "stopped"
    assert steps == []
    assert confined == []
    assert not (tmp_path / "__uipath").exists()


@pytest.mark.parametrize("confine_second", [True, False])
async def test_a_single_use_service_confines_one_job_only(
    tmp_path: Any,
    recorder: _RunRecorder,
    confined: list[tuple[Any, Any]],
    confine_second: bool,
) -> None:
    service = PythonRuntimeService(single_use=True)

    first = await service.RunJob(_confined_request(tmp_path))
    next_request = (
        _confined_request(tmp_path, jobKey="job-2")
        if confine_second
        else _server_core_request(jobKey="job-2")
    )
    second = await service.RunJob(next_request)

    assert first.reason == "completed"
    assert (second.exitCode, second.reason) == (78, "confinement_unavailable")
    assert len(confined) == 1
    assert len(recorder.calls) == 1


async def test_a_refused_confinement_does_not_pin_the_tenant(
    tmp_path: Any, recorder: _RunRecorder
) -> None:
    from uipath._cli._server_contract import PythonJobSettings

    service = PythonRuntimeService()
    refused = _server_core_request(
        workingDirectory=str(tmp_path),
        job=PythonJobSettings(tenantId="t1", confineFileAccess=True),
    )
    other = _server_core_request(job=PythonJobSettings(tenantId="t2"))

    await service.RunJob(refused)
    result = await service.RunJob(other)

    assert result.reason == "completed"


async def test_a_request_without_confinement_runs_as_before_on_a_single_use_service(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    from uipath._cli._server_contract import PythonJobSettings

    request = _server_core_request(
        workingDirectory=str(tmp_path), job=PythonJobSettings(confineFileAccess=False)
    )

    result = await PythonRuntimeService(single_use=True).RunJob(request)

    assert result.reason == "completed"
    assert confined == []
    assert "TMPDIR" not in recorder.calls[0][2]
    assert not (tmp_path / "__uipath").exists()


async def test_a_service_that_confined_a_job_does_not_offer_confinement_again(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    recorder: _RunRecorder,
    confined: list[tuple[Any, Any]],
) -> None:
    from uipath._cli import cli_server_ipc

    monkeypatch.setattr(cli_server_ipc, "landlock_abi", lambda: 7)
    monkeypatch.setattr(cli_server_ipc, "thread_count", lambda: 1)
    service = PythonRuntimeService(single_use=True)
    await service.RunJob(_confined_request(tmp_path))

    def forbidden() -> int:
        raise PermissionError("/proc is out of reach")

    monkeypatch.setattr(cli_server_ipc, "thread_count", forbidden)
    info = await service.GetServerInfo()

    assert "file-confinement" not in info.capabilities


async def test_a_confined_job_with_a_missing_working_directory_makes_no_directory(
    tmp_path: Any, recorder: _RunRecorder, confined: list[tuple[Any, Any]]
) -> None:
    missing = tmp_path / "missing"

    await PythonRuntimeService(single_use=True).RunJob(_confined_request(missing))

    assert not missing.exists()
    assert "TMPDIR" not in recorder.calls[0][2]


@pytest.mark.usefixtures("fresh_server_state")
async def test_a_confined_job_with_a_missing_working_directory_fails_like_an_unconfined_one(
    tmp_path: Any, confined: list[tuple[Any, Any]]
) -> None:
    from uipath._cli._server_contract import PythonJobSettings

    _server_core._state.init()
    missing = tmp_path / "missing"
    unconfined = _server_core_request(
        workingDirectory=str(missing), job=PythonJobSettings()
    )

    expected = await PythonRuntimeService(single_use=True).RunJob(unconfined)
    result = await PythonRuntimeService(single_use=True).RunJob(
        _confined_request(missing, jobKey="job-2")
    )

    assert (result.exitCode, result.reason) == (expected.exitCode, expected.reason)
    assert (result.exitCode, result.reason) == (1, "failed")
    assert result.error is not None
    assert "Cannot change to working directory" in result.error
    assert not missing.exists()
