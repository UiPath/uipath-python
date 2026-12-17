import contextlib
import dataclasses
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import call, patch

import pytest
from click.testing import CliRunner

from tests.cli.utils.supervisor import (
    THREAD_MODULE,
    fake_distribution,
    names_returning,
    python_path_with,
    write_module,
)
from uipath._cli import cli_server
from uipath._cli._supervisor import _preload_check
from uipath._cli._supervisor._preload_check import (
    ModuleFinding,
    PreloadCheckError,
    PreloadReport,
    _problems,
    check_preload,
    format_report,
)
from uipath._cli._supervisor._process_tree import server_command
from uipath._cli._supervisor._template import (
    NOT_FORK_SAFE_ENV,
    NOT_FORK_SAFE_GROUP,
    fork_blockers,
    template_environment,
)

linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="workers are forked on Linux only"
)

SOCKET_MODULE = """
import socket

_held = socket.socket()
"""


def run_check(
    tmp_path: Path, env: dict[str, str] | None = None, *args: str
) -> subprocess.CompletedProcess[str]:
    command, tree_env = server_command("--check-preload", *args)
    process_env = dict(tree_env if tree_env is not None else os.environ)
    process_env.update(env or {})
    return subprocess.run(
        command,
        env=process_env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=300,
    )


def run_json(
    tmp_path: Path, env: dict[str, str] | None = None
) -> tuple[int, dict[str, Any], str]:
    done = run_check(tmp_path, env, "--json")
    return done.returncode, json.loads(done.stdout), done.stderr


def run_json_with_a_socket_as_stderr(
    tmp_path: Path, env: dict[str, str] | None = None
) -> tuple[int, dict[str, Any]]:
    command, tree_env = server_command("--check-preload", "--json")
    process_env = dict(tree_env if tree_env is not None else os.environ)
    process_env.update(env or {})
    ours, theirs = socket.socketpair()
    try:
        done = subprocess.run(
            command,
            env=process_env,
            cwd=tmp_path,
            stdout=subprocess.PIPE,
            stderr=theirs.fileno(),
            text=True,
            timeout=300,
        )
    finally:
        ours.close()
        theirs.close()
    return done.returncode, json.loads(done.stdout)


def module_directory(tmp_path: Path, **modules: str) -> Path:
    directory = tmp_path / "mods"
    directory.mkdir()
    for name, source in modules.items():
        write_module(directory, name, source)
    return directory


def preload(directory: Path, *names: str) -> None:
    fake_distribution(directory, "uipath.preload", "pc_loader", names_returning(*names))


def finding_of(report: dict[str, Any], module: str) -> dict[str, Any]:
    return next(item for item in report["modules"] if item["module"] == module)


def clean_report() -> PreloadReport:
    return PreloadReport(
        supported=True,
        fork_safe=True,
        threads=1,
        sockets=0,
        children=0,
        excluded_loaded=[],
        fork_ok=True,
        modules=[],
        problems=[],
    )


def finding(module: str, **fields: Any) -> ModuleFinding:
    values: dict[str, Any] = {
        "module": module,
        "imported": True,
        "error": None,
        "seconds": 0.25,
        "threads_added": 0,
        "sockets_added": 0,
        "children_added": 0,
        "megabytes_added": 0.0,
        "sources": [],
    }
    values.update(fields)
    return ModuleFinding(**values)


@linux_only
@pytest.mark.timeout(300)
def test_the_default_preload_is_fork_safe(tmp_path: Path) -> None:
    code, report, _ = run_json(tmp_path)

    assert code == 0
    assert report["supported"] is True
    assert report["fork_safe"] is True
    assert report["fork_ok"] is True
    assert (report["threads"], report["sockets"]) == (1, 0)
    assert report["problems"] == []
    names = [item["module"] for item in report["modules"]]
    assert names[:3] == [
        "(runtime factories)",
        "(fork exclusion providers)",
        "(preload providers)",
    ]
    assert names[-1] == "(worker modules)"
    assert "httpx" in names


@linux_only
@pytest.mark.timeout(300)
def test_the_default_preload_is_fork_safe_when_the_callers_stderr_is_a_socket(
    tmp_path: Path,
) -> None:
    code, report = run_json_with_a_socket_as_stderr(tmp_path)

    assert code == 0
    assert report["fork_safe"] is True
    assert (report["threads"], report["sockets"]) == (1, 0)
    assert report["problems"] == []


