"""Stopping an execution that ``uipath server`` is running.

The commands below are shaped like run/debug/eval: a click command whose body ends in
``run_execution_loop(...)`` on the worker thread.
"""

import asyncio
import gc
import os
import threading
import time
import weakref
from typing import Any

import click
import pytest
from aiohttp.test_utils import TestClient, TestServer

from uipath._cli import _server_core, cli_server, cli_server_ipc
from uipath._cli._execution_control import CURRENT_EXECUTION_CONTROL, run_execution_loop
from uipath._cli._server_core import (
    EXIT_CODE_STOPPED,
    _run_command_isolated,
    _ServerState,
    stop_execution,
)

JOB_KEY = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
OTHER_JOB_KEY = "5b1f6c9e-2d4a-4e8b-9f3c-7a6d5e4c3b2a"

started = threading.Event()
cleanup_ran = threading.Event()
release = threading.Event()


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch: pytest.MonkeyPatch) -> _ServerState:
    state = _ServerState()
    state.lock = asyncio.Lock()
    state.baseline_env = dict(os.environ)
    monkeypatch.setattr(_server_core, "_state", state)
    monkeypatch.setattr(cli_server_ipc, "_state", state)
    started.clear()
    cleanup_ran.clear()
    release.clear()
    return state


@pytest.fixture
def short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "STOP_GRACE_SECONDS",
        "STOP_ESCALATION_SECONDS",
        "FORCE_STOP_GRACE_SECONDS",
        "FORCE_STOP_ESCALATION_SECONDS",
    ):
        monkeypatch.setattr(_server_core, name, 0.2)


@click.command()
def long_command() -> None:
    async def body() -> None:
        try:
            started.set()
            await asyncio.sleep(30)
        finally:
            cleanup_ran.set()

    run_execution_loop(body())


@click.command()
def slow_cleanup_command() -> None:
    async def body() -> None:
        try:
            started.set()
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(0.3)
            cleanup_ran.set()

    run_execution_loop(body())


@click.command()
def late_loop_command() -> None:
    started.set()
    release.wait(10)

    async def body() -> None:
        try:
            await asyncio.sleep(30)
        finally:
            cleanup_ran.set()

    run_execution_loop(body())


@click.command()
def nested_thread_command() -> None:
    async def body() -> None:
        started.set()
        await asyncio.to_thread(time.sleep, 0.5)

    run_execution_loop(body())


@click.command()
def self_cancelling_command() -> None:
    async def body() -> None:
        started.set()
        raise asyncio.CancelledError()

    run_execution_loop(body())


@click.command()
def self_cancelling_with_a_lingering_thread_command() -> None:
    async def body() -> None:
        asyncio.get_running_loop().run_in_executor(None, release.wait, 10)
        started.set()
        raise asyncio.CancelledError()

    run_execution_loop(body())


@click.command()
def lingering_thread_command() -> None:
    async def body() -> None:
        asyncio.get_running_loop().run_in_executor(None, release.wait, 10)
        started.set()

    run_execution_loop(body())


@click.command()
def blocking_command() -> None:
    started.set()
    release.wait(10)


@click.command()
def quick_command() -> None:
    async def body() -> None:
        await asyncio.sleep(0)

    run_execution_loop(body())


