import errno
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.cli.utils.supervisor import coverage_directories
from uipath._cli import _server_confinement
from uipath._cli._server_confinement import (
    MIN_LANDLOCK_ABI,
    ConfinementUnavailable,
    confine,
    confinement_paths,
    landlock_abi,
    thread_count,
)
from uipath._cli._server_contract import PythonJobSettings, PythonServerRunRequest

on_linux = sys.platform == "linux"
needs_landlock = pytest.mark.skipif(
    not on_linux or landlock_abi() < MIN_LANDLOCK_ABI, reason="requires Landlock ABI 3"
)
needs_signal_scope = pytest.mark.skipif(
    not on_linux or landlock_abi() < 6, reason="signals are scoped from Landlock ABI 6"
)

PRELUDE = """
import json
import os
import subprocess
import sys
import threading

from uipath._cli._server_confinement import (
    ConfinementUnavailable,
    confine,
    confinement_paths,
)
from uipath._cli._server_contract import PythonServerRunRequest

args = json.loads(sys.argv[1])


def attempt(action):
    try:
        action()
    except OSError as error:
        return type(error).__name__
    return "ok"


def read(path):
    with open(path) as stream:
        return stream.read()


def write(path):
    with open(path, "w") as stream:
        stream.write("changed")


def baseline_readable():
    request = PythonServerRunRequest(workingDirectory=args["writable"])
    return confinement_paths(request)[0]
"""


def run_child(source: str, **arguments: object) -> dict[str, Any]:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            PRELUDE + source,
            json.dumps({**arguments, "coverage": coverage_directories()}),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    result: dict[str, Any] = json.loads(completed.stdout.strip().splitlines()[-1])
    return result


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    tmp_path = tmp_path_factory.mktemp("confinement")
    layout = {
        "writable": tmp_path / "writable",
        "readable": tmp_path / "readable",
        "sibling": tmp_path / "sibling",
        "single_dir": tmp_path / "single",
    }
    for directory in layout.values():
        directory.mkdir()
        (directory / "file.txt").write_text("content")
    (layout["single_dir"] / "other.txt").write_text("content")
    return {
        **{name: str(path) for name, path in layout.items()},
        "single": str(layout["single_dir"] / "file.txt"),
        "single_other": str(layout["single_dir"] / "other.txt"),
        "missing": str(tmp_path / "missing"),
        "parent": str(tmp_path),
    }


FILE_SCENARIO = """
confine(
    baseline_readable() + [args["readable"], args["single"], args["missing"]],
    [args["writable"], "/dev/null", *args["coverage"]],
)
inside = os.path.join(args["writable"], "file.txt")
sibling = os.path.join(args["sibling"], "file.txt")
readable = os.path.join(args["readable"], "file.txt")
threaded = {}


def in_thread():
    threaded["read"] = attempt(lambda: read(sibling))
    threaded["write"] = attempt(lambda: write(sibling))


worker = threading.Thread(target=in_thread)
worker.start()
worker.join()


def in_child(path):
    code = "import sys; open(sys.argv[1]).read()"
    run = subprocess.run(
        [sys.executable, "-c", code, path], capture_output=True, text=True
    )
    return "ok" if run.returncode == 0 else run.stderr.strip().splitlines()[-1]


print(json.dumps({
    "read_inside": attempt(lambda: read(inside)),
    "write_inside": attempt(lambda: write(inside)),
    "create_inside": attempt(lambda: write(os.path.join(args["writable"], "new.txt"))),
    "list_inside": attempt(lambda: os.listdir(args["writable"])),
    "read_sibling": attempt(lambda: read(sibling)),
    "write_sibling": attempt(lambda: write(sibling)),
    "list_sibling": attempt(lambda: os.listdir(args["sibling"])),
    "list_parent": attempt(lambda: os.listdir(args["parent"])),
    "read_readable": attempt(lambda: read(readable)),
    "write_readable": attempt(lambda: write(readable)),
    "truncate_readable": attempt(lambda: os.truncate(readable, 0)),
    "create_readable": attempt(lambda: write(os.path.join(args["readable"], "new.txt"))),
    "read_single": attempt(lambda: read(args["single"])),
    "write_single": attempt(lambda: write(args["single"])),
    "read_single_neighbour": attempt(lambda: read(args["single_other"])),
    "thread": threaded,
    "child_sibling": in_child(sibling),
    "child_inside": in_child(inside),
}))
"""