@linux_only
@pytest.mark.timeout(300)
def test_a_preload_module_that_opens_a_socket_is_named_when_the_callers_stderr_is_a_socket(
    tmp_path: Path,
) -> None:
    directory = module_directory(tmp_path, pc_socket_module=SOCKET_MODULE)
    preload(directory, "pc_socket_module")

    code, report = run_json_with_a_socket_as_stderr(
        tmp_path, {"PYTHONPATH": python_path_with(directory)}
    )

    assert code == 1
    assert report["fork_safe"] is False
    assert report["sockets"] == 1
    assert finding_of(report, "pc_socket_module")["sockets_added"] == 1
    assert any("pc_socket_module" in problem for problem in report["problems"])


@linux_only
@pytest.mark.timeout(300)
@pytest.mark.parametrize(
    ("group", "stage", "source", "added"),
    [
        ("uipath.runtime.factories", "(runtime factories)", THREAD_MODULE, "threads"),
        (NOT_FORK_SAFE_GROUP, "(fork exclusion providers)", SOCKET_MODULE, "sockets"),
        ("uipath.preload", "(preload providers)", THREAD_MODULE, "threads"),
    ],
)
def test_events_during_discovery_name_the_stage_and_source(
    tmp_path: Path, group: str, stage: str, source: str, added: str
) -> None:
    directory = module_directory(tmp_path)
    fake_distribution(directory, group, "pc_startup", source + names_returning())

    code, report, _ = run_json(tmp_path, {"PYTHONPATH": python_path_with(directory)})

    assert code == 1
    assert report["fork_ok"] is None
    assert any(stage in problem for problem in report["problems"])
    finding = finding_of(report, stage)
    assert finding[f"{added}_added"] == 1
    assert any("pc_startup.py:" in location for location in finding["sources"])


@linux_only
@pytest.mark.timeout(300)
def test_preload_that_changes_sigchld_blocks_the_trial_fork(tmp_path: Path) -> None:
    directory = module_directory(
        tmp_path,
        pc_sigchld="import signal\nsignal.signal(signal.SIGCHLD, signal.SIG_IGN)\n",
    )
    preload(directory, "pc_sigchld")
    code, report, _ = run_json(tmp_path, {"PYTHONPATH": python_path_with(directory)})

    assert code == 1
    assert report["fork_safe"] is False
    assert report["fork_ok"] is None
    assert any(
        "SIGCHLD" in problem and "pc_sigchld" in problem
        for problem in report["problems"]
    )


@linux_only
@pytest.mark.timeout(60)
def test_a_non_daemon_thread_cannot_hide_the_completed_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = THREAD_MODULE.replace("daemon=True", "daemon=False")
    directory = module_directory(tmp_path, pc_non_daemon=source)
    preload(directory, "pc_non_daemon")
    monkeypatch.setenv("PYTHONPATH", python_path_with(directory))
    monkeypatch.chdir(tmp_path)

    report = check_preload(timeout=20)

    assert report.fork_safe is False
    assert report.fork_ok is None
    assert any("pc_non_daemon" in problem for problem in report.problems)


@linux_only
@pytest.mark.timeout(120)
def test_preload_uses_the_runtime_label_resolved_by_the_supervisor(
    tmp_path: Path,
) -> None:
    directory = module_directory(
        tmp_path,
        pc_version=(
            "import os\n"
            "if os.environ['UIPATH_SERVER_RUNTIME_VERSION'] != 'runtime-from-cli':\n"
            "    raise RuntimeError('wrong runtime label')\n"
        ),
    )
    preload(directory, "pc_version")
    (tmp_path / ".env").write_text("UIPATH_SERVER_RUNTIME_VERSION=from-dotenv\n")

    done = run_check(
        tmp_path,
        {
            "PYTHONPATH": python_path_with(directory),
            "UIPATH_SERVER_WORKER_ENV_UIPATH_SERVER_RUNTIME_VERSION": "worker",
        },
        "--runtime-version",
        "runtime-from-cli",
        "--json",
    )

    assert done.returncode == 0, done.stderr
    assert finding_of(json.loads(done.stdout), "pc_version")["imported"] is True


@linux_only
@pytest.mark.timeout(300)
def test_a_preload_module_that_starts_a_thread_fails_the_check_and_is_named(
    tmp_path: Path,
) -> None:
    directory = module_directory(tmp_path, pc_thread_module=THREAD_MODULE)
    preload(directory, "pc_thread_module")

    code, report, _ = run_json(tmp_path, {"PYTHONPATH": python_path_with(directory)})

    found = finding_of(report, "pc_thread_module")
    assert code == 1
    assert report["fork_safe"] is False
    assert report["threads"] == 2
    assert report["fork_ok"] is None
    assert found["threads_added"] == 1
    assert any("pc_thread_module.py" in source for source in found["sources"])
    assert all(source.endswith(" (thread)") for source in found["sources"])
    assert any("pc_thread_module" in problem for problem in report["problems"])


