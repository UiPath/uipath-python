import importlib.metadata
import subprocess
import sys
from dataclasses import dataclass

import pytest
from uipath_ipc.wire.serialization import from_wire, to_wire

from tests.cli.utils.supervisor import no_default_event_loop  # noqa: F401
from uipath._cli import _server_contract, _server_core, cli_server_ipc
from uipath._cli._server_contract import (
    Capability,
    IPythonRuntimeServer,
    JobEndReason,
    PythonServerInfo,
    PythonServerRunJobResult,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
    reason_for_exit_code,
    run_id,
    runtime_version,
)

FORBIDDEN = (
    "aiohttp",
    "uipath._cli._server_core",
    "uipath._cli._telemetry",
    "uipath._cli.cli_server_ipc",
    "uipath._cli.cli_run",
    "uipath._cli.cli_debug",
    "uipath._cli.cli_eval",
)


def test_supervisor_accepts_exactly_the_workers_commands() -> None:
    assert _server_contract.SERVER_COMMANDS == _server_core.COMMANDS.keys()


@pytest.mark.timeout(120)
def test_contract_module_imports_nothing_heavy() -> None:
    code = (
        "import sys, uipath._cli._server_contract;"
        f"print([m for m in {FORBIDDEN!r} if m in sys.modules])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


def test_old_import_paths_give_the_same_objects() -> None:
    assert (
        cli_server_ipc.PythonServerRunRequest is _server_contract.PythonServerRunRequest
    )
    assert (
        cli_server_ipc.PythonServerStopJobRequest
        is _server_contract.PythonServerStopJobRequest
    )
    assert (
        cli_server_ipc.PythonServerRunJobResult
        is _server_contract.PythonServerRunJobResult
    )
    assert cli_server_ipc.IPythonRuntimeServer is _server_contract.IPythonRuntimeServer
    assert _server_core.EXIT_CODE_STOPPED == 143
    assert (
        _server_core.STOP_GRACE_SECONDS,
        _server_core.STOP_ESCALATION_SECONDS,
        _server_core.EARLY_STOP_TTL_SECONDS,
    ) == (30.0, 10.0, 60.0)


def test_exact_contract_values() -> None:
    assert _server_contract.PROTOCOL_VERSION == 2
    assert _server_contract.EXIT_CODE_STOPPED == 143
    assert _server_contract.EXIT_CODE_BUSY == 75
    assert _server_contract.EXIT_CODE_REFUSED == 78
    assert _server_contract.EXIT_CODE_MEMORY_LIMIT == 137
    assert _server_contract.RUNTIME_VERSION_ENV == "UIPATH_SERVER_RUNTIME_VERSION"
    assert JobEndReason.COMPLETED == "completed"
    assert JobEndReason.FAILED == "failed"
    assert JobEndReason.STOPPED == "stopped"
    assert JobEndReason.KILLED == "killed"
    assert JobEndReason.CRASHED == "crashed"
    assert JobEndReason.BUSY == "busy"
    assert JobEndReason.RUNTIME_MISMATCH == "runtime_mismatch"
    assert JobEndReason.TENANT_MISMATCH == "tenant_mismatch"
    assert JobEndReason.MEMORY_LIMIT == "memory_limit"
    assert JobEndReason.CONFINEMENT_UNAVAILABLE == "confinement_unavailable"
    assert Capability.COMPLETION_REASON == "completion-reason"
    assert Capability.CONCURRENT_JOBS == "concurrent-jobs"
    assert Capability.FORCE_STOP == "force-stop"
    assert Capability.TYPED_JOB == "typed-job"
    assert Capability.MEMORY_LIMIT == "memory-limit"
    assert Capability.USAGE == "usage"
    assert Capability.JOB_SCOPE == "job-scope"
    assert Capability.FILE_CONFINEMENT == "file-confinement"


@pytest.mark.parametrize(
    "code,reason",
    [(0, "completed"), (143, "stopped"), (1, "failed"), (2, "failed")],
)
def test_reason_for_exit_code(code: int, reason: str) -> None:
    assert reason_for_exit_code(code, stopped=None) == reason


def test_current_worker_uses_the_stop_outcome_even_for_143() -> None:
    assert reason_for_exit_code(143, stopped=False) == "failed"
    assert reason_for_exit_code(143, stopped=True) == "stopped"


def test_only_supported_guid_spellings_share_a_stop_key() -> None:
    key = "12345678-9abc-4def-8123-456789abcdef"
    for equivalent in (key.upper(), key.replace("-", ""), f"{{{key}}}", f"({key})"):
        assert _server_contract.canonical_job_key(equivalent) == key
    for opaque in (key + "-", "-" + key.replace("-", "", 1), f"({key}}}", "ABC"):
        assert _server_contract.canonical_job_key(opaque) == opaque


@pytest.mark.parametrize(
    "job_key,resume_version,expected",
    [("k", None, "k"), ("k", 0, "k-0"), ("k", 3, "k-3")],
)
def test_run_id(job_key: str, resume_version: int | None, expected: str) -> None:
    assert run_id(job_key, resume_version) == expected
    assert cli_server_ipc._run_id(job_key, resume_version) == expected


def test_a_result_without_a_reason_decodes() -> None:
    assert from_wire(
        {"exitCode": 3, "error": "x"}, PythonServerRunJobResult
    ) == PythonServerRunJobResult(3, "x", None)


def test_a_legacy_client_can_read_a_result_with_a_reason() -> None:
    @dataclass
    class LegacyResult:
        exitCode: int = 0
        error: str | None = None

    result = PythonServerRunJobResult(143, "Stopped on request", JobEndReason.STOPPED)
    wire = to_wire(result)
    assert wire["reason"] == "stopped"
    assert from_wire(wire, LegacyResult) == LegacyResult(143, "Stopped on request")


def test_a_result_with_a_reason_decodes() -> None:
    result = from_wire(
        {"exitCode": 143, "error": None, "reason": "stopped"}, PythonServerRunJobResult
    )
    assert result == PythonServerRunJobResult(143, None, JobEndReason.STOPPED)


def test_server_info_defaults() -> None:
    info = PythonServerInfo()
    assert info.protocolVersion == 2
    assert info.runtimeVersion == ""
    assert info.workerModel == ""
    assert info.maxConcurrentJobs == 1
    assert info.runningJobs == 0
    assert info.readyWorkers == 0
    assert info.capabilities == []
    assert info.healthy is True


def test_server_health_is_additive_on_the_wire() -> None:
    assert from_wire({"workerModel": "spawn"}, PythonServerInfo).healthy is True
    wire = to_wire(PythonServerInfo(healthy=False))
    assert wire["healthy"] is False
    assert from_wire(wire, PythonServerInfo).healthy is False


def test_job_environment_is_sent_on_the_wire_but_omitted_from_repr() -> None:
    environment = {"JOB_SETTING": "value-for-the-worker-only"}
    request = PythonServerRunRequest(environmentVariables=environment)

    assert environment["JOB_SETTING"] not in repr(request)
    assert to_wire(request)["environmentVariables"] == environment


def test_unknown_request_members_are_ignored() -> None:
    request = from_wire(
        {"jobKey": "k", "command": "run", "addedLater": 1}, PythonServerRunRequest
    )
    assert (request.jobKey, request.command) == ("k", "run")


def test_unknown_stop_request_members_are_ignored() -> None:
    request = from_wire(
        {"jobKey": "k", "forceStop": True, "addedLater": 1},
        PythonServerStopJobRequest,
    )
    assert (request.jobKey, request.forceStop) == ("k", True)


async def test_get_server_info_is_not_required_of_subclasses() -> None:
    class Legacy(IPythonRuntimeServer):
        async def Register(self, message: object) -> bool:
            return True

        async def RunJob(
            self, request: PythonServerRunRequest, *, message: object = None
        ) -> PythonServerRunJobResult:
            return PythonServerRunJobResult()

        async def StopJob(self, request: PythonServerStopJobRequest) -> bool:
            return True

    with pytest.raises(NotImplementedError):
        await Legacy().GetServerInfo()


def test_runtime_version_prefers_the_launcher_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "9.9.9")
    assert runtime_version() == "9.9.9"
    monkeypatch.delenv("UIPATH_SERVER_RUNTIME_VERSION")
    assert runtime_version() == importlib.metadata.version("uipath")


def test_runtime_version_ignores_an_empty_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UIPATH_SERVER_RUNTIME_VERSION", "")
    assert runtime_version() == importlib.metadata.version("uipath")


def test_runtime_version_is_unknown_without_the_distribution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.delenv("UIPATH_SERVER_RUNTIME_VERSION", raising=False)
    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert runtime_version() == "unknown"


def test_a_repr_never_shows_a_secret() -> None:
    from uipath._cli._server_contract import PythonJobSettings

    request = PythonServerRunRequest(
        jobKey="k",
        environmentVariables={"E": "env-secret"},
        userVariables={"U": "user-secret"},
        job=PythonJobSettings(tenantId="t1", userAccessToken="token-secret"),
    )

    shown = repr(request)

    assert "t1" in shown
    for secret in ("env-secret", "user-secret", "token-secret"):
        assert secret not in shown
        assert secret not in repr(request.job)