@pytest.fixture(scope="module")
def outcome(tree: dict[str, str]) -> dict[str, Any]:
    if not on_linux or landlock_abi() < MIN_LANDLOCK_ABI:
        pytest.skip("requires Landlock ABI 3")
    return run_child(FILE_SCENARIO, **tree)


@needs_landlock
def test_a_confined_process_reads_and_writes_inside_a_writable_directory(
    outcome: dict[str, Any],
) -> None:
    assert outcome["read_inside"] == "ok"
    assert outcome["write_inside"] == "ok"
    assert outcome["create_inside"] == "ok"
    assert outcome["list_inside"] == "ok"


@needs_landlock
def test_a_confined_process_cannot_touch_a_sibling_directory(
    outcome: dict[str, Any],
) -> None:
    assert outcome["read_sibling"] == "PermissionError"
    assert outcome["write_sibling"] == "PermissionError"
    assert outcome["list_sibling"] == "PermissionError"
    assert outcome["list_parent"] == "PermissionError"


@needs_landlock
def test_a_readable_directory_can_be_read_but_not_written(
    outcome: dict[str, Any],
) -> None:
    assert outcome["read_readable"] == "ok"
    assert outcome["write_readable"] == "PermissionError"
    assert outcome["truncate_readable"] == "PermissionError"
    assert outcome["create_readable"] == "PermissionError"


@needs_landlock
def test_a_readable_single_file_can_be_read_but_its_neighbour_cannot(
    outcome: dict[str, Any],
) -> None:
    assert outcome["read_single"] == "ok"
    assert outcome["write_single"] == "PermissionError"
    assert outcome["read_single_neighbour"] == "PermissionError"


@needs_landlock
def test_a_thread_started_after_confinement_is_restricted(
    outcome: dict[str, Any],
) -> None:
    assert outcome["thread"] == {"read": "PermissionError", "write": "PermissionError"}


@needs_landlock
def test_a_child_process_of_a_confined_process_is_restricted(
    outcome: dict[str, Any],
) -> None:
    assert outcome["child_inside"] == "ok"
    assert outcome["child_sibling"].startswith("PermissionError")


@needs_landlock
def test_a_path_that_does_not_exist_is_skipped(
    outcome: dict[str, Any], tree: dict[str, str]
) -> None:
    assert not os.path.exists(tree["missing"])
    assert outcome["read_inside"] == "ok"


@needs_landlock
def test_confining_a_process_with_a_second_thread_is_refused(
    tree: dict[str, str],
) -> None:
    source = """
release = threading.Event()
other = threading.Thread(target=release.wait)
other.start()
try:
    confine(baseline_readable(), [args["writable"], *args["coverage"]])
    answer = "confined"
except ConfinementUnavailable as error:
    answer = str(error)
release.set()
other.join()
print(json.dumps({"answer": answer, "readable": attempt(lambda: read(args["single"]))}))
"""
    outcome = run_child(source, **tree)

    assert "2 threads" in outcome["answer"]
    assert outcome["readable"] == "ok"


@needs_signal_scope
def test_a_confined_process_cannot_signal_a_sibling_but_can_signal_its_child(
    tree: dict[str, str],
) -> None:
    sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        source = """
confine(baseline_readable(), [args["writable"], *args["coverage"]])
own = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
outcome = {
    "sibling": attempt(lambda: os.kill(args["sibling_pid"], 0)),
    "own": attempt(lambda: os.kill(own.pid, 0)),
}
own.kill()
own.wait()
print(json.dumps(outcome))
"""
        outcome = run_child(source, sibling_pid=sibling.pid, **tree)
    finally:
        sibling.kill()
        sibling.wait()

    assert outcome == {"sibling": "PermissionError", "own": "ok"}


@pytest.mark.parametrize("abi", [0, 1, 2])
def test_confine_requires_truncation_support(
    monkeypatch: pytest.MonkeyPatch, abi: int
) -> None:
    monkeypatch.setattr(_server_confinement, "landlock_abi", lambda: abi)

    with pytest.raises(ConfinementUnavailable, match="requires Landlock ABI 3"):
        confine([], [])


def test_confine_with_more_than_one_thread_names_the_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_server_confinement, "landlock_abi", lambda: 7)
    monkeypatch.setattr(_server_confinement, "thread_count", lambda: 3)

    with pytest.raises(ConfinementUnavailable, match="3 threads"):
        confine([], [])