@linux_only
@pytest.mark.timeout(300)
def test_a_preload_module_that_opens_a_socket_fails_the_check_and_is_named(
    tmp_path: Path,
) -> None:
    directory = module_directory(tmp_path, pc_socket_module=SOCKET_MODULE)
    preload(directory, "pc_socket_module")

    code, report, _ = run_json(tmp_path, {"PYTHONPATH": python_path_with(directory)})

    found = finding_of(report, "pc_socket_module")
    assert code == 1
    assert report["fork_ok"] is None
    assert report["sockets"] == 1
    assert found["sockets_added"] == 1
    assert any(
        "pc_socket_module.py" in source and source.endswith(" (socket)")
        for source in found["sources"]
    )
    assert any("pc_socket_module" in problem for problem in report["problems"])


@linux_only
@pytest.mark.timeout(300)
def test_an_excluded_module_that_another_preload_module_imports_fails_the_check(
    tmp_path: Path,
) -> None:
    directory = module_directory(
        tmp_path, pc_excluded_dep="", pc_includes_excluded="import pc_excluded_dep\n"
    )
    preload(directory, "pc_includes_excluded")

    code, report, _ = run_json(
        tmp_path,
        {
            "PYTHONPATH": python_path_with(directory),
            NOT_FORK_SAFE_ENV: "pc_excluded_dep,pc_never_loaded",
        },
    )

    assert code == 1
    assert report["excluded_loaded"] == ["pc_excluded_dep"]
    assert report["fork_ok"] is None
    assert len(report["problems"]) == 1
    assert any("pc_excluded_dep" in problem for problem in report["problems"])


@linux_only
@pytest.mark.timeout(300)
@pytest.mark.parametrize("group", ["uipath.preload", NOT_FORK_SAFE_GROUP])
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "raise ImportError('provider dependency missing')",
            "provider dependency missing",
        ),
        (
            "def names():\n    raise RuntimeError('provider list unavailable')\n",
            "provider list unavailable",
        ),
        ("def names():\n    return 'os'\n", "collection of module names"),
        (names_returning("ok", " "), "nonempty module name"),
    ],
)
def test_a_failed_provider_prevents_a_verdict(
    tmp_path: Path, group: str, source: str, expected: str
) -> None:
    directory = module_directory(tmp_path)
    fake_distribution(directory, group, "pc_provider", source)

    done = run_check(tmp_path, {"PYTHONPATH": python_path_with(directory)}, "--json")

    assert done.returncode == 2
    assert done.stdout == ""
    message = next(
        line for line in done.stderr.splitlines() if line.startswith("Error:")
    )
    assert f"{group} provider pc_provider failed" in message
    assert expected in message


@linux_only
@pytest.mark.timeout(300)
def test_a_blocked_template_does_not_attempt_a_fork(tmp_path: Path) -> None:
    source = (
        SOCKET_MODULE
        + """
import os
os.register_at_fork(before=lambda: os._exit(42))
"""
    )
    directory = module_directory(tmp_path, pc_blocked=source)
    preload(directory, "pc_blocked")

    code, report, _ = run_json(tmp_path, {"PYTHONPATH": python_path_with(directory)})

    assert code == 1
    assert report["fork_safe"] is False
    assert report["fork_ok"] is None
    assert len(report["problems"]) == 1
    assert "pc_blocked" in report["problems"][0]


def test_a_timed_out_trial_fork_is_stopped_and_reaped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sys.platform != "linux":
        pytest.skip("workers are forked on Linux only")
    monkeypatch.setattr(_preload_check, "FORK_WAIT_SECONDS", 0.0)
    with patch.object(_preload_check, "os") as system:
        system.fork.return_value = 123
        system.waitpid.side_effect = [(0, 0), (123, signal.SIGKILL)]

        assert _preload_check._trial_succeeded(1234) is False

        system.kill.assert_called_once_with(123, signal.SIGKILL)
        assert system.waitpid.call_args_list == [
            call(123, system.WNOHANG),
            call(123, 0),
        ]


