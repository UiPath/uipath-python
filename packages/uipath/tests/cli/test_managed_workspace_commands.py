from __future__ import annotations

import asyncio
import contextvars
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from tests.cli.utils.workspace_fakes import (
    REGISTRY,
    FakeSdk,
    FileRuntime,
    MemoryStorage,
    StoppedRuntime,
    WorkspaceFactory,
)
from uipath._cli import cli
from uipath._cli._governance_bootstrap import GovernanceBootstrap
from uipath._cli.middlewares import MiddlewareResult
from uipath.core.governance import EnforcementMode
from uipath.runtime import UiPathRuntimeStatus
from uipath.runtime.debug.detached import DetachedDebugBridge
from uipath.runtime.governance.native import GovernanceEvaluator
from uipath.runtime.governance.native.models import PolicyIndex

JOB_ID = str(uuid.uuid4())


@pytest.fixture
def job_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_ID)
    monkeypatch.setenv("UIPATH_TRACING_ENABLED", "false")
    monkeypatch.setenv("UIPATH_TELEMETRY_DISABLED", "true")
    monkeypatch.setenv("UIPATH_FEATURE_EnablePythonGovernanceChecker", "false")
    monkeypatch.delenv("UIPATH_PROJECT_ID", raising=False)


@asynccontextmanager
async def _no_resource_overwrites(*args: Any, **kwargs: Any) -> AsyncIterator[None]:
    yield


def _continue() -> MiddlewareResult:
    return MiddlewareResult(should_continue=True)


def _suspending_factory(storage: MemoryStorage) -> WorkspaceFactory:
    return WorkspaceFactory(
        FileRuntime(write="draft", status=UiPathRuntimeStatus.SUSPENDED),
        storage=storage,
    )


class SchemaFailingRuntime(FileRuntime):
    async def get_schema(self) -> Any:
        raise RuntimeError("schema unavailable")


class StorageFailingFactory(WorkspaceFactory):
    async def get_storage(self) -> MemoryStorage | None:
        raise RuntimeError("storage unavailable")


class FactoryFailingToClose(WorkspaceFactory):
    async def dispose(self) -> None:
        raise RuntimeError("factory close failed")


class FactoryStoppedWhileClosing(WorkspaceFactory):
    async def dispose(self) -> None:
        await super().dispose()
        raise asyncio.CancelledError()


_GRAPH_CONTEXT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "graph_context", default=None
)


class FactoryResettingContextOnClose(WorkspaceFactory):
    async def new_runtime(
        self, entrypoint: str, runtime_id: str, **kwargs: Any
    ) -> FileRuntime:
        self.token = _GRAPH_CONTEXT.set("graph")
        return await super().new_runtime(entrypoint, runtime_id, **kwargs)

    async def dispose(self) -> None:
        _GRAPH_CONTEXT.reset(self.token)
        await super().dispose()


class RuntimeStoppedWhileClosing(FileRuntime):
    async def dispose(self) -> None:
        await super().dispose()
        raise asyncio.CancelledError("stopped while closing")


class StoppedAgainWhileClosingRuntime(StoppedRuntime, RuntimeStoppedWhileClosing):
    pass


class CancelledDisconnectBridge(DetachedDebugBridge):
    async def disconnect(self) -> None:
        raise asyncio.CancelledError()


async def _governance_without_policies(**kwargs: Any) -> GovernanceBootstrap:
    policy_index = PolicyIndex()
    return GovernanceBootstrap(
        evaluator=GovernanceEvaluator(policy_index),
        policy_index=policy_index,
        enforcement_mode=EnforcementMode.AUDIT,
        dispose=lambda: None,
    )


def _uploaded(sdk: FakeSdk) -> list[bytes]:
    return list(sdk.attachments.blobs.values())


def test_run_uploads_the_workspace_when_a_job_suspends(
    runner: CliRunner, temp_dir: str, sdk: FakeSdk, job_env: None
) -> None:
    storage = MemoryStorage()
    factory = _suspending_factory(storage)

    with runner.isolated_filesystem(temp_dir=temp_dir):
        with (
            patch("uipath._cli.cli_run.Middlewares.next", return_value=_continue()),
            patch(
                "uipath._cli.cli_run.UiPathRuntimeFactoryRegistry.get",
                return_value=factory,
            ),
            patch(
                "uipath._cli.cli_run.ResourceOverwritesContext",
                side_effect=_no_resource_overwrites,
            ),
        ):
            result = runner.invoke(cli, ["run", "main", "{}"])

    assert result.exit_code == 0, result.output
    assert _uploaded(sdk) == [b"draft"]
    assert (JOB_ID, *REGISTRY) in storage.values