@pytest.mark.skipif(not on_linux, reason="the system calls are Linux-only")
def test_a_failing_system_call_is_reported_with_its_error_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes

    class FailingLibc:
        def syscall(self, *args: object) -> int:
            return -1

    monkeypatch.setattr(_server_confinement, "landlock_abi", lambda: 7)
    monkeypatch.setattr(_server_confinement, "thread_count", lambda: 1)
    monkeypatch.setattr(_server_confinement, "_libc", lambda: FailingLibc())
    monkeypatch.setattr(ctypes, "get_errno", lambda: errno.ENOSYS)

    with pytest.raises(ConfinementUnavailable, match=os.strerror(errno.ENOSYS)):
        confine([], [])


def test_the_abi_is_a_non_negative_number_and_zero_off_linux() -> None:
    abi = landlock_abi()

    assert abi >= 0
    if not on_linux:
        assert abi == 0


def test_a_fresh_process_has_one_thread_and_a_second_thread_counts() -> None:
    source = """
before = thread_count()
release = threading.Event()
other = threading.Thread(target=release.wait)
other.start()
after = thread_count()
release.set()
other.join()
print(json.dumps({"before": before, "after": after}))
"""
    outcome = run_child(
        "from uipath._cli._server_confinement import thread_count\n" + source
    )

    assert outcome == {"before": 1, "after": 2}


@pytest.mark.skipif(not on_linux, reason="threads are listed under /proc")
def test_the_thread_count_is_the_number_of_task_entries() -> None:
    assert thread_count() == len(os.listdir("/proc/self/task"))


def request_in(tmp_path: Path, **fields: Any) -> PythonServerRunRequest:
    working = tmp_path / "work"
    working.mkdir(exist_ok=True)
    return PythonServerRunRequest(
        workingDirectory=str(working), job=PythonJobSettings(**fields)
    )