@linux_only
@pytest.mark.timeout(300)
@pytest.mark.parametrize("exit_code", [0, 3])
def test_an_unsuccessful_trial_fork_fails_an_otherwise_clean_check(
    tmp_path: Path,
    exit_code: int,
) -> None:
    directory = module_directory(
        tmp_path,
        pc_bad_fork=f"import os\nos.register_at_fork(after_in_child=lambda: os._exit({exit_code}))",
    )
    preload(directory, "pc_bad_fork")

    code, report, _ = run_json(tmp_path, {"PYTHONPATH": python_path_with(directory)})

    assert code == 1
    assert report["fork_safe"] is False
    assert report["fork_ok"] is False
    assert len(report["problems"]) == 1
    assert "did not exit cleanly" in report["problems"][0]


@linux_only
@pytest.mark.timeout(300)
def test_a_module_that_cannot_be_imported_is_reported_and_does_not_fail_the_check(
    tmp_path: Path,
) -> None:
    directory = module_directory(
        tmp_path, pc_broken_module="raise ImportError('pc dependency is missing')"
    )
    preload(directory, "pc_broken_module", "pc_not_installed_module")

    code, report, _ = run_json(tmp_path, {"PYTHONPATH": python_path_with(directory)})

    broken = finding_of(report, "pc_broken_module")
    missing = finding_of(report, "pc_not_installed_module")
    assert code == 0
    assert report["fork_safe"] is True
    assert broken["imported"] is False
    assert "pc dependency is missing" in broken["error"]
    assert missing["imported"] is False
    assert missing["error"] == "not installed"


@linux_only
@pytest.mark.timeout(30)
def test_trial_watchdog_allows_time_to_reap_a_timed_out_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_preload_check, "FORK_WAIT_SECONDS", 0.1)
    # The probe timed out the trial. Its end signal follows child cleanup.
    script = (
        "import os, sys, time\n"
        "stage = int(sys.argv[1])\n"
        "os.write(stage, b'B')\n"
        "time.sleep(0.35)\n"
        "os.write(stage, b'E')\n"
    )
    with (tmp_path / "report").open("wb") as report:
        status = _preload_check._run_probe(
            [sys.executable, "-c", script], dict(os.environ), report.fileno(), 10
        )
    assert status == 0


