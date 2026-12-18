import asyncio
import contextlib
import json
import os
import re
import signal
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.cli.utils.supervisor import (  # noqa: F401
    THREAD_MODULE,
    TOKEN_ENV,
    RecordingClient,
    SupervisorProcess,
    confined_job,
    descendants_of,
    end_process,
    fake_distribution,
    fake_token,
    gone,
    job_key,
    kill_process,
    make_project,
    names_returning,
    no_default_event_loop,
    no_workers_of,
    output_path,
    pid_alive,
    python_path_with,
    read_pids,
    release_job,
    run_request,
    running_supervisor,
    template_pids,
    until,
    worker_pids_of,
    write_module,
    zombie_children_of,
)
from uipath._cli._server_confinement import MIN_LANDLOCK_ABI, landlock_abi
from uipath._cli._server_contract import (
    PythonJobSettings,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
)
from uipath._cli._supervisor._peers import _LOG_INTERVAL_SECONDS
from uipath._cli._supervisor._resources import memory_supported

on_linux = sys.platform == "linux"

DEFAULT_MODEL = "fork" if on_linux else "spawn"
default_model = pytest.mark.parametrize("worker_model", [DEFAULT_MODEL], indirect=True)
SHARED_TENANT = "t"

EVAL_SCRIPT = """
import asyncio
import logging
import os
import time
from dataclasses import dataclass

logger = logging.getLogger("e2e-eval")


@dataclass
class Input:
    name: str
    barrier: str
    count: int
    seconds: float = 1.0
    cpu: float = 0.2


async def main(input: Input) -> dict:
    logger.info("%s start pid=%s", input.name, os.getpid())
    with open("pid-" + input.name + ".txt", "w") as f:
        f.write(str(os.getpid()))
    with open(os.path.join(input.barrier, input.name), "w"):
        pass
    deadline = time.monotonic() + 60
    while len(os.listdir(input.barrier)) < input.count:
        if time.monotonic() > deadline:
            raise RuntimeError("The evaluation jobs did not overlap")
        await asyncio.sleep(0.05)
    busy_until = time.thread_time() + input.cpu
    while time.thread_time() < busy_until:
        pass
    await asyncio.sleep(input.seconds)
    return {"result": input.name}
"""

EXACT_MATCH_EVALUATOR = {
    "version": "1.0",
    "id": "ExactMatchEvaluator",
    "description": "Checks that the output matches the expected value.",
    "evaluatorTypeId": "uipath-exact-match",
    "evaluatorConfig": {
        "name": "ExactMatchEvaluator",
        "targetOutputKey": "result",
        "negated": False,
        "ignoreCase": False,
        "defaultEvaluationCriteria": {"expectedOutput": {"result": "none"}},
    },
}