def _invoke_run(
    runner: CliRunner, factory: WorkspaceFactory, *args: str, governed: bool = False
) -> Any:
    with (
        patch("uipath._cli.cli_run.Middlewares.next", return_value=_continue()),
        patch(
            "uipath._cli.cli_run.UiPathRuntimeFactoryRegistry.get",
            return_value=factory,
        ),
        patch(
            "uipath._cli.cli_run.ResourceOverwritesContext",
            side_effect=_no_resource_overwrites,
        ),
    ):
        if governed:
            with patch(
                "uipath._cli.cli_run.resolve_governance",
                side_effect=_governance_without_policies,
            ):
                return runner.invoke(cli, ["run", "main", *args])
        return runner.invoke(cli, ["run", "main", *args])


def test_run_resume_gets_the_suspended_jobs_files_back(
    runner: CliRunner, temp_dir: str, sdk: FakeSdk, job_env: None
) -> None:
    storage = MemoryStorage()
    resumed = FileRuntime()

    with runner.isolated_filesystem(temp_dir=temp_dir):
        suspended = _invoke_run(runner, _suspending_factory(storage), "{}")
        result = _invoke_run(
            runner,
            WorkspaceFactory(resumed, storage=storage),
            "--resume",
            "--output-file",
            "output.json",
        )
        output = json.loads(Path("output.json").read_text())

    assert suspended.exit_code == 0, suspended.output
    assert result.exit_code == 0, result.output
    assert resumed.resumed is True
    assert output == {"report": "draft"}