@linux_only
@pytest.mark.timeout(60)
@pytest.mark.parametrize("hook", ["before", "after_in_parent"])
def test_trial_deadline_covers_parent_fork_hooks(
    hook: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = module_directory(
        tmp_path,
        pc_slow_hook=(
            f"import os, time\nos.register_at_fork({hook}=lambda: time.sleep(15))\n"
        ),
    )
    preload(directory, "pc_slow_hook")
    monkeypatch.setenv("PYTHONPATH", python_path_with(directory))
    monkeypatch.setattr(_preload_check, "FORK_WAIT_SECONDS", 0.5)

    with pytest.raises(
        PreloadCheckError, match="trial fork did not finish within 2.5 seconds"
    ):
        check_preload(timeout=20)


@linux_only
@pytest.mark.timeout(60)
def test_probe_captures_utf8_with_a_worker_only_ascii_setting(tmp_path: Path) -> None:
    directory = module_directory(
        tmp_path,
        pc_print=(
            "import os\n"
            "assert os.environ['PYTHONIOENCODING'] == 'ascii:strict'\n"
            "print(chr(8364))\n"
        ),
    )
    preload(directory, "pc_print")
    done = run_check(
        tmp_path,
        {
            "PYTHONPATH": python_path_with(directory),
            "UIPATH_SERVER_WORKER_ENV_PYTHONIOENCODING": "ascii:strict",
        },
        "--json",
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["fork_ok"] is True
    assert chr(8364) in done.stderr


@linux_only
@pytest.mark.timeout(300)
def test_a_worker_only_variable_is_part_of_the_environment_that_is_checked(
    tmp_path: Path,
) -> None:
    directory = module_directory(tmp_path, sitecustomize=THREAD_MODULE)

    code, report, _ = run_json(
        tmp_path, {"UIPATH_SERVER_WORKER_ENV_PYTHONPATH": str(directory)}
    )

    assert code == 1
    assert report["fork_safe"] is False
    assert report["threads"] == 2


@linux_only
@pytest.mark.timeout(300)
@pytest.mark.parametrize("status", [0, 7])
def test_check_requires_a_report_even_if_the_child_exits_cleanly(
    tmp_path: Path, status: int
) -> None:
    directory = module_directory(tmp_path, pc_exit=f"import os\nos._exit({status})")
    preload(directory, "pc_exit")

    done = run_check(tmp_path, {"PYTHONPATH": python_path_with(directory)}, "--json")

    assert done.returncode == 2
    assert done.stdout == ""
    expected = "no readable report" if status == 0 else "exited with code 7"
    assert expected in done.stderr


@linux_only
@pytest.mark.timeout(300)
def test_a_preload_module_that_raises_ends_the_check_without_a_report(
    tmp_path: Path,
) -> None:
    directory = module_directory(tmp_path, pc_raising_module="raise RuntimeError('x')")
    preload(directory, "pc_raising_module")

    done = run_check(tmp_path, {"PYTHONPATH": python_path_with(directory)}, "--json")

    assert done.returncode == 2
    assert done.stdout == ""
    message = next(
        line for line in done.stderr.splitlines() if line.startswith("Error:")
    )
    assert "pc_raising_module" in message
    assert "RuntimeError" in message


@linux_only
@pytest.mark.timeout(300)
def test_what_the_child_prints_reaches_the_callers_stderr(tmp_path: Path) -> None:
    directory = module_directory(tmp_path, pc_raising_module="raise RuntimeError('x')")
    preload(directory, "pc_raising_module")

    done = run_check(tmp_path, {"PYTHONPATH": python_path_with(directory)}, "--json")

    assert "Traceback" in done.stderr
    assert "RuntimeError: x" in done.stderr


SIGKILL = 9
LEFTOVER_LIFE_SECONDS = 200
LEFTOVER_BOUND_SECONDS = 100


@linux_only
@pytest.mark.timeout(400)
def test_a_process_a_preload_module_leaves_behind_does_not_delay_the_report(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "leftover.pid"
    source = (
        "import subprocess\n"
        f"_left = subprocess.Popen(['sleep', '{LEFTOVER_LIFE_SECONDS}'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(_left.pid))\n"
    )
    directory = module_directory(tmp_path, pc_leftover_module=source)
    preload(directory, "pc_leftover_module")

    started = time.monotonic()
    try:
        code, report, _ = run_json(
            tmp_path, {"PYTHONPATH": python_path_with(directory)}
        )
        elapsed = time.monotonic() - started
    finally:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), SIGKILL)

    assert report["children"] >= 1
    assert finding_of(report, "pc_leftover_module")["children_added"] >= 1
    assert code == 0
    assert elapsed < LEFTOVER_BOUND_SECONDS


@linux_only
@pytest.mark.timeout(45)
def test_probe_returns_without_joining_a_multiprocessing_helper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid_file = tmp_path / "helper.pid"
    source = (
        "import multiprocessing, time\n"
        "from pathlib import Path\n"
        "process = multiprocessing.get_context('fork').Process(target=time.sleep, args=(60,))\n"
        "process.start()\n"
        f"Path({str(pid_file)!r}).write_text(str(process.pid))\n"
    )
    directory = module_directory(tmp_path, pc_mp_helper=source)
    preload(directory, "pc_mp_helper")
    monkeypatch.setenv("PYTHONPATH", python_path_with(directory))
    try:
        report = check_preload(timeout=15)
        assert report.fork_safe is True
        assert report.children >= 1
        os.kill(int(pid_file.read_text()), 0)
    finally:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), SIGKILL)


@linux_only
@pytest.mark.timeout(45)
def test_helper_can_finish_writing_after_the_cli_returns(tmp_path: Path) -> None:
    release = tmp_path / "release"
    result = tmp_path / "result"
    helper = f"""
import os, time
from pathlib import Path
for _ in range(3000):
    if Path({str(release)!r}).exists():
        break
    time.sleep(0.01)
try:
    os.write(1, b'late stdout')
    os.write(2, b'late stderr')
except BrokenPipeError:
    message = 'broken'
else:
    message = 'ok'
path = Path({str(result)!r})
path.with_suffix(".tmp").write_text(message)
path.with_suffix(".tmp").replace(path)
"""
    source = (
        "import subprocess, sys\n"
        f"helper = subprocess.Popen([sys.executable, '-c', {helper!r}])\n"
    )
    directory = module_directory(tmp_path, pc_late_writer=source)
    preload(directory, "pc_late_writer")
    try:
        code, report, _ = run_json(
            tmp_path, {"PYTHONPATH": python_path_with(directory)}
        )
    finally:
        release.touch()
    assert code == 0
    assert report["children"] >= 1
    deadline = time.monotonic() + 5
    while not result.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert result.read_text() == "ok"