def test_the_readable_paths_hold_the_interpreter_and_the_typed_fields(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    governance = tmp_path / "governance"
    cert_dir = tmp_path / "certs"
    extra = tmp_path / "extra"
    for directory in (package, governance, cert_dir, extra):
        directory.mkdir()
    cert_file = tmp_path / "ca.pem"
    config = tmp_path / "config.json"
    cert_file.write_text("")
    config.write_text("{}")
    request = request_in(
        tmp_path,
        packageDirectory=str(package),
        governanceDirectory=str(governance),
        sslCertFile=str(cert_file),
        sslCertDir=str(cert_dir),
        configPath=str(config),
        readablePaths=[str(extra)],
    )

    readable, _ = confinement_paths(request)

    assert sys.prefix in readable
    assert os.path.realpath(sys.executable) in readable
    for expected in (package, governance, cert_file, cert_dir, config, extra):
        assert str(expected) in readable


def test_a_relative_config_path_is_not_readable(tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "config.json").write_text("{}")
    request = request_in(tmp_path, configPath="config.json")

    readable, _ = confinement_paths(request)

    assert "config.json" not in readable


def test_the_working_directories_are_writable(tmp_path: Path) -> None:
    job_directory = tmp_path / "job"
    extra = tmp_path / "extra"
    job_directory.mkdir()
    extra.mkdir()
    request = request_in(
        tmp_path, jobWorkingDirectory=str(job_directory), writablePaths=[str(extra)]
    )

    _, writable = confinement_paths(request)

    assert request.workingDirectory is not None
    assert {request.workingDirectory, str(job_directory), str(extra)} <= set(writable)


@pytest.mark.skipif(not on_linux, reason="the system directories are Linux paths")
def test_default_config_grants_leave_system_directories_out(
    tmp_path: Path,
) -> None:
    readable, writable = confinement_paths(request_in(tmp_path))

    assert "/usr" in readable
    assert not {"/etc", "/etc/ssl", "/etc/pki"}.intersection(readable)
    for path in (
        "/etc/hosts",
        "/etc/resolv.conf",
        "/etc/localtime",
        "/etc/ld.so.cache",
    ):
        if os.path.isfile(path):
            assert path in readable
    assert "/dev/null" in writable


@needs_landlock
def test_local_resolution_and_tls_work_without_reading_the_etc_directory(
    tmp_path: Path,
) -> None:
    result = run_child(
        """
import socket
import ssl

def trusted_roots():
    return ssl.create_default_context().cert_store_stats()["x509_ca"]

before = trusted_roots()
confine(baseline_readable(), [args["writable"], "/dev/null", *args["coverage"]])
print(json.dumps({
    "directory": attempt(lambda: os.close(os.open("/etc", os.O_RDONLY | os.O_DIRECTORY))),
    "localhost": bool(socket.getaddrinfo("localhost", 443, type=socket.SOCK_STREAM)),
    "same_roots": trusted_roots() == before,
}))
""",
        writable=str(tmp_path),
    )

    assert result == {
        "directory": "PermissionError",
        "localhost": True,
        "same_roots": True,
    }


def test_a_path_that_does_not_exist_is_left_out(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")
    request = request_in(
        tmp_path,
        packageDirectory=missing,
        readablePaths=[missing],
        writablePaths=[missing],
        jobWorkingDirectory=missing,
    )

    readable, writable = confinement_paths(request)

    assert missing not in readable
    assert missing not in writable


def test_a_path_is_listed_once(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    request = request_in(
        tmp_path,
        packageDirectory=str(shared),
        readablePaths=[str(shared), str(shared)],
        writablePaths=[str(shared), str(shared)],
    )

    readable, writable = confinement_paths(request)

    assert readable.count(str(shared)) == 1
    assert len(writable) == len(set(writable))
    assert len(readable) == len(set(readable))


@pytest.mark.parametrize("map_name", ["environmentVariables", "userVariables"])
@pytest.mark.parametrize(
    "variable", ["SSL_CERT_FILE", "SSL_CERT_DIR", "UIPATH_CONFIG_PATH", "TMPDIR"]
)
def test_a_variable_of_the_job_adds_no_path(
    tmp_path: Path, map_name: str, variable: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    request = request_in(tmp_path)
    setattr(request, map_name, {variable: str(elsewhere)})

    readable, writable = confinement_paths(request)

    assert str(elsewhere) not in readable
    assert str(elsewhere) not in writable


def test_the_default_readable_paths_hold_no_proc_entry(tmp_path: Path) -> None:
    readable, writable = confinement_paths(request_in(tmp_path))

    assert not [
        p for p in readable + writable if p == "/proc" or p.startswith("/proc/")
    ]


@pytest.mark.parametrize(
    "field",
    [
        "packageDirectory",
        "governanceDirectory",
        "sslCertFile",
        "sslCertDir",
        "configPath",
        "readablePaths",
    ],
)
def test_a_relative_readable_value_makes_no_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    (tmp_path / "relative").mkdir()
    monkeypatch.chdir(tmp_path)
    value: Any = ["relative"] if field == "readablePaths" else "relative"
    request = request_in(tmp_path, **{field: value})

    readable, writable = confinement_paths(request)

    assert "relative" not in readable
    assert "relative" not in writable


@pytest.mark.parametrize("field", ["jobWorkingDirectory", "writablePaths"])
def test_a_relative_writable_value_makes_no_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    (tmp_path / "relative").mkdir()
    monkeypatch.chdir(tmp_path)
    value: Any = ["relative"] if field == "writablePaths" else "relative"
    request = request_in(tmp_path, **{field: value})

    readable, writable = confinement_paths(request)

    assert "relative" not in readable
    assert "relative" not in writable


def test_a_relative_working_directory_makes_no_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "relative").mkdir()
    monkeypatch.chdir(tmp_path)
    request = PythonServerRunRequest(workingDirectory="relative")

    _, writable = confinement_paths(request)

    assert "relative" not in writable


def test_a_relative_entry_of_the_search_path_makes_no_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "relative").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path, "relative"])

    readable, _ = confinement_paths(request_in(tmp_path))

    assert "relative" not in readable


class FakeLibc:
    def __init__(self, failing: str | None = None) -> None:
        self.failing = failing
        self.rules = 0
        self.handled = 0
        self.grants: list[int] = []

    def syscall(self, number: int, *args: Any) -> int:
        import ctypes

        if number == 444:
            self.handled = ctypes.cast(args[0], ctypes.POINTER(ctypes.c_uint64))[0]
            return os.open(os.devnull, os.O_RDONLY)
        if number == 445:
            self.grants.append(ctypes.cast(args[2], ctypes.POINTER(ctypes.c_uint64))[0])
            self.rules += 1
            return -1 if self.failing == "landlock_add_rule" else 0
        return -1 if self.failing == "landlock_restrict_self" else 0

    def prctl(self, *args: object) -> int:
        return -1 if self.failing == "prctl" else 0