async def wait_until(event: threading.Event, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not event.is_set():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


def start(cmd: Any, job_key: str = JOB_KEY, **kwargs: Any) -> "asyncio.Task[Any]":
    return asyncio.create_task(
        _run_command_isolated(cmd, [], {}, None, job_key=job_key, **kwargs)
    )


def test_run_execution_loop_is_asyncio_run_outside_the_server() -> None:
    assert CURRENT_EXECUTION_CONTROL.get() is None

    async def body() -> int:
        return 42

    assert run_execution_loop(body()) == 42


async def test_stop_unwinds_a_running_execution_and_frees_the_lock(
    fresh_state: _ServerState,
) -> None:
    execution = start(long_command)
    await wait_until(started)

    assert await stop_execution(JOB_KEY) is True
    outcome = await execution

    assert outcome["ExitCode"] == EXIT_CODE_STOPPED
    assert outcome["Stopped"] is True
    assert cleanup_ran.is_set()
    assert fresh_state.lock is not None
    assert not fresh_state.lock.locked()
    assert fresh_state.executions == []


class _Cycle:
    def __init__(self) -> None:
        self.itself = self


def _leave_cycle(left: "list[weakref.ref[_Cycle]]") -> None:
    left.append(weakref.ref(_Cycle()))


@pytest.mark.parametrize("cancel_the_task", [False, True])
async def test_the_reference_cycles_of_an_interrupted_execution_are_freed(
    cancel_the_task: bool,
) -> None:
    left: list[weakref.ref[_Cycle]] = []

    @click.command()
    def leaking_command() -> None:
        _leave_cycle(left)
        long_command.main([], standalone_mode=False)

    was_enabled = gc.isenabled()
    gc.disable()
    try:
        execution = start(leaking_command)
        await wait_until(started)

        if cancel_the_task:
            execution.cancel()
        else:
            await stop_execution(JOB_KEY)
        await asyncio.wait([execution])

        assert [ref() for ref in left] == [None]
    finally:
        if was_enabled:
            gc.enable()


async def test_a_stop_before_the_execution_has_a_loop_is_applied_when_it_gets_one() -> (
    None
):
    execution = start(late_loop_command)
    await wait_until(started)

    stopping = asyncio.create_task(stop_execution(JOB_KEY))
    await asyncio.sleep(0.05)
    release.set()

    assert await stopping is True
    assert (await execution)["ExitCode"] == EXIT_CODE_STOPPED
    assert cleanup_ran.is_set()


async def test_a_repeated_stop_does_not_abort_the_cleanup() -> None:
    execution = start(slow_cleanup_command)
    await wait_until(started)

    first = asyncio.create_task(stop_execution(JOB_KEY))
    await asyncio.sleep(0.05)
    second = asyncio.create_task(stop_execution(JOB_KEY, force=True))

    assert await first is True
    assert await second is True
    assert (await execution)["ExitCode"] == EXIT_CODE_STOPPED
    assert cleanup_ran.is_set()


async def test_an_execution_waiting_on_its_own_thread_stops_once_that_call_returns() -> (
    None
):
    execution = start(nested_thread_command)
    await wait_until(started)

    assert await stop_execution(JOB_KEY) is True
    assert (await execution)["ExitCode"] == EXIT_CODE_STOPPED


async def test_an_uninterruptible_execution_reports_false_and_keeps_the_lock(
    fresh_state: _ServerState, short_waits: None
) -> None:
    execution = start(blocking_command)
    await wait_until(started)

    assert await stop_execution(JOB_KEY) is False
    assert fresh_state.lock is not None
    assert fresh_state.lock.locked()
    assert not execution.done()

    release.set()
    outcome = await execution
    assert outcome["ExitCode"] == 0
    assert not fresh_state.lock.locked()


async def test_a_force_stop_gives_up_within_its_own_window(
    fresh_state: _ServerState, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_server_core, "FORCE_STOP_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(_server_core, "FORCE_STOP_ESCALATION_SECONDS", 0.2)
    execution = start(blocking_command)
    await wait_until(started)

    began = time.monotonic()
    assert await stop_execution(JOB_KEY, force=True) is False
    assert time.monotonic() - began < _server_core.STOP_GRACE_SECONDS

    release.set()
    await execution
    assert fresh_state.lock is not None
    assert not fresh_state.lock.locked()


async def test_a_self_inflicted_cancellation_is_a_fault_not_a_stop() -> None:
    outcome = await start(self_cancelling_command)

    assert outcome["ExitCode"] == 1
    assert outcome["Unexpected"] is True
    assert "Stopped" not in outcome


async def test_a_stop_after_a_self_inflicted_cancellation_does_not_make_it_a_stop(
    fresh_state: _ServerState, short_waits: None
) -> None:
    execution = start(self_cancelling_with_a_lingering_thread_command)
    await wait_until(started)
    control = fresh_state.executions[0].control
    deadline = time.monotonic() + 10
    while control._task is not None:
        assert time.monotonic() < deadline, "the execution never withdrew its loop"
        await asyncio.sleep(0.01)

    stop = asyncio.create_task(stop_execution(JOB_KEY))
    await asyncio.sleep(0.05)
    release.set()
    outcome = await execution
    await stop

    assert outcome["ExitCode"] == 1
    assert "Stopped" not in outcome


async def test_a_queued_execution_is_stopped_without_running(
    fresh_state: _ServerState,
) -> None:
    running = start(long_command)
    await wait_until(started)
    queued = start(quick_command, job_key=OTHER_JOB_KEY)
    await asyncio.sleep(0.05)

    assert await stop_execution(OTHER_JOB_KEY) is True
    assert (await queued)["ExitCode"] == EXIT_CODE_STOPPED
    assert not running.done()

    assert await stop_execution(JOB_KEY) is True
    await running
    assert fresh_state.executions == []


async def test_cancelling_a_queued_execution_does_not_leak_the_lock(
    fresh_state: _ServerState,
) -> None:
    running = start(long_command)
    await wait_until(started)
    queued = start(quick_command, job_key=OTHER_JOB_KEY)
    await asyncio.sleep(0.05)

    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued

    assert await stop_execution(JOB_KEY) is True
    await running
    assert fresh_state.lock is not None
    assert not fresh_state.lock.locked()
    assert (await start(quick_command))["ExitCode"] == 0


@pytest.mark.parametrize(("running", "stopped"), [(2, 1), (1, None), (None, 1)])
async def test_a_stop_for_another_attempt_leaves_the_live_run_alone(
    running: int | None, stopped: int | None
) -> None:
    execution = start(long_command, resume_version=running)
    await wait_until(started)

    assert await stop_execution(JOB_KEY, resume_version=stopped) is True
    await asyncio.sleep(0.05)
    assert not execution.done()
    assert not cleanup_ran.is_set()

    assert await stop_execution(JOB_KEY, resume_version=running) is True
    assert (await execution)["ExitCode"] == EXIT_CODE_STOPPED


async def test_a_stop_that_arrives_before_its_start_stops_that_attempt() -> None:
    assert await stop_execution(JOB_KEY, resume_version=1) is True

    outcome = await start(long_command, resume_version=1)

    assert outcome["ExitCode"] == EXIT_CODE_STOPPED
    assert not started.is_set()


async def test_an_early_stop_is_only_for_its_own_attempt() -> None:
    assert await stop_execution(JOB_KEY) is True

    assert (await start(quick_command, resume_version=1))["ExitCode"] == 0
    assert (await start(quick_command, job_key=OTHER_JOB_KEY))["ExitCode"] == 0


async def test_an_early_stop_is_used_once() -> None:
    assert await stop_execution(JOB_KEY) is True

    assert (await start(quick_command))["ExitCode"] == EXIT_CODE_STOPPED
    assert (await start(quick_command))["ExitCode"] == 0


async def test_an_early_stop_preserves_opaque_key_case() -> None:
    assert await stop_execution("Job-A")
    assert (await start(quick_command, job_key="job-a"))["ExitCode"] == 0
    result = await start(quick_command, job_key="Job-A")
    assert result["ExitCode"] == EXIT_CODE_STOPPED


async def test_http_stop_matches_an_ipc_start_by_guid_and_resume_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(_server_core.COMMANDS, "quick", quick_command)
    service = cli_server_ipc.PythonRuntimeService()
    async with TestClient(TestServer(cli_server.create_app())) as client:
        key = JOB_KEY.upper()
        response = await client.post(f"/jobs/{key}/stop", json={"resumeVersion": 0})
        assert (await response.json())["job_key"] == key

    request = cli_server_ipc.PythonServerRunRequest(
        jobKey=JOB_KEY.replace("-", ""), command="quick"
    )
    assert (await service.RunJob(request)).reason == "completed"
    request.resumeVersion = 0
    assert (await service.RunJob(request)).reason == "stopped"
    assert request.jobKey == JOB_KEY.replace("-", "")


async def test_an_early_stop_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_server_core, "EARLY_STOP_TTL_SECONDS", 0.0)
    assert await stop_execution(JOB_KEY) is True

    assert (await start(quick_command))["ExitCode"] == 0


@pytest.mark.filterwarnings("ignore:The executor did not finish")
async def test_an_execution_holds_the_lock_until_the_threads_it_started_exit(
    fresh_state: _ServerState, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Python 3.12+ runners stop waiting for the default executor after this long.
    monkeypatch.setattr("asyncio.constants.THREAD_JOIN_TIMEOUT", 0.1, raising=False)
    execution = start(lingering_thread_command)
    await wait_until(started)

    await asyncio.sleep(0.5)
    assert not execution.done()
    assert fresh_state.lock is not None and fresh_state.lock.locked()

    release.set()
    assert (await execution)["ExitCode"] == 0


async def test_stopping_an_unknown_key_reports_it_is_not_running() -> None:
    assert await stop_execution("no-such-job") is True


async def test_a_cancelled_caller_stops_the_execution_and_waits_for_its_thread(
    fresh_state: _ServerState,
) -> None:
    execution = asyncio.create_task(
        _run_command_isolated(
            slow_cleanup_command, [], {"JOB_MARKER": "job-1"}, None, job_key=JOB_KEY
        )
    )
    await wait_until(started)

    execution.cancel()
    with pytest.raises(asyncio.CancelledError):
        await execution

    assert cleanup_ran.is_set()
    assert fresh_state.lock is not None
    assert not fresh_state.lock.locked()
    assert os.environ.get("JOB_MARKER") is None


async def test_a_cancelled_caller_keeps_the_lock_while_the_thread_runs(
    fresh_state: _ServerState,
) -> None:
    execution = asyncio.create_task(
        _run_command_isolated(
            blocking_command, [], {"JOB_MARKER": "job-1"}, None, job_key=JOB_KEY
        )
    )
    await wait_until(started)

    execution.cancel()
    await asyncio.sleep(0.1)
    assert not execution.done()
    assert fresh_state.lock is not None
    assert fresh_state.lock.locked()
    assert os.environ.get("JOB_MARKER") == "job-1"

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await execution
    assert not fresh_state.lock.locked()
    assert os.environ.get("JOB_MARKER") is None


async def test_ipc_stop_job_stops_a_running_run_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(_server_core.COMMANDS, "long", long_command)
    service = cli_server_ipc.PythonRuntimeService()
    run = asyncio.create_task(
        service.RunJob(
            cli_server_ipc.PythonServerRunRequest(
                jobKey=JOB_KEY, resumeVersion=3, command="long"
            )
        )
    )
    await wait_until(started)

    stopped = await service.StopJob(
        cli_server_ipc.PythonServerStopJobRequest(jobKey=JOB_KEY, resumeVersion=3)
    )

    assert stopped is True
    result = await run
    assert result.exitCode == EXIT_CODE_STOPPED
    assert result.error == "Stopped on request"


@pytest.mark.parametrize("stop_key", [JOB_KEY, "{" + JOB_KEY.upper() + "}"])
async def test_http_stop_route_stops_a_running_execution(
    monkeypatch: pytest.MonkeyPatch,
    stop_key: str,
) -> None:
    monkeypatch.setitem(_server_core.COMMANDS, "long", long_command)
    async with TestClient(TestServer(cli_server.create_app())) as client:
        start_request = asyncio.create_task(
            client.post(f"/jobs/{JOB_KEY}/start", json={"command": "long"})
        )
        await wait_until(started)

        stop = await client.post(f"/jobs/{stop_key}/stop", json={"forceStop": True})
        assert stop.status == 200
        assert (await stop.json())["stopped"] is True

        response = await asyncio.wait_for(start_request, timeout=5)
        body = await response.json()
        assert body["success"] is False
        assert body["exitCode"] == EXIT_CODE_STOPPED


async def test_http_stop_route_accepts_an_empty_body() -> None:
    async with TestClient(TestServer(cli_server.create_app())) as client:
        response = await client.post(f"/jobs/{JOB_KEY}/stop")
        assert response.status == 200
        assert (await response.json())["stopped"] is True


@pytest.mark.parametrize("resume_version", ["two", True, False])
async def test_http_stop_route_rejects_a_bad_resume_version(
    resume_version: Any,
) -> None:
    async with TestClient(TestServer(cli_server.create_app())) as client:
        response = await client.post(
            f"/jobs/{JOB_KEY}/stop", json={"resumeVersion": resume_version}
        )
        assert response.status == 400


@pytest.mark.parametrize("force_stop", ["true", 1])
async def test_http_stop_route_rejects_a_force_stop_that_is_not_a_bool(
    force_stop: Any,
) -> None:
    async with TestClient(TestServer(cli_server.create_app())) as client:
        response = await client.post(
            f"/jobs/{JOB_KEY}/stop", json={"forceStop": force_stop}
        )
        assert response.status == 400


async def test_http_start_route_rejects_a_bool_resume_version() -> None:
    async with TestClient(TestServer(cli_server.create_app())) as client:
        response = await client.post(
            f"/jobs/{JOB_KEY}/start", json={"command": "run", "resumeVersion": True}
        )
        assert response.status == 400