@linux_only
@pytest.mark.timeout(15)
def test_inherited_output_drain_ends_even_when_a_helper_keeps_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sys.platform != "linux":
        pytest.skip("Linux pipe polling")
    import select

    monkeypatch.setattr(_preload_check, "_HELPER_DRAIN_SECONDS", 1)
    reader, writer = os.pipe()
    with os.fdopen(writer, "wb", buffering=0):
        with os.fdopen(reader, "rb", buffering=0):
            _preload_check._drain_inherited_output(reader)
        os.write(writer, b"still open")
        poller = select.poll()
        poller.register(writer, select.POLLERR)
        assert poller.poll(5000)


@linux_only
def test_capped_output_without_a_live_writer_needs_no_drain() -> None:
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb", buffering=0):
        with os.fdopen(writer, "wb", buffering=0):
            os.write(writer, b"unread")
        with patch("subprocess.Popen") as launch:
            _preload_check._drain_inherited_output(reader)
        launch.assert_not_called()


@linux_only
@pytest.mark.timeout(300)
def test_what_the_child_printed_is_forwarded_when_the_check_times_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = "import sys, time\nsys.stderr.write('printed-before-the-hang\\n')\nsys.stderr.flush()\ntime.sleep(60)\n"
    directory = module_directory(tmp_path, pc_hanging_module=source)
    preload(directory, "pc_hanging_module")
    monkeypatch.setenv("PYTHONPATH", python_path_with(directory))

    with pytest.raises(PreloadCheckError):
        check_preload(timeout=20)

    assert "printed-before-the-hang" in capsys.readouterr().err


@linux_only
@pytest.mark.timeout(300)
def test_the_check_reports_a_timeout_as_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = module_directory(tmp_path, pc_slow_module="import time\ntime.sleep(60)")
    preload(directory, "pc_slow_module")
    monkeypatch.setenv("PYTHONPATH", python_path_with(directory))

    with pytest.raises(PreloadCheckError) as error:
        check_preload(timeout=5)

    assert "did not finish within 5 seconds" in str(error.value)