@pytest.mark.skipif(not on_linux, reason="Linux Landlock rules")
@pytest.mark.parametrize("target", ["/", "/proc", "/proc/self", "/changed"])
def test_opened_grant_is_checked_before_adding_a_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    libc = FakeLibc()
    use_fake_libc(monkeypatch, libc)
    monkeypatch.setattr(os, "readlink", lambda path: target)
    with pytest.raises(ConfinementUnavailable, match="grant"):
        confine([], [str(tmp_path)])
    assert libc.rules == 0


@pytest.mark.skipif(not on_linux, reason="Linux Landlock rules")
@pytest.mark.parametrize("target", ["/", "/proc", "/proc/self"])
@pytest.mark.parametrize("writable", [True, False])
def test_implicit_grants_are_checked_too(
    monkeypatch: pytest.MonkeyPatch, target: str, writable: bool
) -> None:
    libc = FakeLibc()
    use_fake_libc(monkeypatch, libc)
    with pytest.raises(ConfinementUnavailable, match="grant"):
        if writable:
            confine([], [target])
        else:
            confine([target], [])
    assert libc.rules == 0


@pytest.fixture
def open_descriptors(monkeypatch: pytest.MonkeyPatch) -> set[int]:
    held: set[int] = set()
    real_open, real_close = os.open, os.close

    def counting_open(*args: Any, **kwargs: Any) -> int:
        descriptor = real_open(*args, **kwargs)
        held.add(descriptor)
        return descriptor

    def counting_close(descriptor: int) -> None:
        held.discard(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(os, "open", counting_open)
    monkeypatch.setattr(os, "close", counting_close)
    return held


def use_fake_libc(monkeypatch: pytest.MonkeyPatch, libc: FakeLibc) -> None:
    import ctypes

    monkeypatch.setattr(_server_confinement, "landlock_abi", lambda: 7)
    monkeypatch.setattr(_server_confinement, "thread_count", lambda: 1)
    monkeypatch.setattr(_server_confinement, "_libc", lambda: libc)
    monkeypatch.setattr(ctypes, "get_errno", lambda: errno.EACCES)


@pytest.mark.skipif(not on_linux, reason="Linux Landlock rules")
@pytest.mark.parametrize("abi", [3, 4, 5, 6])
def test_device_control_is_handled_when_supported_and_never_granted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, abi: int
) -> None:
    libc = FakeLibc()
    use_fake_libc(monkeypatch, libc)
    monkeypatch.setattr(_server_confinement, "landlock_abi", lambda: abi)
    confine([os.devnull], [str(tmp_path)])

    ioctl_dev = 1 << 15
    assert bool(libc.handled & ioctl_dev) is (abi >= 5)
    assert len(libc.grants) == 2
    assert all(not rights & ioctl_dev for rights in libc.grants)


@pytest.mark.skipif(not on_linux, reason="the system calls are Linux-only")
def test_every_descriptor_confine_opens_is_closed_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_descriptors: set[int]
) -> None:
    (tmp_path / "file.txt").write_text("")
    libc = FakeLibc()
    use_fake_libc(monkeypatch, libc)

    confine([str(tmp_path), str(tmp_path / "file.txt")], [str(tmp_path)])

    assert libc.rules == 3
    assert open_descriptors == set()


@pytest.mark.skipif(not on_linux, reason="the system calls are Linux-only")
def test_a_path_that_cannot_be_opened_gets_no_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_descriptors: set[int]
) -> None:
    libc = FakeLibc()
    use_fake_libc(monkeypatch, libc)

    confine([str(tmp_path), str(tmp_path / "missing")], [str(tmp_path / "gone")])

    assert libc.rules == 1
    assert open_descriptors == set()


@pytest.mark.skipif(not on_linux, reason="the system calls are Linux-only")
@pytest.mark.parametrize(
    "call", ["landlock_add_rule", "prctl", "landlock_restrict_self"]
)
def test_a_failing_call_raises_with_its_error_text_and_closes_every_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    open_descriptors: set[int],
    call: str,
) -> None:
    use_fake_libc(monkeypatch, FakeLibc(failing=call))

    with pytest.raises(ConfinementUnavailable) as raised:
        confine([str(tmp_path)], [str(tmp_path)])

    assert call in str(raised.value)
    assert os.strerror(errno.EACCES) in str(raised.value)
    assert open_descriptors == set()