@pytest.fixture(
    scope="module",
    params=[
        "spawn",
        pytest.param(
            "fork",
            marks=pytest.mark.skipif(
                sys.platform != "linux", reason="forked workers need Linux"
            ),
        ),
    ],
)
def worker_model(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def supervisor(worker_model: str) -> Iterator[SupervisorProcess]:
    with running_supervisor(
        max_jobs=4, spares=4, env={"UIPATH_SERVER_WORKER_MODEL": worker_model}
    ) as running:
        yield running


@pytest.fixture
async def client(supervisor: SupervisorProcess) -> AsyncIterator[RecordingClient]:
    async with RecordingClient(supervisor.pipe_name) as connected:
        yield connected


@pytest.fixture(autouse=True)
async def idle_server(request: pytest.FixtureRequest) -> None:
    if "supervisor" not in request.fixturenames:
        return
    supervisor = request.getfixturevalue("supervisor")
    async with RecordingClient(supervisor.pipe_name) as probe:

        async def idle() -> bool:
            return (await probe.proxy.GetServerInfo()).runningJobs == 0

        await until(idle, 60, "the server still ran jobs of an earlier test")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return make_project(tmp_path / "project")


@pytest.fixture
def barrier(tmp_path: Path) -> Path:
    directory = tmp_path / "barrier"
    directory.mkdir()
    return directory


class Folders:
    """One project folder per job key: jobs that run at once need separate working folders."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._made: dict[str, Path] = {}

    def __call__(self, key: str) -> Path:
        if key not in self._made:
            self._made[key] = make_project(self._root / key)
        return self._made[key]


@pytest.fixture
def folder(tmp_path: Path) -> Folders:
    return Folders(tmp_path)


def start_gated(
    client: RecordingClient, folder: "Folders", key: str
) -> "asyncio.Future[Any]":
    return asyncio.ensure_future(
        client.proxy.RunJob(run_request(folder(key), key, "gate"))
    )


def started(client: RecordingClient, *keys: str) -> Callable[[], bool]:
    return lambda: all(key in client.logs for key in keys)


@pytest.mark.timeout(120)
async def test_jobs_run_side_by_side(
    supervisor: SupervisorProcess,
    client: RecordingClient,
    folder: Folders,
    barrier: Path,
) -> None:
    keys = [job_key(n) for n in range(1, 5)]
    results = await asyncio.gather(
        *(
            client.proxy.RunJob(
                run_request(
                    folder(key), key, "barrier", directory=str(barrier), count=4
                )
            )
            for key in keys
        )
    )
    assert [r.reason for r in results] == ["completed"] * 4


@default_model
@pytest.mark.timeout(120)
async def test_two_clients_receive_only_their_own_jobs_callbacks(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    first, second = job_key(15), job_key(16)
    async with RecordingClient(supervisor.pipe_name) as other:
        running = [
            start_gated(client, folder, first),
            start_gated(other, folder, second),
        ]
        try:
            await until(lambda: first in client.logs and second in other.logs, 30)
        finally:
            for key in (first, second):
                release_job(folder(key), key)
            results = await asyncio.gather(*running)
        assert [r.reason for r in results] == ["completed", "completed"]
        for owner, key in ((client, first), (other, second)):
            assert set(owner.logs) == {key}
            assert set(owner.results) == {key}


@default_model
@pytest.mark.timeout(120)
async def test_each_jobs_logs_and_result_arrive_under_its_own_key(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    keys = [job_key(n) for n in range(11, 15)]
    await asyncio.gather(
        *(
            client.proxy.RunJob(run_request(folder(k), k, "sleep", seconds=0.3))
            for k in keys
        )
    )
    for key in keys:
        text = "\n".join(client.logs[key])
        others = [other for other in keys if other != key]
        assert key in client.results
        assert f"{key} start" in text and f"{key} end" in text
        assert not any(other in text for other in others)


@pytest.mark.timeout(120)
async def test_force_stop_ends_a_blocked_job_and_its_child_only(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    blocked, neighbour = job_key(21), job_key(22)
    a_task = asyncio.ensure_future(
        client.proxy.RunJob(run_request(folder(blocked), blocked, "block"))
    )
    b_task = start_gated(client, folder, neighbour)
    pids = await read_pids(folder(blocked), blocked)
    await until(started(client, neighbour), 30)
    await client.proxy.StopJob(
        PythonServerStopJobRequest(jobKey=blocked, forceStop=True)
    )
    a = await a_task
    assert (a.exitCode, a.reason) == (143, "killed")
    assert await gone(pids["worker"], 10) and await gone(pids["child"], 10)
    assert b_task.done() is False
    release_job(folder(neighbour), neighbour)
    assert (await b_task).reason == "completed"


@pytest.mark.timeout(120)
async def test_a_job_that_ends_its_process_is_reported_crashed(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    crashed_key, neighbour = job_key(31), job_key(32)
    neighbour_task = start_gated(client, folder, neighbour)
    await until(started(client, neighbour), 30)
    crashed = await client.proxy.RunJob(
        run_request(folder(crashed_key), crashed_key, "exit")
    )
    assert (crashed.exitCode, crashed.reason) == (7, "crashed")
    assert neighbour_task.done() is False
    release_job(folder(neighbour), neighbour)
    assert (await neighbour_task).reason == "completed"


@default_model
@pytest.mark.timeout(120)
async def test_a_job_beyond_capacity_is_refused(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    keys = [job_key(n) for n in range(41, 45)]
    running = [start_gated(client, folder, key) for key in keys]
    await until(started(client, *keys), 30)
    fifth = await client.proxy.RunJob(
        run_request(folder(job_key(45)), job_key(45), "sleep", seconds=3)
    )
    assert (fifth.exitCode, fifth.reason) == (75, "busy")
    for key in keys:
        release_job(folder(key), key)
    assert [r.reason for r in await asyncio.gather(*running)] == ["completed"] * 4


@default_model
@pytest.mark.timeout(120)
async def test_a_stop_before_the_start_prevents_the_run(
    supervisor: SupervisorProcess, client: RecordingClient, project: Path
) -> None:
    key = job_key(51)
    await client.proxy.StopJob(PythonServerStopJobRequest(jobKey=key, forceStop=False))
    result = await client.proxy.RunJob(run_request(project, key, "sleep", seconds=30))
    assert result.reason == "stopped"
    assert key not in client.logs


@pytest.mark.timeout(120)
async def test_tokens_are_renewed_for_streaming_and_quiet_jobs(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    k1, k2 = job_key(61), job_key(62)
    results = await asyncio.gather(
        *(
            client.proxy.RunJob(
                run_request(
                    folder(key),
                    key,
                    "token",
                    seconds=60,
                    stream=stream,
                    env={TOKEN_ENV: fake_token("initial", 3600, 60)},
                )
            )
            for key, stream in ((k1, True), (k2, False))
        )
    )
    assert [r.reason for r in results] == ["completed"] * 2
    assert client.results[k1].outputArguments["subject"] == f"renewed-for-{k1}"
    quiet = json.loads(output_path(folder(k2), k2).read_text())
    assert quiet["subject"] == f"renewed-for-{k2}"


@pytest.mark.timeout(120)
async def test_a_dropped_client_never_leaves_two_workers_on_one_key(
    project: Path, worker_model: str
) -> None:
    key = job_key(71)
    with running_supervisor(
        max_jobs=2,
        spares=1,
        env={
            "UIPATH_SERVER_WORKER_MODEL": worker_model,
            "UIPATH_SERVER_STOP_TIMEOUT_SECONDS": "1",
        },
    ) as own:
        first = RecordingClient(own.pipe_name)
        await first.__aenter__()
        first_run = asyncio.ensure_future(
            first.proxy.RunJob(run_request(project, key, "block"))
        )
        first_worker = (await read_pids(project, key))["worker"]
        await first.aclose()
        first_run.cancel()
        await asyncio.gather(first_run, return_exceptions=True)

        refused = []
        accepted = None
        worker_alive_when_accepted = True
        deadline = time.monotonic() + 90
        async with RecordingClient(own.pipe_name) as second:
            resend = run_request(project, key, "gate")
            while time.monotonic() < deadline:
                attempt = asyncio.ensure_future(second.proxy.RunJob(resend))
                while not attempt.done() and key not in second.logs:
                    await asyncio.sleep(0.05)
                if attempt.done():
                    result = attempt.result()
                    assert "already running" in (result.error or "")
                    refused.append(result)
                    await asyncio.sleep(0.1)
                    continue
                worker_alive_when_accepted = pid_alive(first_worker)
                release_job(project, key)
                accepted = await attempt
                break
        assert refused and all("already running" in r.error for r in refused)
        assert not worker_alive_when_accepted
        assert accepted is not None and accepted.reason == "completed"


def make_eval_project(folder: Path, item: str, barrier: Path, count: int) -> Path:
    (folder / "evaluations" / "eval-sets").mkdir(parents=True)
    (folder / "evaluations" / "evaluators").mkdir(parents=True)
    (folder / "main.py").write_text(EVAL_SCRIPT)
    (folder / "uipath.json").write_text(
        json.dumps({"functions": {"main": "main.py:main"}})
    )
    (folder / "evaluations" / "evaluators" / "exact-match.json").write_text(
        json.dumps(EXACT_MATCH_EVALUATOR)
    )
    (folder / "evaluations" / "eval-sets" / "default.json").write_text(
        json.dumps(
            {
                "version": "1.0",
                "id": "E2ESet",
                "name": "E2E set",
                "evaluatorRefs": ["ExactMatchEvaluator"],
                "evaluations": [
                    {
                        "id": item,
                        "name": item,
                        "inputs": {
                            "name": item,
                            "barrier": str(barrier),
                            "count": count,
                        },
                        "expectedOutput": {"result": item},
                        "evaluationCriterias": {"ExactMatchEvaluator": None},
                    }
                ],
            }
        )
    )
    return folder


def eval_request(folder: Path, key: str, item: str) -> PythonServerRunRequest:
    return PythonServerRunRequest(
        jobKey=key,
        command="eval",
        args=[
            "main",
            "evaluations/eval-sets/default.json",
            "--eval-ids",
            repr([item]),
            "--no-report",
            "--workers",
            "1",
            "--output-file",
            str(folder / "eval-output.json"),
        ],
        workingDirectory=str(folder),
        streamOutputOverIpc=True,
    )


def scores(result: Any) -> dict[str, float]:
    found: dict[str, float] = {}
    for entry in result.outputArguments.get("evaluationSetResults", []):
        runs = entry.get("evaluationRunResults", [])
        found[entry["evaluationName"]] = min(
            (run["result"]["score"] for run in runs), default=-1.0
        )
    return found


@pytest.mark.timeout(120)
async def test_evaluation_jobs_run_side_by_side_in_their_own_folders(
    supervisor: SupervisorProcess,
    client: RecordingClient,
    tmp_path: Path,
    barrier: Path,
) -> None:
    items = [f"e{n}" for n in range(4)]
    folders = [
        make_eval_project(tmp_path / item, item, barrier, len(items)) for item in items
    ]
    keys = [job_key(81 + n) for n in range(4)]
    results = await asyncio.gather(
        *(
            client.proxy.RunJob(eval_request(folder, key, item))
            for folder, key, item in zip(folders, keys, items, strict=True)
        )
    )
    worker_pids = [
        int((folder / f"pid-{item}.txt").read_text())
        for folder, item in zip(folders, items, strict=True)
    ]
    assert [r.reason for r in results] == ["completed"] * 4
    assert len(set(worker_pids)) == 4
    assert all(
        scores(client.results[key]) == {item: 1.0}
        for key, item in zip(keys, items, strict=True)
    )


@pytest.mark.timeout(120)
@pytest.mark.parametrize(
    ("reuse_limit", "expect_reuse"),
    [(None, False), ("2", sys.platform in ("linux", "win32"))],
)
async def test_spawn_reuse_is_opt_in_and_each_job_gets_a_clean_environment(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    reuse_limit: str | None,
    expect_reuse: bool,
) -> None:
    first_key, second_key = job_key(91), job_key(92)
    env = {"UIPATH_SERVER_WORKER_MODEL": "spawn"}
    monkeypatch.delenv("UIPATH_SERVER_WORKER_REUSE_LIMIT", raising=False)
    if reuse_limit is not None:
        env["UIPATH_SERVER_WORKER_REUSE_LIMIT"] = reuse_limit
    with running_supervisor(max_jobs=1, spares=0, env=env) as own:
        async with RecordingClient(own.pipe_name) as client:
            one = await client.proxy.RunJob(
                run_request(
                    project, first_key, "env", name="E2E_LEFTOVER", value="x", set=True
                )
            )
            two = await client.proxy.RunJob(
                run_request(project, second_key, "env", name="E2E_LEFTOVER")
            )
            first = client.results[first_key].outputArguments
            second = client.results[second_key].outputArguments
    assert (one.reason, two.reason) == ("completed", "completed")
    assert first["variable"] == "x"
    assert second["variable"] is None
    assert second["cwd"] == str(project)
    assert (second["pid"] == first["pid"]) is expect_reuse


@pytest.mark.timeout(120)
@pytest.mark.parametrize("model", ["spawn", "fork"] if on_linux else ["spawn"])
async def test_a_worker_only_setting_reaches_the_job_and_not_under_its_prefixed_name(
    project: Path, monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    monkeypatch.chdir(project.parent)
    (project.parent / ".env").write_text("PROBE_WORKER_ONLY=base\n", encoding="utf-8")
    first_key, second_key = job_key(93), job_key(94)
    prefixed = "UIPATH_SERVER_WORKER_ENV_PROBE_WORKER_ONLY"
    with running_supervisor(
        max_jobs=1,
        spares=1,
        env={"UIPATH_SERVER_WORKER_MODEL": model, prefixed: "yes"},
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            await client.proxy.RunJob(
                run_request(project, first_key, "env", name="PROBE_WORKER_ONLY")
            )
            await client.proxy.RunJob(
                run_request(project, second_key, "env", name=prefixed)
            )
            plain = client.results[first_key].outputArguments
            under_prefix = client.results[second_key].outputArguments
    assert plain["variable"] == "yes"
    assert under_prefix["variable"] is None


SCOPE_SITECUSTOMIZE = """
import contextlib
import os

from uipath._cli import _server_core


@contextlib.asynccontextmanager
async def scope():
    with open(os.environ["PROBE_SCOPE_FILE"], "a") as f:
        f.write(str(os.getpid()) + "\\n")
    yield


_server_core.register_job_scope_provider(scope)
"""


@pytest.mark.timeout(120)
async def test_the_supervisor_reports_no_job_scope_without_a_provider() -> None:
    with running_supervisor(
        max_jobs=1, spares=1, env={"UIPATH_SERVER_WORKER_MODEL": "spawn"}
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
    assert "job-scope" not in info.capabilities


@pytest.mark.timeout(120)
async def test_a_scope_registered_at_worker_start_is_reported_and_entered(
    project: Path, tmp_path: Path
) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(SCOPE_SITECUSTOMIZE)
    scope_file = tmp_path / "scope.txt"
    inherited = os.environ.get("PYTHONPATH")
    worker_path = str(hooks) if not inherited else str(hooks) + os.pathsep + inherited
    with running_supervisor(
        max_jobs=1,
        spares=1,
        env={
            "UIPATH_SERVER_WORKER_MODEL": "spawn",
            "UIPATH_SERVER_WORKER_ENV_PYTHONPATH": worker_path,
            "PROBE_SCOPE_FILE": str(scope_file),
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
            result = await client.proxy.RunJob(
                run_request(project, job_key(95), "env", name="PROBE_SCOPE_FILE")
            )
        supervisor_pid = own.process.pid
    assert "job-scope" in info.capabilities
    assert result.reason == "completed"
    lines = scope_file.read_text().splitlines()
    assert len(lines) == 1
    assert lines[0] != str(supervisor_pid)


@pytest.mark.timeout(120)
async def test_a_supervisor_without_spares_lists_job_scope_before_any_job(
    tmp_path: Path,
) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(SCOPE_SITECUSTOMIZE)
    inherited = os.environ.get("PYTHONPATH")
    worker_path = str(hooks) if not inherited else str(hooks) + os.pathsep + inherited
    with running_supervisor(
        max_jobs=1,
        spares=0,
        env={
            "UIPATH_SERVER_WORKER_MODEL": "spawn",
            "UIPATH_SERVER_WORKER_ENV_PYTHONPATH": worker_path,
            "PROBE_SCOPE_FILE": str(tmp_path / "scope.txt"),
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
    assert info.runningJobs == 0
    assert "job-scope" in info.capabilities


@default_model
@pytest.mark.timeout(120)
async def test_a_typed_job_sees_its_settings_as_environment(
    client: RecordingClient, project: Path
) -> None:
    key = job_key(95)
    request = run_request(
        project,
        key,
        "envs",
        names="UIPATH_TENANT_ID,X,UIPATH_JOB_KEY",
        job=PythonJobSettings(tenantId=SHARED_TENANT),
        userVariables={"X": "1"},
    )

    result = await client.proxy.RunJob(request)
    info = await client.proxy.GetServerInfo()

    assert result.reason == "completed"
    seen = client.results[key].outputArguments["variables"]
    assert (seen["UIPATH_TENANT_ID"], seen["X"]) == (SHARED_TENANT, "1")
    assert seen["UIPATH_JOB_KEY"] == request.jobKey
    assert "typed-job" in info.capabilities


@default_model
@pytest.mark.timeout(120)
async def test_a_server_refuses_another_tenant_and_a_resume_from_another_runtime(
    project: Path, worker_model: str
) -> None:
    keys = [job_key(n) for n in (151, 152, 153, 154)]
    with running_supervisor(
        max_jobs=2,
        spares=1,
        env={
            "UIPATH_SERVER_WORKER_MODEL": worker_model,
            "UIPATH_SERVER_RUNTIME_VERSION": "9.9.9",
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
            invalid = run_request(
                project, job_key(150), "sleep", job=PythonJobSettings(tenantId="t2")
            )
            invalid.workingDirectory = str(project / "missing")
            rejected = await client.proxy.RunJob(invalid)
            first = await client.proxy.RunJob(
                run_request(
                    project,
                    keys[0],
                    "sleep",
                    seconds=0.1,
                    job=PythonJobSettings(organizationId="o", tenantId="t1"),
                )
            )
            other_tenant = await client.proxy.RunJob(
                run_request(
                    project,
                    keys[1],
                    "sleep",
                    seconds=0.1,
                    job=PythonJobSettings(organizationId="o", tenantId="t2"),
                )
            )
            other_runtime = await client.proxy.RunJob(
                run_request(
                    project,
                    keys[2],
                    "sleep",
                    seconds=0.1,
                    resume_version=1,
                    job=PythonJobSettings(
                        organizationId="o", tenantId="t1", runtimeVersion="1.0.0"
                    ),
                )
            )
            same_tenant = await client.proxy.RunJob(
                run_request(
                    project,
                    keys[3],
                    "sleep",
                    seconds=0.1,
                    job=PythonJobSettings(organizationId="o", tenantId="T1"),
                )
            )
            after = await client.proxy.GetServerInfo()
    assert info.runtimeVersion == "9.9.9"
    assert rejected.exitCode == 1
    assert rejected.error and "working directory" in rejected.error
    assert (first.exitCode, first.reason) == (0, "completed")
    assert (other_tenant.exitCode, other_tenant.reason) == (78, "tenant_mismatch")
    assert (other_runtime.exitCode, other_runtime.reason) == (78, "runtime_mismatch")
    assert (same_tenant.exitCode, same_tenant.reason) == (0, "completed")
    assert after.runningJobs == 0


@pytest.mark.timeout(120)
async def test_malformed_args_do_not_pin_the_supervisor(
    project: Path, worker_model: str
) -> None:
    with running_supervisor(
        max_jobs=1, spares=0, env={"UIPATH_SERVER_WORKER_MODEL": worker_model}
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            invalid = run_request(
                project, job_key(156), "sleep", job=PythonJobSettings(tenantId="t1")
            )
            invalid.args = '"unclosed'
            rejected = await client.proxy.RunJob(invalid)
            valid = await client.proxy.RunJob(
                run_request(
                    project, job_key(157), "sleep", job=PythonJobSettings(tenantId="t2")
                )
            )
    assert (rejected.exitCode, rejected.reason) == (1, "failed")
    assert rejected.error and "args" in rejected.error
    assert (valid.exitCode, valid.reason) == (0, "completed")


@pytest.mark.timeout(120)
async def test_worker_directory_refusal_does_not_pin_the_supervisor(
    project: Path, worker_model: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The same relative path exists for the supervisor but not its workers.
    monkeypatch.chdir(tmp_path)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(f"import os\nos.chdir({str(hooks)!r})\n")
    with running_supervisor(
        max_jobs=1,
        spares=0,
        env={
            "UIPATH_SERVER_WORKER_MODEL": worker_model,
            "UIPATH_SERVER_WORKER_ENV_PYTHONPATH": python_path_with(hooks),
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            invalid = run_request(
                project, job_key(156), "sleep", job=PythonJobSettings(tenantId="t1")
            )
            invalid.workingDirectory = project.name
            rejected = await client.proxy.RunJob(invalid)
            valid = await client.proxy.RunJob(
                run_request(
                    project, job_key(157), "sleep", job=PythonJobSettings(tenantId="t2")
                )
            )
    assert (rejected.exitCode, rejected.reason) == (1, "failed")
    assert rejected.error and "working directory" in rejected.error
    assert (valid.exitCode, valid.reason) == (0, "completed")


@pytest.mark.timeout(120)
async def test_force_stop_during_worker_directory_change(
    project: Path, worker_model: str, tmp_path: Path
) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    entered = tmp_path / "entered"
    (hooks / "sitecustomize.py").write_text(
        "import os, time\n"
        "original = os.chdir\n"
        "def change(path):\n"
        f"    if path == {str(project)!r}:\n"
        f"        open({str(entered)!r}, 'w').close()\n"
        "        time.sleep(90)\n"
        "    original(path)\n"
        "os.chdir = change\n"
    )
    with running_supervisor(
        max_jobs=2,
        spares=0,
        env={
            "UIPATH_SERVER_WORKER_MODEL": worker_model,
            "UIPATH_SERVER_WORKER_ENV_PYTHONPATH": python_path_with(hooks),
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            first = run_request(
                project, job_key(158), "sleep", job=PythonJobSettings(tenantId="t1")
            )
            other = run_request(
                project, job_key(159), "sleep", job=PythonJobSettings(tenantId="t2")
            )
            run = asyncio.ensure_future(client.proxy.RunJob(first))
            await until(entered.exists, 30)
            assert (await client.proxy.RunJob(other)).reason == "tenant_mismatch"
            stop = PythonServerStopJobRequest(jobKey=first.jobKey, forceStop=True)
            assert await asyncio.wait_for(client.proxy.StopJob(stop), 15)
            assert (await asyncio.wait_for(run, 10)).reason == "killed"
            # Without a worker reply the supervisor must assume dispatch succeeded.
            assert (await client.proxy.RunJob(other)).reason == "tenant_mismatch"
            assert (await client.proxy.GetServerInfo()).runningJobs == 0


@pytest.mark.timeout(120)
async def test_resume_uses_the_advertised_runtime_despite_a_launch_directory_dotenv(
    project: Path, worker_model: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("UIPATH_SERVER_RUNTIME_VERSION=from-file\n")
    monkeypatch.chdir(tmp_path)
    with running_supervisor(
        max_jobs=1,
        spares=1,
        env={"UIPATH_SERVER_WORKER_MODEL": worker_model},
        runtime_version="from-cli",
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
            result = await client.proxy.RunJob(
                run_request(
                    project,
                    job_key(155),
                    "sleep",
                    resume_version=2,
                    job=PythonJobSettings(
                        tenantId="t", runtimeVersion=info.runtimeVersion
                    ),
                )
            )
    assert info.runtimeVersion == "from-cli"
    assert (result.exitCode, result.reason) == (0, "completed")


@default_model
@pytest.mark.timeout(120)
async def test_a_large_result_passes_through_the_supervisor(
    supervisor: SupervisorProcess, client: RecordingClient, project: Path
) -> None:
    key = job_key(101)
    result = await client.proxy.RunJob(run_request(project, key, "big", mib=2))
    assert result.reason == "completed"
    assert len(client.results[key].outputArguments["data"]) == 2 * 1024 * 1024


@default_model
@pytest.mark.timeout(120)
async def test_many_log_lines_arrive_in_order(
    supervisor: SupervisorProcess, client: RecordingClient, project: Path
) -> None:
    key = job_key(111)
    result = await client.proxy.RunJob(run_request(project, key, "chatty", lines=5000))
    numbers = [
        int(m.group(1))
        for line in client.logs[key]
        if (m := re.search(r" line (\d+)$", line))
    ]
    assert result.reason == "completed"
    assert numbers == list(range(5000))


@pytest.mark.timeout(120)
async def test_stray_output_is_labelled_with_its_job(
    supervisor: SupervisorProcess, client: RecordingClient, project: Path
) -> None:
    key = job_key(121)
    result = await client.proxy.RunJob(run_request(project, key, "print", stream=False))
    labelled = f"[job {key}] marker-{key}"
    assert result.reason == "completed"
    await until(lambda: labelled in supervisor.output())


@default_model
@pytest.mark.timeout(120)
async def test_server_info_reports_capacity_and_running_jobs(
    supervisor: SupervisorProcess,
    client: RecordingClient,
    folder: Folders,
    worker_model: str,
) -> None:
    keys = [job_key(131), job_key(132)]
    running = [start_gated(client, folder, key) for key in keys]
    await until(started(client, *keys), 30)
    info = await client.proxy.GetServerInfo()
    assert (info.workerModel, info.maxConcurrentJobs, info.runningJobs) == (
        worker_model,
        4,
        2,
    )
    for key in keys:
        release_job(folder(key), key)
    await asyncio.gather(*running)


@dataclass
class _LegacyResult:
    exitCode: int = 0
    error: str | None = None


class IPythonRuntimeServer:
    async def Register(self) -> bool:
        raise NotImplementedError

    async def RunJob(self, request: PythonServerRunRequest) -> _LegacyResult:
        raise NotImplementedError


@default_model
@pytest.mark.timeout(120)
async def test_a_client_that_ignores_the_new_fields_still_works(
    supervisor: SupervisorProcess, project: Path
) -> None:
    async with RecordingClient(
        supervisor.pipe_name, contract=IPythonRuntimeServer
    ) as legacy:
        result = await legacy.proxy.RunJob(
            run_request(project, job_key(141), "sleep", seconds=0.2)
        )
    assert (result.exitCode, result.error) == (0, None)


@pytest.mark.timeout(120)
async def test_workers_do_not_outlive_a_killed_supervisor(
    folder: Folders, worker_model: str
) -> None:
    key = job_key(151)
    mode = "block" if worker_model == "fork" or not on_linux else "hold"
    with running_supervisor(
        max_jobs=2, spares=1, env={"UIPATH_SERVER_WORKER_MODEL": worker_model}
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            running = asyncio.ensure_future(
                client.proxy.RunJob(run_request(folder(key), key, mode))
            )
            pids = await read_pids(folder(key), key)
            below = descendants_of(own.process.pid) if on_linux else []
            assert below or not on_linux
            own.process.kill()
            await asyncio.gather(running, return_exceptions=True)
    assert await gone(pids["worker"], 45) and await gone(pids["child"], 45)
    for pid in below:
        assert await gone(pid, 45)
    assert await no_workers_of(own.process.pid, 45)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM is a POSIX signal")
@pytest.mark.timeout(120)
async def test_a_terminated_supervisor_ends_its_jobs_and_workers(
    project: Path, worker_model: str
) -> None:
    key = job_key(171)
    with running_supervisor(
        max_jobs=2, spares=1, env={"UIPATH_SERVER_WORKER_MODEL": worker_model}
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            running = asyncio.ensure_future(
                client.proxy.RunJob(run_request(project, key, "block"))
            )
            pids = await read_pids(project, key)
            below = descendants_of(own.process.pid) if on_linux else []
            assert below or not on_linux
            own.process.terminate()
            exit_code = await asyncio.to_thread(own.process.wait, 20)
            await asyncio.gather(running, return_exceptions=True)
        assert exit_code == 0
        await until(lambda: "Shutting down" in own.output())
        assert await gone(pids["worker"], 10) and await gone(pids["child"], 10)
        assert await no_workers_of(own.process.pid, 10)
        for pid in below:
            assert await gone(pid, 10)


@pytest.mark.timeout(120)
async def test_a_child_left_behind_by_a_finished_job_prevents_worker_reuse(
    project: Path, worker_model: str
) -> None:
    key = job_key(161)
    with running_supervisor(
        max_jobs=1,
        spares=1,
        env={
            "UIPATH_SERVER_WORKER_MODEL": worker_model,
            "UIPATH_SERVER_WORKER_REUSE_LIMIT": "2",
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            result = await client.proxy.RunJob(
                run_request(project, key, "block", seconds=0.2)
            )
            pids = await read_pids(project, key)
            assert result.reason == "completed"
            assert await gone(pids["child"], 20)
            assert await gone(pids["worker"], 20)


@pytest.mark.timeout(120)
async def test_a_child_left_behind_by_a_finished_job_ends_with_the_default_reuse_limit(
    project: Path, worker_model: str
) -> None:
    key = job_key(162)
    with running_supervisor(
        max_jobs=1, spares=1, env={"UIPATH_SERVER_WORKER_MODEL": worker_model}
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            result = await client.proxy.RunJob(
                run_request(project, key, "block", seconds=0.2)
            )
            pids = await read_pids(project, key)
            assert result.reason == "completed"
            assert await gone(pids["child"], 20)
            assert await gone(pids["worker"], 20)


@pytest.mark.timeout(120)
async def test_a_child_started_just_before_its_job_ends_does_not_outlive_its_worker(
    project: Path, worker_model: str
) -> None:
    key = job_key(163)
    with running_supervisor(
        max_jobs=1,
        spares=1,
        env={
            "UIPATH_SERVER_WORKER_MODEL": worker_model,
            "UIPATH_SERVER_WORKER_REUSE_LIMIT": "2",
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            result = await client.proxy.RunJob(
                run_request(project, key, "block", seconds=0.01)
            )
            pids = await read_pids(project, key)
            assert result.reason == "completed"
            assert await gone(pids["child"], 20)
            assert await gone(pids["worker"], 20)


linux_only = pytest.mark.skipif(not on_linux, reason="forked workers need Linux")
FORK_ENV = {"UIPATH_SERVER_WORKER_MODEL": "fork"}


@linux_only
@pytest.mark.timeout(120)
async def test_thirty_two_jobs_run_at_once_on_forked_workers(
    folder: Folders, barrier: Path
) -> None:
    keys = [job_key(n) for n in range(201, 233)]
    with running_supervisor(max_jobs=32, spares=1, env=FORK_ENV) as own:
        async with RecordingClient(own.pipe_name) as client:
            results = await asyncio.gather(
                *(
                    client.proxy.RunJob(
                        run_request(
                            folder(k),
                            k,
                            "barrier",
                            directory=str(barrier),
                            count=32,
                            seconds=90,
                        )
                    )
                    for k in keys
                )
            )
            info = await client.proxy.GetServerInfo()
    assert [r.reason for r in results] == ["completed"] * 32
    assert info.workerModel == "fork"


@linux_only
@pytest.mark.timeout(120)
async def test_each_forked_job_runs_in_a_process_of_its_own(folder: Folders) -> None:
    keys = [job_key(n) for n in range(241, 245)]
    with running_supervisor(max_jobs=4, spares=1, env=FORK_ENV) as own:
        async with RecordingClient(own.pipe_name) as client:
            results = await asyncio.gather(
                *(
                    client.proxy.RunJob(
                        run_request(folder(k), k, "env", name="E2E_UNSET")
                    )
                    for k in keys
                )
            )
            pids = [client.results[k].outputArguments["pid"] for k in keys]
    assert [r.reason for r in results] == ["completed"] * 4
    assert len(set(pids)) == 4
    assert own.process.pid not in pids
    assert len(template_pids(own)) == 1
    assert not set(template_pids(own)) & set(pids)


@linux_only
@pytest.mark.timeout(120)
async def test_a_forked_worker_runs_the_job_inside_the_scope_from_a_worker_only_path(
    project: Path, tmp_path: Path
) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(SCOPE_SITECUSTOMIZE)
    scope_file = tmp_path / "scope.txt"
    prefixed = "UIPATH_SERVER_WORKER_ENV_PYTHONPATH"
    key = job_key(96)
    with running_supervisor(
        max_jobs=1,
        spares=1,
        env={
            **FORK_ENV,
            prefixed: python_path_with(hooks),
            "PROBE_SCOPE_FILE": str(scope_file),
        },
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
            result = await client.proxy.RunJob(
                run_request(project, key, "env", name=prefixed)
            )
            outputs = client.results[key].outputArguments
        supervisor_pid = own.process.pid
    assert info.workerModel == "fork"
    assert "job-scope" in info.capabilities
    assert result.reason == "completed"
    assert outputs["variable"] is None
    assert outputs["pid"] != supervisor_pid
    assert scope_file.read_text().splitlines() == [str(outputs["pid"])]


@linux_only
@pytest.mark.timeout(120)
@pytest.mark.parametrize("without_pidfd", [False, True])
async def test_force_stop_with_a_stalled_template_preserves_the_other_worker(
    folder: Folders, tmp_path: Path, without_pidfd: bool
) -> None:
    if sys.platform != "linux":
        pytest.skip("requires Linux signals")
    env = dict(FORK_ENV)
    if without_pidfd:
        # Force the supervisor to ask the stalled template to stop its child.
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        (hooks / "sitecustomize.py").write_text(
            "import signal\n"
            "if hasattr(signal, 'pidfd_send_signal'):\n"
            "    del signal.pidfd_send_signal\n"
        )
        env["PYTHONPATH"] = python_path_with(hooks)
    blocked, neighbour, followup = (job_key(i) for i in (262, 263, 264))
    with running_supervisor(max_jobs=2, spares=0, env=env) as own:
        async with RecordingClient(own.pipe_name) as client:
            target = asyncio.ensure_future(
                client.proxy.RunJob(run_request(folder(blocked), blocked, "block"))
            )
            other = start_gated(client, folder, neighbour)
            pids = await read_pids(folder(blocked), blocked)
            await until(started(client, neighbour), 30)
            (template,) = template_pids(own)
            os.kill(template, signal.SIGSTOP)
            try:
                assert await client.proxy.StopJob(
                    PythonServerStopJobRequest(jobKey=blocked, forceStop=True)
                )
                assert (await target).reason == "killed"
                assert await gone(pids["worker"], 5)
                assert await gone(pids["child"], 5)
                assert not other.done()
                fresh = await client.proxy.RunJob(
                    run_request(folder(followup), followup, "sleep", seconds=0.1)
                )
                assert fresh.reason == "completed"
                assert len(template_pids(own)) == 2
                assert (await client.proxy.GetServerInfo()).healthy
            finally:
                if pid_alive(template):
                    os.kill(template, signal.SIGCONT)
                release_job(folder(neighbour), neighbour)
            assert (await other).reason == "completed"


@linux_only
@pytest.mark.timeout(120)
async def test_jobs_keep_running_after_the_template_is_killed(
    folder: Folders,
) -> None:
    keys = [job_key(n) for n in range(251, 254)]
    with running_supervisor(max_jobs=4, spares=1, env=FORK_ENV) as own:
        async with RecordingClient(own.pipe_name) as client:
            first_two = [start_gated(client, folder, k) for k in keys[:2]]
            await until(started(client, *keys[:2]), 30)
            (first_template,) = template_pids(own)
            end_process(first_template)
            third = await client.proxy.RunJob(
                run_request(folder(keys[2]), keys[2], "sleep", seconds=0.2)
            )
            await until(lambda: len(template_pids(own)) >= 2, 30)
            assert [job.done() for job in first_two] == [False, False]
            for key in keys[:2]:
                release_job(folder(key), key)
            results = [*await asyncio.gather(*first_two), third]
            info = await client.proxy.GetServerInfo()
    assert [r.reason for r in results] == ["completed"] * 3
    ready = template_pids(own)
    assert len(ready) == 2
    assert ready[0] == first_template
    assert ready[1] != first_template
    assert info.workerModel == "fork"


@linux_only
@pytest.mark.timeout(120)
async def test_supervisor_cleans_up_a_worker_group_after_both_leaders_exit(
    project: Path,
) -> None:
    key = job_key(254)
    pids: dict[str, int] = {}
    try:
        with running_supervisor(max_jobs=1, spares=0, env=FORK_ENV) as own:
            async with RecordingClient(own.pipe_name) as client:
                running = asyncio.ensure_future(
                    client.proxy.RunJob(run_request(project, key, "block"))
                )
                pids = await read_pids(project, key)
                (template,) = template_pids(own)
                kill_process(template)
                assert await gone(template, 10)
                assert pid_alive(pids["child"])
                kill_process(pids["worker"])
                result = await asyncio.wait_for(running, 30)
                assert result.reason == "crashed"
                assert await gone(pids["child"], 10)
    finally:
        if pids and pid_alive(pids["child"]):
            kill_process(pids["child"])


@linux_only
@pytest.mark.timeout(120)
async def test_a_forked_worker_flushes_and_runs_its_exit_hooks_when_its_template_is_gone(
    folder: Folders, tmp_path: Path
) -> None:
    key = job_key(255)
    hook_marker = tmp_path / f"hook-{key}"
    with running_supervisor(max_jobs=2, spares=1, env=FORK_ENV) as own:
        async with RecordingClient(own.pipe_name) as client:
            job = asyncio.ensure_future(
                client.proxy.RunJob(
                    run_request(
                        folder(key),
                        key,
                        "hook",
                        stream=False,
                        directory=str(tmp_path),
                    )
                )
            )
            await until((tmp_path / f"started-{key}").exists, 30)
            (template,) = template_pids(own)
            end_process(template)
            await until(lambda: not pid_alive(template), 30)
            release_job(folder(key), key)
            result = await job
        await until(hook_marker.exists, 30, "the exit hook never ran")
        await until(lambda: f"last-{key}" in own.output(), 30, "the last line was lost")
    assert result.reason == "completed"
    assert hook_marker.read_text() == "ran"


@linux_only
@pytest.mark.timeout(120)
async def test_an_unsafe_preload_makes_the_server_use_spares(
    tmp_path: Path, project: Path
) -> None:
    directory = tmp_path / "mods"
    directory.mkdir()
    write_module(directory, "e2e_thread_module", THREAD_MODULE)
    fake_distribution(
        directory,
        "uipath.preload",
        "e2e_thread_loader",
        names_returning("e2e_thread_module"),
    )
    inherited = os.environ.get("PYTHONPATH")
    path = str(directory) if not inherited else f"{directory}{os.pathsep}{inherited}"
    with running_supervisor(
        max_jobs=2, spares=1, env={**FORK_ENV, "PYTHONPATH": path}
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            result = await client.proxy.RunJob(
                run_request(project, job_key(261), "sleep", seconds=0.2)
            )
            info = await client.proxy.GetServerInfo()
    assert result.reason == "completed"
    assert info.workerModel == "spawn"
    assert "using spare workers" in own.output()
    assert template_pids(own) == []


@pytest.mark.skipif(not memory_supported(), reason="memory is not measured here")
@pytest.mark.timeout(120)
async def test_a_job_over_its_memory_limit_is_ended_and_its_neighbour_finishes(
    client: RecordingClient, folder: Folders
) -> None:
    baseline = await client.proxy.RunJob(
        run_request(folder(job_key(171)), job_key(171), "sleep", seconds=0.2)
    )
    assert baseline.usage is not None and baseline.usage.peakMemoryMb is not None
    start = baseline.usage.peakMemoryMb
    a_key, b_key = job_key(172), job_key(173)
    b_task = start_gated(client, folder, b_key)
    await until(started(client, b_key), 30)
    started_at = time.monotonic()
    a_task = asyncio.ensure_future(
        client.proxy.RunJob(
            run_request(
                folder(a_key),
                a_key,
                "alloc",
                seconds=30,
                mib=400,
                job=PythonJobSettings(
                    tenantId=SHARED_TENANT, memoryLimitMb=start + 200
                ),
            )
        )
    )
    a = await a_task
    a_elapsed = time.monotonic() - started_at
    assert b_task.done() is False
    release_job(folder(b_key), b_key)
    b = await b_task
    info = await client.proxy.GetServerInfo()
    assert (a.exitCode, a.reason) == (137, "memory_limit")
    assert b.reason == "completed"
    assert b.usage is not None and b.usage.peakMemoryMb is not None
    assert b.usage.peakMemoryMb > 0
    assert a_elapsed < 20
    assert a.usage is not None and a.usage.durationSeconds < 20
    assert a.usage is not None and a.usage.peakMemoryMb is not None
    assert a.usage.peakMemoryMb > start + 200
    assert "memory-limit" in info.capabilities and "usage" in info.capabilities
    assert info.runningJobs == 0


@pytest.mark.skipif(not memory_supported(), reason="memory is not measured here")
@pytest.mark.timeout(120)
async def test_a_job_over_its_memory_limit_in_a_child_process_is_ended(
    client: RecordingClient, folder: Folders
) -> None:
    baseline = await client.proxy.RunJob(
        run_request(folder(job_key(174)), job_key(174), "sleep", seconds=0.2)
    )
    assert baseline.usage is not None and baseline.usage.peakMemoryMb is not None
    start = baseline.usage.peakMemoryMb
    key = job_key(175)
    started_at = time.monotonic()
    run = asyncio.ensure_future(
        client.proxy.RunJob(
            run_request(
                folder(key),
                key,
                "alloc_child",
                seconds=30,
                mib=400,
                job=PythonJobSettings(
                    tenantId=SHARED_TENANT, memoryLimitMb=start + 200
                ),
            )
        )
    )
    pids = await read_pids(folder(key), key)
    result = await run
    elapsed = time.monotonic() - started_at
    assert (result.exitCode, result.reason) == (137, "memory_limit")
    assert elapsed < 20
    assert result.usage is not None and result.usage.peakMemoryMb is not None
    assert result.usage.peakMemoryMb > start + 200
    assert await gone(pids["child"], 10)


@pytest.mark.timeout(120)
async def test_a_graceful_stop_ends_a_running_job_as_stopped_and_leaves_its_neighbour(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    target, neighbour = job_key(181), job_key(182)
    running = asyncio.ensure_future(
        client.proxy.RunJob(run_request(folder(target), target, "sleep", seconds=300))
    )
    other = start_gated(client, folder, neighbour)
    await until(started(client, target, neighbour), 30)

    answered = await client.proxy.StopJob(
        PythonServerStopJobRequest(jobKey=target, forceStop=False)
    )
    stopped = await running

    assert answered is True
    assert (stopped.exitCode, stopped.reason) == (143, "stopped")
    assert other.done() is False
    release_job(folder(neighbour), neighbour)
    assert (await other).reason == "completed"


@pytest.mark.skipif(
    sys.platform not in ("linux", "win32"),
    reason="requires /proc or Windows process enumeration",
)
@pytest.mark.timeout(120)
async def test_ready_workers_killed_from_outside_do_not_stop_the_next_jobs(
    folder: Folders, barrier: Path, worker_model: str
) -> None:
    keys = [job_key(191), job_key(192)]
    with running_supervisor(
        max_jobs=2, spares=2, env={"UIPATH_SERVER_WORKER_MODEL": worker_model}
    ) as own:

        def ready_workers() -> list[int]:
            if worker_model == "spawn":
                return worker_pids_of(own.process.pid)
            templates = template_pids(own)
            return descendants_of(templates[0]) if templates else []

        await until(lambda: len(ready_workers()) >= 2, 60)
        victims = set(ready_workers())
        for pid in victims:
            with contextlib.suppress(OSError):
                kill_process(pid)
        await until(
            lambda: not any(pid_alive(pid) for pid in victims),
            30,
            "the killed ready workers are still alive",
        )

        async with RecordingClient(own.pipe_name) as client:
            results = await asyncio.gather(
                *(
                    client.proxy.RunJob(
                        run_request(
                            folder(key),
                            key,
                            "barrier",
                            directory=str(barrier),
                            count=2,
                        )
                    )
                    for key in keys
                )
            )
    assert [r.reason for r in results] == ["completed"] * 2


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.timeout(120)
async def test_a_job_whose_supervisor_is_killed_takes_its_processes_with_it(
    project: Path,
) -> None:
    key = job_key(162)
    pids: dict[str, int] = {}
    try:
        with running_supervisor(
            max_jobs=1,
            spares=1,
            env={"UIPATH_SERVER_WORKER_MODEL": "spawn"},
        ) as own:
            async with RecordingClient(own.pipe_name) as client:
                running = asyncio.ensure_future(
                    client.proxy.RunJob(run_request(project, key, "block", seconds=3))
                )
                pids = await read_pids(project, key)
                own.process.kill()
                await asyncio.gather(running, return_exceptions=True)
        assert await gone(pids["child"], 20)
        assert await gone(pids["worker"], 20)
    finally:
        if pids and pid_alive(pids["child"]):
            kill_process(pids["child"])


@linux_only
@pytest.mark.timeout(120)
async def test_a_forked_job_whose_supervisor_is_killed_takes_its_processes_with_it(
    project: Path,
) -> None:
    key = job_key(163)
    pids: dict[str, int] = {}
    try:
        with running_supervisor(max_jobs=1, spares=1, env=FORK_ENV) as own:
            async with RecordingClient(own.pipe_name) as client:
                running = asyncio.ensure_future(
                    client.proxy.RunJob(run_request(project, key, "block", seconds=3))
                )
                pids = await read_pids(project, key)
                own.process.kill()
                await asyncio.gather(running, return_exceptions=True)
        assert await gone(pids["child"], 20)
        assert await gone(pids["worker"], 20)
    finally:
        if pids and pid_alive(pids["child"]):
            kill_process(pids["child"])


needs_landlock = pytest.mark.skipif(
    not on_linux or landlock_abi() < MIN_LANDLOCK_ABI, reason="requires Landlock ABI 3"
)
CONFINED = confined_job()


@pytest.fixture(scope="module")
def confining_supervisor() -> Iterator[SupervisorProcess]:
    with running_supervisor(max_jobs=6, spares=2, env=FORK_ENV) as own:
        yield own


@pytest.fixture
async def confining(
    confining_supervisor: SupervisorProcess,
) -> AsyncIterator[RecordingClient]:
    async with RecordingClient(confining_supervisor.pipe_name) as connected:
        info = await connected.proxy.GetServerInfo()
        if info.workerModel != "fork":
            pytest.skip("the fork template is not safe to use here")
        yield connected


async def run_in(
    client: RecordingClient,
    directory: Path,
    number: int,
    mode: str,
    job: PythonJobSettings | None = CONFINED,
    **extra: Any,
) -> tuple[Any, dict[str, Any]]:
    key = job_key(number)
    result = await client.proxy.RunJob(
        run_request(directory, key, mode, job=job, **extra)
    )
    outputs = client.results[key].outputArguments if key in client.results else {}
    return result, outputs


@pytest.fixture
def two_directories(folder: Folders) -> tuple[Path, Path]:
    first, second = folder("first"), folder("second")
    (second / "secret.txt").write_text("secret")
    return first, second


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_bad_job_directory_fails_after_confinement_without_pinning_the_tenant(
    folder: Folders,
) -> None:
    directory = folder("bad-temp")
    (directory / "__uipath").write_text("not a directory")
    with running_supervisor(max_jobs=1, spares=1, env=FORK_ENV) as own:
        async with RecordingClient(own.pipe_name) as client:
            if (await client.proxy.GetServerInfo()).workerModel != "fork":
                pytest.skip("the fork template is not safe to use here")
            result, outputs = await run_in(
                client, directory, 398, "env", confined_job(tenantId="t1")
            )
            retry, _ = await run_in(
                client, folder("next"), 399, "env", confined_job(tenantId="t2")
            )

    assert (result.exitCode, result.reason) == (1, "failed")
    assert "Cannot create job temporary directory" in str(result.error)
    assert outputs == {}
    assert (retry.exitCode, retry.reason) == (0, "completed")


@needs_landlock
@pytest.mark.timeout(120)
async def test_confined_relative_job_directory_uses_the_attempt_for_temporary_files(
    confining: RecordingClient, folder: Folders
) -> None:
    directory = folder("relative-temp")
    work = directory / "work"
    work.mkdir()
    result, outputs = await run_in(
        confining, directory, 400, "tempfile", confined_job(jobWorkingDirectory="work")
    )

    assert (result.exitCode, result.reason) == (0, "completed")
    assert Path(outputs["path"]).parent == work / "__uipath" / "tmp"


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_job_works_in_its_own_directory_and_not_in_its_neighbours(
    confining: RecordingClient, two_directories: tuple[Path, Path]
) -> None:
    first, second = two_directories
    secret = str(second / "secret.txt")
    info = await confining.proxy.GetServerInfo()

    attempts: dict[str, tuple[str, dict[str, Any]]] = {
        "read_own": ("read", {"path": str(first / "main.py")}),
        "write_own": ("write", {"path": str(first / "written.txt")}),
        "read_other": ("read", {"path": secret}),
        "write_other": ("write", {"path": str(second / "written.txt")}),
        "list_other": ("list", {"path": str(second)}),
        "list_parent": ("list", {"path": str(first.parent)}),
        "list_proc": ("list", {"path": "/proc"}),
        "read_own_status": ("read", {"path": "/proc/self/status"}),
    }
    answers = {}
    for number, (name, (mode, extra)) in enumerate(attempts.items(), start=300):
        result, outputs = await run_in(confining, first, number, mode, **extra)
        assert result.reason == "completed", (name, result)
        answers[name] = outputs["outcome"]
    temp_result, temp_outputs = await run_in(confining, first, 310, "tempfile")
    unconfined, unconfined_outputs = await run_in(
        confining, first, 311, "read", job=None, path=secret
    )

    assert "file-confinement" in info.capabilities
    assert answers == {
        "read_own": "ok",
        "write_own": "ok",
        "read_other": "PermissionError",
        "write_other": "PermissionError",
        "list_other": "PermissionError",
        "list_parent": "PermissionError",
        "list_proc": "PermissionError",
        "read_own_status": "PermissionError",
    }
    assert (first / "written.txt").read_text() == "written"
    assert not (second / "written.txt").exists()
    assert temp_result.reason == "completed"
    assert Path(temp_outputs["path"]).parent == first / "__uipath" / "tmp"
    assert (unconfined.reason, unconfined_outputs["outcome"]) == ("completed", "ok")


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_job_that_runs_for_seconds_completes(
    confining: RecordingClient, two_directories: tuple[Path, Path]
) -> None:
    started_at = time.monotonic()

    result, _ = await run_in(confining, two_directories[0], 320, "sleep", seconds=2.5)

    assert result.reason == "completed"
    assert time.monotonic() - started_at >= 2.5


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_job_cannot_inspect_or_signal_another_job(
    confining: RecordingClient, two_directories: tuple[Path, Path]
) -> None:
    first_dir, second_dir = two_directories
    first_key = job_key(330)
    first = asyncio.ensure_future(
        run_in(confining, first_dir, 330, "announce", seconds=60)
    )
    first_pid = (await read_pids(first_dir, first_key))["worker"]
    try:
        _, environ = await run_in(
            confining, second_dir, 331, "proc", name="environ", pid=first_pid
        )
        _, maps = await run_in(
            confining, second_dir, 332, "proc", name="maps", pid=first_pid
        )
        _, parent = await run_in(confining, second_dir, 333, "proc", name="environ")
        _, command_line = await run_in(
            confining, second_dir, 336, "proc", name="cmdline", pid=first_pid
        )
        _, signalled = await run_in(confining, second_dir, 334, "signal", pid=first_pid)
        _, control = await run_in(
            confining, second_dir, 335, "proc", job=None, name="environ", pid=first_pid
        )
    finally:
        release_job(first_dir, first_key)
    first_result, _ = await first

    assert environ["outcome"] == "PermissionError"
    assert maps["outcome"] == "PermissionError"
    assert parent["outcome"] == "PermissionError"
    assert command_line["outcome"] == "PermissionError"
    assert control["outcome"] == "ok"
    if landlock_abi() >= 6:
        assert signalled["outcome"] == "PermissionError"
    assert first_result.reason == "completed"
    if memory_supported():
        assert first_result.usage is not None
        assert first_result.usage.peakMemoryMb is not None
        assert first_result.usage.peakMemoryMb > 0


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_job_reads_and_writes_the_paths_its_description_names(
    confining: RecordingClient, two_directories: tuple[Path, Path]
) -> None:
    first, second = two_directories
    secret = str(second / "secret.txt")
    readable = confined_job(readablePaths=[str(second)])
    writable = confined_job(writablePaths=[str(second)])

    _, read_it = await run_in(confining, first, 340, "read", readable, path=secret)
    _, write_it = await run_in(
        confining, first, 341, "write", readable, path=str(second / "new.txt")
    )
    _, write_there = await run_in(
        confining, first, 342, "write", writable, path=str(second / "new.txt")
    )

    assert read_it["outcome"] == "ok"
    assert write_it["outcome"] == "PermissionError"
    assert write_there["outcome"] == "ok"
    assert (second / "new.txt").read_text() == "written"


@pytest.mark.timeout(120)
async def test_a_server_on_spawned_workers_refuses_a_confined_job(
    project: Path,
) -> None:
    with running_supervisor(
        max_jobs=1, spares=1, env={"UIPATH_SERVER_WORKER_MODEL": "spawn"}
    ) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
            result = await client.proxy.RunJob(
                run_request(project, job_key(350), "sleep", job=CONFINED)
            )

    assert "file-confinement" not in info.capabilities
    assert (result.exitCode, result.reason) == (78, "confinement_unavailable")


@needs_landlock
@pytest.mark.timeout(120)
@pytest.mark.parametrize("field", ["readablePaths", "writablePaths"])
async def test_proc_grants_are_rejected_before_starting_a_confined_job(
    confining: RecordingClient, folder: Folders, field: str
) -> None:
    directory = folder("invalid-grant")
    job = confined_job(**{field: ["/proc"]})

    result, outputs = await run_in(confining, directory, 360, "env", job)

    assert (result.exitCode, result.reason) == (1, "failed")
    assert f"job.{field}" in str(result.error)
    assert outputs == {}
    fresh, _ = await run_in(confining, directory, 361, "env")
    assert fresh.reason == "completed"


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_job_is_stopped_gracefully_and_the_server_goes_on(
    confining: RecordingClient, two_directories: tuple[Path, Path]
) -> None:
    first = two_directories[0]
    key = job_key(380)
    running = asyncio.ensure_future(run_in(confining, first, 380, "sleep", seconds=300))
    await until(started(confining, key), 30)

    answered = await confining.proxy.StopJob(
        PythonServerStopJobRequest(jobKey=key, forceStop=False)
    )
    stopped, _ = await running
    next_result, _ = await run_in(confining, first, 381, "sleep", seconds=0.2)
    unconfined, _ = await run_in(confining, first, 382, "sleep", None, seconds=0.2)

    assert answered is True
    assert (stopped.exitCode, stopped.reason) == (143, "stopped")
    assert next_result.reason == "completed"
    assert unconfined.reason == "completed"


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_job_is_stopped_by_force_and_the_server_goes_on(
    confining: RecordingClient, two_directories: tuple[Path, Path]
) -> None:
    first = two_directories[0]
    key = job_key(390)
    running = asyncio.ensure_future(run_in(confining, first, 390, "block", seconds=300))
    pids = await read_pids(first, key)

    answered = await confining.proxy.StopJob(
        PythonServerStopJobRequest(jobKey=key, forceStop=True)
    )
    killed, _ = await running
    next_result, _ = await run_in(confining, first, 391, "sleep", seconds=0.2)

    assert answered is True
    assert (killed.exitCode, killed.reason) == (143, "killed")
    assert await gone(pids["worker"], 10)
    assert await gone(pids["child"], 10)
    assert next_result.reason == "completed"


on_linux_only = pytest.mark.skipif(not on_linux, reason="peers are told apart on Linux")
REFUSED = "Refused a connection from process"
INSIDE = "it runs inside this server"
CLOSED_BY_THE_SERVER = ("ConnectionError", "ConnectionResetError")


def refusals(supervisor: SupervisorProcess, reason: str = "") -> int:
    return sum(
        1
        for line in supervisor.output().splitlines()
        if REFUSED in line and line.endswith(reason)
    )


async def let_the_refusal_log_interval_pass() -> None:
    await asyncio.sleep(_LOG_INTERVAL_SECONDS)


def refused_process_line(pid: int, reason: str) -> "re.Pattern[str]":
    return re.compile(
        rf"{REFUSED} {pid}( \(\d+ refusals since the last line were not logged\))?: "
        rf"{re.escape(reason)}$",
        re.MULTILINE,
    )


@on_linux_only
@pytest.mark.timeout(120)
async def test_a_job_cannot_use_the_supervisors_pipe(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    await let_the_refusal_log_interval_pass()
    result, outputs = await run_in(
        client,
        folder("own"),
        801,
        "ipc",
        None,
        name=supervisor.pipe_name,
        method="GetServerInfo",
    )

    assert result.reason == "completed"
    assert outputs["reachable"] == "connected"
    assert outputs["outcome"] in CLOSED_BY_THE_SERVER
    await until(
        lambda: bool(
            refused_process_line(outputs["pid"], INSIDE).search(supervisor.output())
        ),
        15,
        "the supervisor did not log the refusal",
    )
    after, _ = await run_in(client, folder("own"), 802, "sleep", None, seconds=0.1)
    assert after.reason == "completed"


@on_linux_only
@pytest.mark.timeout(120)
async def test_a_process_a_job_detached_cannot_use_the_supervisors_pipe_and_leaves_no_zombie(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    await let_the_refusal_log_interval_pass()
    before = refusals(supervisor, INSIDE)

    result, outputs = await run_in(
        client,
        folder("detached"),
        803,
        "ipc_detached",
        None,
        name=supervisor.pipe_name,
        method="GetServerInfo",
    )

    assert result.reason == "completed"
    assert outputs["parent"] == supervisor.process.pid
    assert outputs["outcome"] != "answered"
    await until(
        lambda: refusals(supervisor, INSIDE) > before,
        15,
        "the supervisor did not log the refusal of the detached process",
    )
    child = Path("/proc") / str(outputs["pid"])
    await until(lambda: not child.exists(), 15, "the adopted child was never reaped")
    await until(
        lambda: not zombie_children_of(supervisor.process.pid),
        15,
        "the supervisor kept a zombie child",
    )
    after, _ = await run_in(client, folder("detached"), 804, "sleep", None, seconds=0.1)
    assert after.reason == "completed"


@on_linux_only
@pytest.mark.timeout(120)
async def test_a_socket_kept_by_a_child_of_an_ended_process_is_not_served(
    supervisor: SupervisorProcess, client: RecordingClient, folder: Folders
) -> None:
    socket_path = Path(os.environ.get("TMPDIR") or "/tmp") / (
        f"CoreFxPipe_{supervisor.pipe_name}"
    )

    result, outputs = await run_in(
        client, folder("kept"), 808, "ipc_kept", None, path=str(socket_path)
    )

    assert result.reason == "completed"
    assert outputs["outcome"] == "closed"
    after, _ = await run_in(client, folder("kept"), 809, "sleep", None, seconds=0.1)
    assert after.reason == "completed"


@on_linux_only
@pytest.mark.timeout(180)
async def test_a_job_cannot_use_the_pipe_of_another_workers_job(
    folder: Folders,
) -> None:
    first, second, third = job_key(805), job_key(806), job_key(807)
    with running_supervisor(
        max_jobs=2, spares=2, env={"UIPATH_SERVER_WORKER_MODEL": "spawn"}
    ) as own:
        async with RecordingClient(own.pipe_name) as connected:
            holder = asyncio.ensure_future(
                connected.proxy.RunJob(run_request(folder(first), first, "own_pipe"))
            )
            pipe_file = folder(first) / f"pipe-{first}.txt"
            await until(pipe_file.exists, 60, "the first job never named its pipe")
            worker_pipe = pipe_file.read_text()

            result, outputs = await run_in(
                connected,
                folder(second),
                806,
                "ipc",
                None,
                name=worker_pipe,
                method="Register",
            )
            assert result.reason == "completed"
            assert outputs["reachable"] == "connected"
            assert outputs["outcome"] in CLOSED_BY_THE_SERVER

            release_job(folder(first), first)
            # The holder's result travels over the pipe the other job was refused on.
            assert (await holder).reason == "completed"
            after = await connected.proxy.RunJob(
                run_request(folder(third), third, "sleep", seconds=0.1)
            )
            assert after.reason == "completed"


def worker_exit_codes(output: str) -> list[str]:
    return re.findall(r"Worker \S+ \(pid \d+\) exited with code (\d+)", output)


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_worker_retires_cleanly_even_with_reuse_enabled(
    folder: Folders,
) -> None:
    env = {**FORK_ENV, "UIPATH_SERVER_WORKER_REUSE_LIMIT": "5"}
    with running_supervisor(max_jobs=1, spares=0, env=env) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
            if info.workerModel != "fork":
                pytest.skip("the fork template is not safe to use here")
            result, first = await run_in(client, folder("job"), 395, "env")
            assert result.reason == "completed"
            await until(lambda: bool(worker_exit_codes(own.output())), 30)
            assert worker_exit_codes(own.output()) == ["0"]
            next_result, second = await run_in(
                client, folder("next"), 397, "env", job=None
            )
        output = own.output()
    assert next_result.reason == "completed"
    assert first["pid"] != second["pid"]
    assert "Traceback" not in output
    assert "Unable to clean up" not in output


@needs_landlock
@pytest.mark.timeout(120)
async def test_a_confined_worker_whose_template_is_gone_shuts_down_cleanly(
    folder: Folders,
) -> None:
    key = job_key(396)
    with running_supervisor(max_jobs=2, spares=1, env=FORK_ENV) as own:
        async with RecordingClient(own.pipe_name) as client:
            info = await client.proxy.GetServerInfo()
            if info.workerModel != "fork":
                pytest.skip("the fork template is not safe to use here")
            running = asyncio.ensure_future(run_in(client, folder("job"), 396, "gate"))
            await until(started(client, key), 30)
            (template,) = template_pids(own)
            end_process(template)
            await until(lambda: not pid_alive(template), 30)
            release_job(folder("job"), key)
            result, outputs = await running
        await until(lambda: not worker_pids_of(own.process.pid), 30)
        await asyncio.sleep(2)
        output = own.output()
    assert result.reason == "completed"
    assert outputs["pid"] > 0
    assert "Traceback" not in output
    assert "Unable to clean up" not in output