def test_nothing_is_checked_and_no_process_is_started_where_workers_are_not_forked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def started(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a process was started")

    monkeypatch.setattr(_preload_check, "_supported", lambda: False)
    monkeypatch.setattr(subprocess, "Popen", started)

    report = check_preload()

    assert report.supported is False
    assert report.fork_safe is None
    assert report.modules == []
    assert "only forked on Linux" in format_report(report)
    assert "nothing was checked" in format_report(report)


@pytest.mark.skipif(sys.platform == "linux", reason="checked on Linux elsewhere")
def test_the_command_exits_0_and_says_nothing_was_checked_off_linux(
    tmp_path: Path,
) -> None:
    text = run_check(tmp_path)
    as_json = run_json(tmp_path)

    assert text.returncode == 0
    assert "nothing was checked" in text.stdout
    assert as_json[0] == 0
    assert as_json[1]["supported"] is False
    assert as_json[1]["fork_safe"] is None


@pytest.mark.parametrize(
    "arguments",
    [
        ["--supervisor"],
        ["--worker"],
        ["--fork-template"],
        ["--max-jobs", "2"],
        ["--spares", "0"],
        ["--control-fd", "0"],
        ["--output-socket", "pc-output.sock"],
        ["--parent-pid", "1234"],
        ["--ipc-pipe", "pc-pipe"],
        ["--client-socket", "pc.sock"],
        ["--server-socket", "pc.sock"],
        ["--port", "1234"],
        ["--tcp"],
    ],
)
def test_the_check_cannot_be_combined_with_the_options_that_start_a_server(
    arguments: list[str],
) -> None:
    result = CliRunner().invoke(cli_server.server, ["--check-preload", *arguments])

    assert result.exit_code == 2
    assert f"--check-preload cannot be combined with {arguments[0]}" in result.output


def test_json_needs_the_check() -> None:
    result = CliRunner().invoke(cli_server.server, ["--json"])

    assert result.exit_code == 2
    assert "--json needs --check-preload" in result.output


def test_the_command_exits_with_1_when_the_preload_is_not_fork_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = clean_report()
    report.fork_safe = False
    report.problems = ["the fork template holds 2 threads"]
    monkeypatch.setattr(_preload_check, "check_preload", lambda: report)

    result = CliRunner().invoke(cli_server.server, ["--check-preload"])

    assert result.exit_code == 1
    assert "Fork safe: no" in result.output


def test_the_command_exits_with_2_and_the_reason_when_there_is_no_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse() -> PreloadReport:
        raise PreloadCheckError("the child failed")

    monkeypatch.setattr(_preload_check, "check_preload", refuse)

    result = CliRunner().invoke(cli_server.server, ["--check-preload", "--json"])

    assert result.exit_code == 2
    assert "the child failed" in result.output


@pytest.mark.parametrize("target", ["tempfile.TemporaryFile", "subprocess.Popen"])
def test_parent_setup_failure_exits_with_no_verdict(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setattr(_preload_check, "_supported", lambda: True)
    with patch(target, side_effect=OSError("cannot start probe")):
        result = CliRunner().invoke(cli_server.server, ["--check-preload", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "cannot start probe" in result.stderr


@linux_only
@pytest.mark.timeout(60)
def test_diagnostics_above_the_cap_are_drained_without_a_growing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = (
        "import os, stat, sys\n"
        "assert stat.S_ISFIFO(os.fstat(1).st_mode)\n"
        "sys.stdout.write('a' * (2 * 1024 * 1024))\n"
        "sys.stdout.flush()\n"
    )
    directory = module_directory(tmp_path, pc_noisy=source)
    preload(directory, "pc_noisy")
    monkeypatch.setenv("PYTHONPATH", python_path_with(directory))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_preload_check, "_MAX_DIAGNOSTIC_BYTES", 128)

    report = check_preload(timeout=30)

    assert report.fork_safe is True
    assert capsys.readouterr().err == "a" * 128 + "\n[preload diagnostics truncated]\n"


def test_diagnostic_limit_includes_a_truncation_notice(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_preload_check, "_MAX_DIAGNOSTIC_BYTES", 4)
    _preload_check._forward(bytearray(b"12345"))
    assert capsys.readouterr().err == "1234\n[preload diagnostics truncated]\n"


def test_report_survives_short_writes(tmp_path: Path) -> None:
    payload = {"failure": "a preload failed in caffè"}
    with (tmp_path / "report").open("w+b") as output:
        with patch.object(_preload_check, "os", wraps=os) as system:
            system.write.side_effect = lambda fd, data: os.write(fd, data[:3])
            _preload_check._write_report(output.fileno(), payload)
        output.seek(0)
        assert json.load(output) == payload


def test_stalled_report_write_fails_and_closes_the_descriptor() -> None:
    with (
        patch.object(_preload_check, "_measure", return_value=clean_report()),
        patch.object(_preload_check, "os") as system,
    ):
        system.write.return_value = 0
        with pytest.raises(OSError, match="no progress writing the preload report"):
            _preload_check.main(report_fd=10, stage_fd=11)
        system.close.assert_called_once_with(10)


def test_probe_inherits_the_template_interpreter_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_preload_check, "_supported", lambda: True)
    monkeypatch.setattr(_preload_check, "interpreter_options", lambda: ["-W", "error"])
    with patch("subprocess.Popen", side_effect=OSError("mock launch")) as run:
        with pytest.raises(PreloadCheckError):
            check_preload()
    assert run.call_args.args[0][:4] == [sys.executable, "-W", "error", "-c"]


@pytest.mark.parametrize(
    "payload",
    [
        b"null",
        b"[]",
        b'"text"',
        b"false",
        b"1",
        *(
            json.dumps({**dataclasses.asdict(clean_report()), **fields}).encode()
            for fields in (
                {"fork_safe": "false"},
                {"fork_safe": 1},
                {"supported": False},
                {"fork_ok": False},
                {"modules": [123]},
                {"problems": ["unsafe"]},
            )
        ),
    ],
)
def test_malformed_report_exits_with_no_verdict(
    monkeypatch: pytest.MonkeyPatch, payload: bytes
) -> None:
    def write_report(
        command: list[str], env: dict[str, str], fd: int, timeout: float
    ) -> int:
        os.write(fd, payload)
        return 0

    monkeypatch.setattr(_preload_check, "_supported", lambda: True)
    monkeypatch.setattr(_preload_check, "_run_probe", write_report)

    result = CliRunner().invoke(cli_server.server, ["--check-preload", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "no readable report" in result.stderr


def test_json_prints_no_fork_safety_where_nothing_is_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_preload_check, "_supported", lambda: False)

    result = CliRunner().invoke(cli_server.server, ["--check-preload", "--json"])

    parsed = json.loads(result.stdout)
    assert result.exit_code == 0
    assert parsed["supported"] is False
    assert parsed["fork_safe"] is None


def test_json_prints_the_report_as_one_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = clean_report()
    report.modules = [finding("httpx", threads_added=0)]
    monkeypatch.setattr(_preload_check, "check_preload", lambda: report)

    result = CliRunner().invoke(cli_server.server, ["--check-preload", "--json"])

    assert result.exit_code == 0
    parsed = json.loads(result.stdout)
    assert parsed["fork_safe"] is True
    assert parsed["modules"][0]["module"] == "httpx"


def test_audit_sources_are_deduplicated_per_module_and_import_site() -> None:
    recorder = _preload_check._Recorder()
    recorder("socket.__new__", ())
    assert recorder.sources == {}
    for module in ("first", "second"):
        recorder.current = module
        recorder("unrelated", ())
        for _ in range(2):
            recorder("socket.__new__", ())

    assert set(recorder.sources) == {"first", "second"}
    assert recorder.sources["first"] == recorder.sources["second"]
    (source,) = recorder.sources["first"]
    assert "test_supervisor_preload_check.py:" in source
    assert source.endswith(" (socket)")


def test_text_report_includes_resource_growth_and_optional_import_failures() -> None:
    report = clean_report()
    report.modules = [
        finding("busy", sockets_added=2, children_added=3, megabytes_added=1.25),
        finding("optional", imported=False, error="not installed"),
    ]

    lines = format_report(report).splitlines()

    assert "+2 sockets" in lines[0]
    assert "+3 child processes" in lines[0]
    assert "+1.2 MB" in lines[0]
    assert "optional" in lines[1] and "not imported: not installed" in lines[1]


def test_the_report_shows_a_module_that_added_a_thread_with_its_source() -> None:
    report = clean_report()
    report.fork_safe = False
    report.threads = 2
    report.modules = [
        finding(
            "pc_thread_module",
            threads_added=1,
            sources=["/mods/pc_thread_module.py:5 (_thread.start_new_thread)"],
        ),
    ]
    report.problems = ["the fork template holds 2 threads and 0 open sockets"]

    lines = format_report(report).splitlines()

    assert lines[0].startswith("pc_thread_module")
    assert "+1 threads" in lines[0]
    assert lines[1] == "    /mods/pc_thread_module.py:5 (_thread.start_new_thread)"
    assert "Fork safe: no" in lines
    assert lines[-1] == "  the fork template holds 2 threads and 0 open sockets"


def test_the_report_shows_no_additions_for_a_clean_module() -> None:
    report = clean_report()
    report.modules = [finding("httpx")]

    lines = format_report(report).splitlines()

    assert lines[0] == "httpx  0.25s"
    assert "Fork safe: yes" in lines
    assert lines[-1] == "Fork safe: yes"


def test_a_count_that_went_down_is_not_shown_as_an_addition() -> None:
    report = clean_report()
    report.modules = [
        finding(
            "pc_shrinking_module",
            threads_added=-1,
            sockets_added=-2,
            children_added=-1,
            megabytes_added=-0.5,
        )
    ]

    lines = format_report(report).splitlines()

    assert lines[0] == "pc_shrinking_module  0.25s"


def test_only_modules_whose_counts_went_up_are_named_in_the_problems() -> None:
    findings = [
        finding("pc_grew", threads_added=1, sockets_added=1),
        finding("pc_shrank", threads_added=-1, sockets_added=-1),
    ]
    blockers = fork_blockers(2, 1, [])

    problems = _problems(blockers, findings, True)

    assert len(problems) == 1
    assert "threads added by pc_grew" in problems[0]
    assert "sockets added by pc_grew" in problems[0]
    assert "pc_shrank" not in problems[0]


def test_the_fork_rule_names_the_failed_condition_with_its_values() -> None:
    assert fork_blockers(1, 0, []) == []

    counts, excluded = fork_blockers(2, 1, ["pc_a", "pc_b"])

    assert (counts.kind, counts.threads, counts.sockets) == (
        "threads_and_sockets",
        2,
        1,
    )
    assert (
        counts.message
        == "the fork template holds 2 threads and 1 open sockets after the preload"
    )
    assert (excluded.kind, excluded.modules) == ("excluded_modules", ["pc_a", "pc_b"])
    assert (
        excluded.message
        == "the fork template loaded modules marked not fork safe: pc_a, pc_b"
    )


def test_the_template_environment_limits_openblas_threads_unless_set() -> None:
    assert template_environment({"A": "1"}) == {"A": "1", "OPENBLAS_NUM_THREADS": "1"}
    assert template_environment({"OPENBLAS_NUM_THREADS": "4"}) == {
        "OPENBLAS_NUM_THREADS": "4"
    }
