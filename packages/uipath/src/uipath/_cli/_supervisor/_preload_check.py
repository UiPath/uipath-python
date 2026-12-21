"""Tells whether the modules the server preloads leave the fork template fork safe.

`check_preload` runs the template's preload in a child interpreter and reports what each
module added. Only `uipath server --check-preload` imports this module.
"""

import dataclasses
import gc
import importlib
import json
import logging
import os
import signal
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from importlib.util import find_spec
from types import FrameType
from typing import Any, Callable

from uipath._cli._server_contract import RUNTIME_VERSION_ENV, runtime_version

from ._config import take_worker_environment
from ._linux_proc import read_stat, stat_fields
from ._process_tree import interpreter_options, worker_entry
from ._template import ForkBlocker, template_environment

FORK_WAIT_SECONDS = 30.0
# Allow the probe to kill and reap a timed-out trial before its own watchdog fires.
_FORK_CLEANUP_SECONDS = 2.0
WORKER_MODULES_ENTRY = "(worker modules)"
_LINUX_ONLY = "The preload check runs on Linux only"

_EVENT_LABELS = {
    "_thread.start_new_thread": "thread",
    "_thread.start_joinable_thread": "thread",
    "socket.__new__": "socket",
    "subprocess.Popen": "process",
    "os.fork": "process",
    "os.posix_spawn": "process",
}
_POLL_SECONDS = 0.05
_COPY_BYTES = 65536
_MAX_DIAGNOSTIC_BYTES = 1024 * 1024
_HELPER_DRAIN_SECONDS = 10
# A fresh interpreter can outlive the CLI without inheriting its streams or
# waiting for a long-running helper. Discard output after the verdict.
_DRAIN = """
import os, signal, sys
signal.signal(signal.SIGALRM, signal.SIG_DFL)
signal.alarm(int(sys.argv[1]))
os.set_blocking(0, True)
while os.read(0, 65536):
    pass
"""
_SITE_DIRECTORIES = ("site-packages", "dist-packages")


class PreloadCheckError(RuntimeError):
    """The check could not produce a report."""


class _ModuleRaised(Exception):
    def __init__(self, module: str, error: Exception) -> None:
        super().__init__(f"{module} raised {type(error).__name__}: {error}")


@dataclass
class ModuleFinding:
    """What importing one preload module did to the process.

    Attributes:
        module: A module name or a startup stage in parentheses.
        imported: False when the module is not installed or its import failed.
        error: Why it was not imported.
        seconds: How long the import took.
        threads_added: Native threads that exist after the import and not before.
        sockets_added: Open sockets that exist after the import and not before.
        children_added: Child processes of the interpreter added by the import.
        megabytes_added: Growth of the resident memory.
        sources: `path:line (thread|socket|process)` of the code that started a thread, opened a
            socket or started a process during the import.
    """

    module: str
    imported: bool
    error: str | None
    seconds: float
    threads_added: int
    sockets_added: int
    children_added: int
    megabytes_added: float
    sources: list[str] = field(default_factory=list)


@dataclass
class PreloadReport:
    """The outcome of the check.

    Attributes:
        supported: False where workers are never forked, so nothing was checked.
        fork_safe: Whether the template would fork and a fork worked; None when
            nothing was checked.
        threads: Native threads after the preload.
        sockets: Open sockets after the preload.
        children: Child processes of the interpreter after the preload.
        excluded_loaded: Modules marked not fork safe that are loaded.
        fork_ok: Whether a process forked after the preload exited cleanly; None when
            no fork was tried.
        modules: Findings for discovery and imports, in execution order.
        problems: One sentence per reason the template would not fork.
    """

    supported: bool
    fork_safe: bool | None
    threads: int
    sockets: int
    children: int
    excluded_loaded: list[str]
    fork_ok: bool | None
    modules: list[ModuleFinding]
    problems: list[str]


def _supported() -> bool:
    return sys.platform == "linux"