@pytest.mark.parametrize("command", ["run", "debug"])
def test_successful_conversation_exchange_uploads_the_workspace(
    command: str,
    runner: CliRunner,
    temp_dir: str,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    factory = WorkspaceFactory(FileRuntime(write="notes"), storage=MemoryStorage())
    module = f"uipath._cli.cli_{command}"

    with runner.isolated_filesystem(temp_dir=temp_dir):
        Path("uipath.json").write_text(
            json.dumps(
                {"fpsProperties": {"conversationalService.conversationId": "conv-1"}}
            )
        )
        with (
            patch(f"{module}.Middlewares.next", return_value=_continue()),
            patch(f"{module}.UiPathRuntimeFactoryRegistry.get", return_value=factory),
            patch(
                "uipath._cli.cli_run.ResourceOverwritesContext",
                side_effect=_no_resource_overwrites,
            ),
            patch(
                "uipath._cli.cli_debug.get_debug_bridge",
                return_value=DetachedDebugBridge(),
            ),
        ):
            result = runner.invoke(cli, [command, "main", "{}"])

    assert result.exit_code == 0, result.output
    assert _uploaded(sdk) == [b"notes"]


def test_run_without_a_job_leaves_the_runtime_unwrapped(
    runner: CliRunner,
    temp_dir: str,
    sdk: FakeSdk,
    job_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)
    factory = _suspending_factory(MemoryStorage())

    with runner.isolated_filesystem(temp_dir=temp_dir):
        with (
            patch("uipath._cli.cli_run.Middlewares.next", return_value=_continue()),
            patch(
                "uipath._cli.cli_run.UiPathRuntimeFactoryRegistry.get",
                return_value=factory,
            ),
            patch(
                "uipath._cli.cli_run.ResourceOverwritesContext",
                side_effect=_no_resource_overwrites,
            ),
        ):
            result = runner.invoke(cli, ["run", "main", "{}"])

    assert "Managed Workspace Unavailable" in result.output
    assert _uploaded(sdk) == []


def test_debug_uploads_the_workspace_when_a_job_suspends(
    runner: CliRunner, temp_dir: str, sdk: FakeSdk, job_env: None
) -> None:
    storage = MemoryStorage()
    factory = _suspending_factory(storage)

    with runner.isolated_filesystem(temp_dir=temp_dir):
        with (
            patch("uipath._cli.cli_debug.Middlewares.next", return_value=_continue()),
            patch(
                "uipath._cli.cli_debug.UiPathRuntimeFactoryRegistry.get",
                return_value=factory,
            ),
            patch(
                "uipath._cli.cli_debug.get_debug_bridge",
                return_value=DetachedDebugBridge(),
            ),
        ):
            result = runner.invoke(cli, ["debug", "main", "{}"])

    assert result.exit_code == 0, result.output
    assert _uploaded(sdk) == [b"draft"]
    assert (JOB_ID, *REGISTRY) in storage.values


def _invoke_debug(
    runner: CliRunner,
    temp_dir: str,
    factory: WorkspaceFactory,
    *,
    bridge: DetachedDebugBridge | None = None,
    governed: bool = False,
) -> Any:
    with runner.isolated_filesystem(temp_dir=temp_dir):
        with (
            patch("uipath._cli.cli_debug.Middlewares.next", return_value=_continue()),
            patch(
                "uipath._cli.cli_debug.UiPathRuntimeFactoryRegistry.get",
                return_value=factory,
            ),
            patch(
                "uipath._cli.cli_debug.get_debug_bridge",
                return_value=bridge or DetachedDebugBridge(),
            ),
        ):
            if governed:
                with patch(
                    "uipath._cli.cli_debug.resolve_governance",
                    side_effect=_governance_without_policies,
                ):
                    return runner.invoke(cli, ["debug", "main", "{}"])
            return runner.invoke(cli, ["debug", "main", "{}"])


def test_debug_cleans_up_the_workspace_when_the_schema_fails(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    runtime = SchemaFailingRuntime()

    result = _invoke_debug(
        runner, temp_dir, WorkspaceFactory(runtime, storage=MemoryStorage())
    )

    assert "schema unavailable" in result.output
    assert runtime.disposed
    assert list(workspaces.glob("uipath-workspace-*")) == []


def test_debug_disposes_the_runtime_when_storage_setup_fails(
    runner: CliRunner, temp_dir: str, sdk: FakeSdk, job_env: None
) -> None:
    runtime = SchemaFailingRuntime()

    result = _invoke_debug(
        runner, temp_dir, StorageFailingFactory(runtime, storage=MemoryStorage())
    )

    assert "storage unavailable" in result.output
    assert runtime.disposed


def test_debug_disposes_the_governed_runtime_when_storage_setup_fails(
    runner: CliRunner, temp_dir: str, sdk: FakeSdk, job_env: None
) -> None:
    runtime = SchemaFailingRuntime()

    result = _invoke_debug(
        runner,
        temp_dir,
        StorageFailingFactory(runtime, storage=MemoryStorage()),
        governed=True,
    )

    assert "storage unavailable" in result.output
    assert runtime.disposed


def test_debug_finishes_cleanup_when_the_debugger_disconnect_is_cancelled(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    runtime = FileRuntime(write="draft", status=UiPathRuntimeStatus.SUSPENDED)
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())
    bridge = CancelledDisconnectBridge()

    with pytest.raises(asyncio.CancelledError):
        _invoke_debug(runner, temp_dir, factory, bridge=bridge)

    assert runtime.disposed
    assert list(workspaces.glob("uipath-workspace-*")) == []


def test_run_disposes_the_governed_runtime_when_storage_setup_fails(
    runner: CliRunner, temp_dir: str, sdk: FakeSdk, job_env: None
) -> None:
    runtime = FileRuntime()

    with runner.isolated_filesystem(temp_dir=temp_dir):
        result = _invoke_run(
            runner,
            StorageFailingFactory(runtime, storage=MemoryStorage()),
            "{}",
            governed=True,
        )

    assert result.exit_code != 0
    assert runtime.disposed


def test_debug_keeps_the_cancellation_when_a_later_cleanup_step_fails(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = FileRuntime(
        write="draft",
        status=UiPathRuntimeStatus.SUSPENDED,
        close_error="runtime close failed",
    )
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())
    bridge = CancelledDisconnectBridge()

    with pytest.raises(asyncio.CancelledError):
        _invoke_debug(runner, temp_dir, factory, bridge=bridge)

    assert runtime.disposed
    assert "runtime close failed" in cleanup_log.text


def test_run_reports_the_agent_error_when_cleanup_also_fails(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = FileRuntime(
        write="draft", fail="agent failed", close_error="runtime close failed"
    )
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())

    with runner.isolated_filesystem(temp_dir=temp_dir):
        result = _invoke_run(runner, factory, "{}")

    assert "agent failed" in result.output
    assert "runtime close failed" not in result.output
    assert "runtime close failed" in cleanup_log.text
    assert runtime.disposed
    assert factory.disposed


def test_run_disposes_the_factory_when_the_runtime_fails_to_close(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    factory = WorkspaceFactory(
        FileRuntime(write="draft", close_error="runtime close failed"),
        storage=MemoryStorage(),
    )

    with runner.isolated_filesystem(temp_dir=temp_dir):
        result = _invoke_run(runner, factory, "{}")

    assert "runtime close failed" in result.output
    assert factory.disposed


def test_debug_reports_the_agent_error_when_cleanup_also_fails(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = FileRuntime(
        write="draft", fail="agent failed", close_error="runtime close failed"
    )
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())

    result = _invoke_debug(runner, temp_dir, factory)

    assert "agent failed" in result.output
    assert "runtime close failed" not in result.output
    assert "runtime close failed" in cleanup_log.text
    assert runtime.disposed
    assert factory.disposed


def _invoke(
    command: str,
    runner: CliRunner,
    temp_dir: str,
    factory: WorkspaceFactory,
    *,
    governed: bool = False,
) -> Any:
    if command == "debug":
        return _invoke_debug(runner, temp_dir, factory, governed=governed)
    with runner.isolated_filesystem(temp_dir=temp_dir):
        return _invoke_run(runner, factory, "{}", governed=governed)


@pytest.mark.parametrize("governed", [True, False], ids=["governed", "ungoverned"])
@pytest.mark.parametrize("command", ["run", "debug"])
def test_job_uploads_and_cleans_up_the_workspace_once(
    command: str,
    governed: bool,
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    runtime = FileRuntime(write="draft", status=UiPathRuntimeStatus.SUSPENDED)
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())

    result = _invoke(command, runner, temp_dir, factory, governed=governed)

    assert result.exit_code == 0, result.output
    assert _uploaded(sdk) == [b"draft"]
    assert list(workspaces.glob("uipath-workspace-*")) == []
    assert runtime.disposals == 1
    assert factory.disposed


@pytest.mark.parametrize("command", ["run", "debug"])
def test_stopped_job_stays_stopped_when_cleanup_fails(
    command: str,
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = StoppedRuntime(write="draft", close_error="runtime close failed")
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())

    with pytest.raises(asyncio.CancelledError):
        _invoke(command, runner, temp_dir, factory)

    assert runtime.disposed
    assert "runtime close failed" in cleanup_log.text


def test_debug_reports_the_agent_error_when_the_factory_fails_to_close(
    runner: CliRunner,
    temp_dir: str,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = FileRuntime(write="draft", fail="agent failed")

    result = _invoke_debug(
        runner, temp_dir, FactoryFailingToClose(runtime, storage=MemoryStorage())
    )

    assert "agent failed" in result.output
    assert "factory close failed" not in result.output
    assert "factory close failed" in cleanup_log.text
    assert runtime.disposed


def test_run_stopped_while_closing_the_factory_keeps_an_earlier_cleanup_failure(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = FileRuntime(write="draft", close_error="runtime close failed")
    factory = FactoryStoppedWhileClosing(runtime, storage=MemoryStorage())

    with pytest.raises(asyncio.CancelledError):
        _invoke("run", runner, temp_dir, factory)

    assert runtime.disposed
    assert factory.disposed
    assert "runtime close failed" in cleanup_log.text


@pytest.mark.parametrize("command", ["run", "debug"])
def test_factory_closes_in_the_context_it_opened_in(
    command: str,
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    factory = FactoryResettingContextOnClose(
        FileRuntime(write="draft"), storage=MemoryStorage()
    )

    result = _invoke(command, runner, temp_dir, factory)

    assert result.exit_code == 0, result.output
    assert factory.disposed


def test_run_stopped_while_closing_the_runtime_still_closes_the_factory(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    factory = WorkspaceFactory(
        RuntimeStoppedWhileClosing(write="draft"), storage=MemoryStorage()
    )

    with pytest.raises(asyncio.CancelledError, match="stopped while closing"):
        _invoke("run", runner, temp_dir, factory)

    assert factory.disposed


@pytest.mark.parametrize("command", ["run", "debug"])
def test_faulted_job_keeps_its_result_when_cleanup_fails(
    command: str,
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = FileRuntime(
        write="draft",
        status=UiPathRuntimeStatus.FAULTED,
        close_error="runtime close failed",
    )
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())

    result = _invoke(command, runner, temp_dir, factory)

    assert "runtime close failed" not in result.output
    assert "runtime close failed" in cleanup_log.text
    assert factory.disposed


def test_run_stopped_again_while_closing_ends_cleanup(
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
) -> None:
    factory = WorkspaceFactory(
        StoppedAgainWhileClosingRuntime(write="draft"), storage=MemoryStorage()
    )

    with pytest.raises(asyncio.CancelledError):
        _invoke("run", runner, temp_dir, factory)

    assert not factory.disposed


@pytest.mark.parametrize("command", ["run", "debug"])
def test_suspended_job_stays_suspended_when_cleanup_fails(
    command: str,
    runner: CliRunner,
    temp_dir: str,
    workspaces: Path,
    sdk: FakeSdk,
    job_env: None,
    cleanup_log: pytest.LogCaptureFixture,
) -> None:
    runtime = FileRuntime(
        write="draft",
        status=UiPathRuntimeStatus.SUSPENDED,
        close_error="runtime close failed",
    )
    factory = WorkspaceFactory(runtime, storage=MemoryStorage())

    result = _invoke(command, runner, temp_dir, factory)

    assert result.exit_code == 0, result.output
    assert _uploaded(sdk) == [b"draft"]
    assert "runtime close failed" in cleanup_log.text
    assert factory.disposed