def check_preload(timeout: float = 300.0) -> PreloadReport:
    """Run the preload in a child interpreter and report whether the template may fork.

    The child gets the environment the fork template gets, worker-only settings
    included. Its standard input is the null device and its standard output and error
    share a pipe with a bounded reader. The child writes its report to a file opened
    by the parent. The caller's streams do not affect the open socket count.
    After the child has ended, or has been killed for running
    past `timeout`, up to 1 MiB is copied to this process's standard error. The check
    waits for the child itself. A preload helper is counted in the report. If
    one inherits the output pipe, late writes are drained for up to ten seconds.

    Args:
        timeout: Seconds the child may take.

    Returns:
        The report; `supported` is False, and no child is started, where workers are
        never forked.

    Raises:
        PreloadCheckError: When the child failed, timed out or left no report.
    """
    if not _supported():
        return PreloadReport(
            supported=False,
            fork_safe=None,
            threads=0,
            sockets=0,
            children=0,
            excluded_loaded=[],
            fork_ok=None,
            modules=[],
            problems=[],
        )
    try:
        return _check_in_child(timeout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise PreloadCheckError(f"could not run the preload check: {error}") from error


def _check_in_child(timeout: float) -> PreloadReport:
    version = runtime_version()
    environ = dict(os.environ)
    environ.update(take_worker_environment(environ))
    environ[RUNTIME_VERSION_ENV] = version
    env = template_environment(environ)
    with tempfile.TemporaryFile() as report:
        fd = report.fileno()
        command = [
            sys.executable,
            *interpreter_options(),
            "-c",
            worker_entry(
                env,
                f"import runpy; runpy.run_module({__name__!r}, run_name='__main__')",
            ),
            str(fd),
            version,
        ]
        status = _run_probe(command, env, fd, timeout)
        report.seek(0)
        if status != 0:
            raise PreloadCheckError(
                _failure_in(report.read())
                or f"the preload check process exited with code {status}"
            )
        try:
            return _report_from_json(report.read())
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise PreloadCheckError(
                f"the preload check left no readable report: {error}"
            ) from None


def _run_probe(command: list[str], env: dict[str, str], fd: int, timeout: float) -> int:
    # A descendant can inherit the pipe. Wait for the measuring child, not for
    # EOF, and keep only a bounded prefix plus one byte to detect truncation.
    captured = bytearray()
    read_fd, write_fd = os.pipe()
    with (
        os.fdopen(read_fd, "rb", buffering=0) as stages,
        os.fdopen(write_fd, "wb", buffering=0),
        subprocess.Popen(
            [*command, str(write_fd)],
            env=env,
            pass_fds=(fd, write_fd),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        ) as child,
    ):
        try:
            assert child.stdout is not None
            os.set_blocking(child.stdout.fileno(), False)
            os.set_blocking(read_fd, False)
            deadline = time.monotonic() + timeout
            watchdog = FORK_WAIT_SECONDS + _FORK_CLEANUP_SECONDS
            trial_deadline = None
            while True:
                status = child.poll()
                # A before-fork or after-in-parent callback can block the
                # interpreter inside os.fork. Time the trial here as well.
                stage = stages.read(2)
                if stage:
                    trial_deadline = (
                        time.monotonic() + watchdog if stage.endswith(b"B") else None
                    )
                if trial_deadline is not None and time.monotonic() >= trial_deadline:
                    raise PreloadCheckError(
                        f"the trial fork did not finish within {watchdog:g} seconds"
                    )
                chunk = child.stdout.read(_COPY_BYTES)
                if chunk and len(captured) <= _MAX_DIAGNOSTIC_BYTES:
                    captured.extend(chunk[: _MAX_DIAGNOSTIC_BYTES + 1 - len(captured)])
                if status is not None and (
                    not chunk or len(captured) > _MAX_DIAGNOSTIC_BYTES
                ):
                    if status == 0 and chunk != b"":
                        _drain_inherited_output(child.stdout.fileno())
                    return status
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PreloadCheckError(
                        f"the preload check did not finish within {timeout:g} seconds"
                    )
                if not chunk:
                    time.sleep(min(remaining, _POLL_SECONDS))
        finally:
            if child.poll() is None and sys.platform == "linux":
                # Also end any trial child stuck inside its own fork callback.
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
            _forward(captured)


def _drain_inherited_output(fd: int) -> None:
    # None from a non-blocking read means a writer is still open. At the
    # diagnostic cap there can also be unread bytes but no remaining writers.
    if sys.platform != "linux":
        return
    import select

    poller = select.poll()
    poller.register(fd, select.POLLHUP)
    if poller.poll(0):
        return
    try:
        drain = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", _DRAIN, str(_HELPER_DRAIN_SECONDS)],
            stdin=fd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        # Reap the reader for a long-lived caller without delaying CLI exit.
        threading.Thread(target=drain.wait, daemon=True).start()
    except (OSError, RuntimeError) as error:
        logging.getLogger(__name__).warning("Cannot drain helper output: %s", error)


def _forward(captured: bytearray) -> None:
    try:
        sys.stderr.write(captured[:_MAX_DIAGNOSTIC_BYTES].decode(errors="replace"))
        if len(captured) > _MAX_DIAGNOSTIC_BYTES:
            sys.stderr.write("\n[preload diagnostics truncated]\n")
        sys.stderr.flush()
    except OSError:
        return


def _failure_in(report: bytes) -> str | None:
    try:
        failure = json.loads(report).get("failure")
    except (OSError, ValueError, AttributeError):
        return None
    return f"the preload check failed: {failure}" if failure else None


def _report_from_json(data: bytes) -> PreloadReport:
    from pydantic import TypeAdapter, ValidationError

    try:
        result = TypeAdapter(PreloadReport).validate_json(data, strict=True)
    except ValidationError as error:
        raise ValueError("invalid preload report fields") from error
    if not result.supported or result.fork_safe != (
        result.fork_ok is True and not result.problems
    ):
        raise ValueError("inconsistent preload verdict")
    return result


def _format_finding(finding: ModuleFinding) -> str:
    parts = [f"{finding.module}  {finding.seconds:.2f}s"]
    if finding.threads_added > 0:
        parts.append(f"+{finding.threads_added} threads")
    if finding.sockets_added > 0:
        parts.append(f"+{finding.sockets_added} sockets")
    if finding.children_added > 0:
        parts.append(f"+{finding.children_added} child processes")
    if finding.megabytes_added > 0:
        parts.append(f"+{finding.megabytes_added:.1f} MB")
    if not finding.imported:
        parts.append(f"not imported: {finding.error}")
    return "  ".join(parts)


def format_report(report: PreloadReport) -> str:
    """Render a report as text.

    Args:
        report: The report to render.

    Returns:
        One line per module with its non-zero additions and each source on an
        indented line, then the totals, then the verdict and the problems.
    """
    if not report.supported:
        return (
            "Workers are only forked on Linux, so nothing was checked on this platform."
        )
    lines: list[str] = []
    for finding in report.modules:
        lines.append(_format_finding(finding))
        lines.extend(f"    {source}" for source in finding.sources)
    lines.append(
        f"Totals: {report.threads} threads, {report.sockets} sockets, "
        f"{report.children} child processes"
    )
    lines.append(
        "Excluded modules loaded: "
        + (", ".join(report.excluded_loaded) if report.excluded_loaded else "none")
    )
    if report.fork_ok is not None:
        lines.append(f"Fork after the preload: {'ok' if report.fork_ok else 'failed'}")
    lines.append(f"Fork safe: {'yes' if report.fork_safe else 'no'}")
    lines.extend(f"  {problem}" for problem in report.problems)
    return "\n".join(lines)


class _Recorder:
    def __init__(self) -> None:
        self.findings: list[ModuleFinding] = []
        self.current: str | None = None
        self.sigchld_source: str | None = None
        self.sources: dict[str, list[str]] = {}
        stdlib = {sysconfig.get_path("stdlib"), sysconfig.get_path("platstdlib")}
        self._stdlib = tuple(os.path.normcase(path) for path in stdlib if path)

    @contextmanager
    def measure(self, name: str, *, optional: bool = False) -> Iterator[None]:
        """Record the resources added by one stage of template startup."""
        from ._template import _native_thread_count, _open_sockets, can_reap_workers

        could_reap = can_reap_workers()
        threads, sockets = _native_thread_count(), _open_sockets(-1)
        children, megabytes = _child_process_count(), _resident_megabytes()
        imported, error = True, None
        self.current = name
        started = time.perf_counter()
        try:
            yield
        except ImportError as import_error:
            if not optional:
                raise _ModuleRaised(name, import_error) from import_error
            imported, error = False, str(import_error)
        except Exception as raised:
            raise _ModuleRaised(name, raised) from raised
        finally:
            seconds = time.perf_counter() - started
            self.current = None
        if could_reap and not can_reap_workers():
            self.sigchld_source = name
        self.findings.append(
            ModuleFinding(
                module=name,
                imported=imported,
                error=error,
                seconds=round(seconds, 3),
                threads_added=_native_thread_count() - threads,
                sockets_added=_open_sockets(-1) - sockets,
                children_added=_child_process_count() - children,
                megabytes_added=round(_resident_megabytes() - megabytes, 1),
                sources=self.sources.get(name, []),
            )
        )

    def __call__(self, event: str, args: tuple[Any, ...]) -> None:
        if self.current is None or event not in _EVENT_LABELS:
            return
        entry = f"{self._innermost_source()} ({_EVENT_LABELS[event]})"
        known = self.sources.setdefault(self.current, [])
        if entry not in known:
            known.append(entry)

    def _innermost_source(self) -> str:
        frame: FrameType | None = sys._getframe(1)
        while frame is not None:
            filename = frame.f_code.co_filename
            if filename != __file__ and not self._in_stdlib(filename):
                return f"{filename}:{frame.f_lineno}"
            frame = frame.f_back
        return "<unknown>"

    def _in_stdlib(self, filename: str) -> bool:
        if filename.startswith("<"):
            return True
        path = os.path.normcase(filename)
        return path.startswith(self._stdlib) and not any(
            directory in path for directory in _SITE_DIRECTORIES
        )


def _announce_thread_starts() -> None:
    # Before Python 3.13 starting a thread raises no audit event.
    if sys.version_info >= (3, 13):
        return
    import _thread

    def announcing(start: Callable[..., Any]) -> Callable[..., Any]:
        def start_new_thread(function: Any, args: Any, kwargs: Any = None) -> Any:
            sys.audit("_thread.start_new_thread", function, args, kwargs)
            if kwargs is None:
                return start(function, args)
            return start(function, args, kwargs)

        return start_new_thread

    _thread.start_new_thread = announcing(_thread.start_new_thread)
    threading._start_new_thread = announcing(threading._start_new_thread)  # type: ignore[attr-defined]


def _child_process_count() -> int:
    if sys.platform != "linux":
        raise RuntimeError(_LINUX_ONLY)
    own = os.getpid()
    count = 0
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            if int(stat_fields(read_stat(int(name)))[1]) == own:
                count += 1
        except (OSError, ValueError, IndexError):
            continue
    return count


def _resident_megabytes() -> float:
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def _load_preload_module(name: str) -> None:
    if name in sys.modules:
        return
    if find_spec(name) is None:
        raise ImportError("not installed")
    importlib.import_module(name)


def _fork_works() -> bool:
    if sys.platform != "linux":
        raise RuntimeError(_LINUX_ONLY)
    sys.stdout.flush()
    sys.stderr.flush()
    # A fork callback can exit with status zero before running the smoke test.
    read_fd, write_fd = os.pipe()
    with (
        os.fdopen(read_fd, "rb", buffering=0) as completed,
        os.fdopen(write_fd, "wb", buffering=0),
    ):
        os.set_blocking(read_fd, False)
        return _trial_succeeded(write_fd) and completed.read(1) == b"Y"


def _trial_succeeded(write_fd: int) -> bool:
    if sys.platform != "linux":
        raise RuntimeError(_LINUX_ONLY)
    deadline = time.monotonic() + FORK_WAIT_SECONDS
    try:
        pid = os.fork()
    except OSError:
        return False
    if pid == 0:
        code = 1
        try:
            gc.collect()
            logging.getLogger(__name__).info("forked after the preload")
            thread = threading.Thread(target=lambda: None)
            thread.start()
            thread.join()
            os.write(write_fd, b"Y")
            code = 0
        finally:
            os._exit(code)
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return (
                time.monotonic() < deadline and os.waitstatus_to_exitcode(status) == 0
            )
        if time.monotonic() >= deadline:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            return False
        time.sleep(_POLL_SECONDS)


def _problems(
    blockers: list[ForkBlocker],
    findings: list[ModuleFinding],
    fork_ok: bool | None,
    sigchld_source: str | None = None,
) -> list[str]:
    added_threads = ", ".join(f.module for f in findings if f.threads_added > 0)
    added_sockets = ", ".join(f.module for f in findings if f.sockets_added > 0)
    problems = []
    for blocker in blockers:
        culprits = [
            f"threads added by {added_threads}" if added_threads else "",
            f"sockets added by {added_sockets}" if added_sockets else "",
        ]
        named = "; ".join(part for part in culprits if part)
        if blocker.kind == "threads_and_sockets" and named:
            problems.append(f"{blocker.message} ({named})")
        elif blocker.kind == "sigchld" and sigchld_source:
            problems.append(f"{blocker.message} (changed by {sigchld_source})")
        else:
            problems.append(blocker.message)
    if fork_ok is False:
        problems.append(
            "a process forked after the preload did not exit cleanly, so a worker "
            "forked from the template would not run"
        )
    return problems


def _measure(stage_fd: int) -> PreloadReport:
    from uipath._cli import _ensure_runtime_initialized
    from uipath._cli.cli_server import preload_module_names

    from ._template import (
        _native_thread_count,
        _open_sockets,
        can_reap_workers,
        fork_blockers,
        loaded_excluded,
        not_fork_safe_modules,
    )
    from ._worker import import_worker_modules

    if sys.platform != "linux":
        raise RuntimeError(_LINUX_ONLY)
    recorder = _Recorder()
    _announce_thread_starts()
    sys.addaudithook(recorder)
    with recorder.measure("(runtime factories)"):
        _ensure_runtime_initialized()
    with recorder.measure("(fork exclusion providers)"):
        excluded = not_fork_safe_modules(strict=True)
    with recorder.measure("(preload providers)"):
        names = preload_module_names(excluded, strict=True)
    for name in names:
        with recorder.measure(name, optional=True):
            _load_preload_module(name)
    with recorder.measure(WORKER_MODULES_ENTRY):
        import_worker_modules()
    gc.collect()
    threads, sockets = _native_thread_count(), _open_sockets(-1)
    excluded_loaded = loaded_excluded(excluded)
    blockers = fork_blockers(
        threads, sockets, excluded_loaded, can_reap=can_reap_workers()
    )
    # Match the supervisor's decision before attempting a real fork.
    fork_ok = None
    if not blockers:
        os.write(stage_fd, b"B")
        try:
            fork_ok = _fork_works()
        finally:
            os.write(stage_fd, b"E")
    return PreloadReport(
        supported=True,
        fork_safe=fork_ok is True,
        threads=threads,
        sockets=sockets,
        children=_child_process_count(),
        excluded_loaded=excluded_loaded,
        fork_ok=fork_ok,
        modules=recorder.findings,
        problems=_problems(
            blockers, recorder.findings, fork_ok, recorder.sigchld_source
        ),
    )


def _write_report(fd: int, payload: dict[str, Any]) -> None:
    # The parent owns the temporary file. Only write to its inherited descriptor.
    remaining = memoryview(json.dumps(payload).encode("utf-8"))
    while remaining:
        written = os.write(fd, remaining)
        if not written:
            raise OSError("no progress writing the preload report")
        remaining = remaining[written:]


def main(report_fd: int, stage_fd: int) -> int:
    """Measure the preload in this process and write the report as JSON.

    Args:
        report_fd: Temporary file descriptor inherited from the parent.
        stage_fd: Pipe for the beginning and end of the trial fork.

    Returns:
        The exit status for the measuring child.
    """
    os.set_inheritable(report_fd, False)
    os.set_inheritable(stage_fd, False)
    try:
        try:
            report = _measure(stage_fd)
        except Exception as raised:
            _write_report(report_fd, {"failure": str(raised)})
            traceback.print_exception(raised)
            return 1
        _write_report(report_fd, dataclasses.asdict(report))
        return 0
    finally:
        os.close(report_fd)


if __name__ == "__main__":
    # The CLI reloads .env on import. Match --runtime-version on the template.
    os.environ[RUNTIME_VERSION_ENV] = sys.argv[2]
    status = main(int(sys.argv[1]), int(sys.argv[3]))
    # The report is closed. Interpreter shutdown would join non-daemon
    # threads and multiprocessing helpers that the preload left behind.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        os._exit(status)
