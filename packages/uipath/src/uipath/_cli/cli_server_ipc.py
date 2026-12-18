import asyncio
import os
import tempfile
from collections.abc import Callable
from typing import Any

from ._server_admission import WORKER_START_FAILED, Admission
from ._server_confinement import (
    MIN_LANDLOCK_ABI,
    ConfinementUnavailable,
    confine,
    confinement_paths,
    landlock_abi,
    thread_count,
)
from ._server_contract import (
    EXIT_CODE_REFUSED,
    Capability,
    IPythonRuntimeServer,
    JobEndReason,
    Message,
    PythonServerInfo,
    PythonServerRunJobResult,
    PythonServerRunRequest,
    PythonServerStopJobRequest,
    attempt_error,
    reason_for_exit_code,
    run_id,
    runtime_version,
)
from ._server_core import (
    COMMANDS,
    _run_command_isolated,
    _state,
    parse_args,
    stop_execution,
)
from ._server_job_settings import job_environment, malformed_job
from ._utils._console import ConsoleLogger

console = ConsoleLogger()

_run_id = run_id

__all__ = [
    "IPythonRuntimeServer",
    "Message",
    "PythonRuntimeService",
    "PythonServerRunJobResult",
    "PythonServerRunRequest",
    "PythonServerStopJobRequest",
    "start_ipc_server",
]


def _job_result(
    exit_code: int, error: str | None, *, stopped: bool = False
) -> PythonServerRunJobResult:
    reason = reason_for_exit_code(exit_code, stopped=stopped)
    return PythonServerRunJobResult(exitCode=exit_code, error=error, reason=reason)


def _confinement_refused(error: str) -> PythonServerRunJobResult:
    return PythonServerRunJobResult(
        EXIT_CODE_REFUSED, error, JobEndReason.CONFINEMENT_UNAVAILABLE
    )


class _JobSetupError(Exception):
    """The worker cannot prepare the requested job directory."""


class PythonRuntimeService(IPythonRuntimeServer):
    """``IPythonRuntimeServer`` implementation backed by run/debug/eval."""

    def __init__(
        self,
        admission: Admission | None = None,
        *,
        report_start_failure: bool = False,
        single_use: bool = False,
        before_confine: Callable[[], None] | None = None,
    ) -> None:
        """Create the service and resolve the runtime version it reports.

        Args:
            admission: The check applied to every request; by default one for
                the runtime version resolved here.
            report_start_failure: Tell the supervisor when a command failed before
                it started. Only enabled on the private worker connection.
            single_use: Whether this process runs one job only. Only then can it
                confine a job's file access, because the restriction stays for the
                life of the process.
            before_confine: Called once, right before the rule set is applied, for
                what has to be done while the process can still touch paths outside
                it. A job whose call raises is refused and never runs.
        """
        self._admission = admission or Admission(runtime_version())
        self._report_start_failure = report_start_failure
        self._pending: dict[object, PythonServerRunRequest] = {}
        self.runtime_version = self._admission.runtime_version
        self._single_use = single_use
        self._before_confine = before_confine
        self._confined = False

    def _confine(
        self, request: PythonServerRunRequest, environment: dict[str, str]
    ) -> None:
        if not self._single_use:
            raise ConfinementUnavailable(
                "File confinement needs a worker that runs one job only"
            )
        try:
            readable, writable = confinement_paths(request)
            if self._before_confine is not None:
                self._before_confine()
            confine(readable, writable)
        except OSError as error:
            raise ConfinementUnavailable(str(error)) from error

        # Confinement is permanent even if temporary directory setup fails.
        self._confined = True
        tempfile.tempdir = None
        if "TMPDIR" not in environment:
            job_dir = request.job.jobWorkingDirectory if request.job else None
            # This runs before the worker enters the attempt's working directory.
            base = request.workingDirectory
            if job_dir:
                base = os.path.join(base, job_dir) if base else job_dir
            if not base or not os.path.isdir(base):
                if not job_dir:
                    # Preserve the normal working-directory error from the core.
                    return
                raise _JobSetupError(
                    "Cannot create job temporary directory: missing job directory"
                )
            temporary = os.path.join(base, "__uipath", "tmp")
            try:
                os.makedirs(temporary, exist_ok=True)
            except OSError as error:
                raise _JobSetupError(
                    f"Cannot create job temporary directory: {error}"
                ) from error
            environment["TMPDIR"] = temporary

    async def Register(self, message: "Message[None]") -> bool:
        console.info("Runtime client registered.")
        return True

    async def RunJob(
        self, request: PythonServerRunRequest, *, message: "Message[None] | None" = None
    ) -> PythonServerRunJobResult:
        error = attempt_error(request)
        if error is not None:
            return _job_result(1, error)
        malformed = malformed_job(request)
        if malformed is not None:
            return malformed
        refusal = self._admission.refusal(request, pending=self._pending.values())
        if refusal is not None:
            console.warning(
                f"Refused job {_run_id(request.jobKey, request.resumeVersion)}: "
                f"{refusal.reason}"
            )
            return refusal
        command_name = request.command
        if not isinstance(command_name, str) or not command_name:
            return _job_result(1, "Missing or invalid field: 'command'")

        cmd = COMMANDS.get(command_name)
        if cmd is None:
            return _job_result(1, f"Unknown command: {command_name}")

        try:
            args = parse_args(request.args)
        except ValueError as exc:
            detail = f"Invalid args: {exc}"
            if self._report_start_failure:
                return PythonServerRunJobResult(1, detail, WORKER_START_FAILED)
            return _job_result(1, detail)

        console.info(
            f"Running job {_run_id(request.jobKey, request.resumeVersion)}: {command_name} {args}"
        )

        on_run_start: "Any" = None
        on_run_end: "Any" = None
        installed: "list[Any]" = []
        token_refreshers: "list[Any]" = []
        stream_output = request.streamOutputOverIpc
        client = message.client if message is not None else None
        if stream_output or client is not None:
            # Never stored: a captured callback goes stale on reconnect/restart.
            from ._job_api import (
                IPythonJobApi,
                clear_runtime_sinks,
                install_runtime_sinks,
                is_wire_job_key,
            )

            problem: str | None = None
            if not is_wire_job_key(request.jobKey):
                problem = (
                    f"needs a 'jobKey' that is a job key (Guid); got {request.jobKey!r}"
                )
            elif client is None:
                problem = "is only available when RunJob is invoked over IPC"

            if problem is not None and stream_output:
                return _job_result(1, f"streamOutputOverIpc {problem}")
            # Token renewal rides along; a host that cannot renew ends it.
            if client is not None and problem is None:
                # get_callback only wraps the connection, so this cannot tell us whether the peer
                # actually hosts the contract; a peer that doesn't shows up as a failing send.
                callback = client.get_callback(IPythonJobApi)  # type: ignore[type-abstract]

                loop = asyncio.get_running_loop()
                job_key = request.jobKey
                resume_version = request.resumeVersion

                def _install() -> None:
                    if stream_output:
                        installed.append(
                            install_runtime_sinks(
                                job_key, resume_version, callback, loop
                            )
                        )
                    # The job's environment is applied by now; jobs run one at a time.
                    from ._job_token import install_job_token_refresher

                    token_refreshers.append(
                        install_job_token_refresher(
                            job_key, resume_version, callback, loop
                        )
                    )

                def _uninstall() -> None:
                    if stream_output:
                        clear_runtime_sinks()
                    for refresher in token_refreshers:
                        refresher.stop()

                on_run_start = _install
                on_run_end = _uninstall

        environment = job_environment(request)
        reservation = object()

        def reserve() -> None:
            # Consume early stops before the irreversible confinement step.
            if self._confined:
                raise ConfinementUnavailable("This worker has confined a job already")
            if request.job is not None and request.job.confineFileAccess:
                self._confine(request, environment)
            self._pending[reservation] = request

        started = False

        def start() -> None:
            nonlocal started
            started = True
            self._admission.admit(request)
            if on_run_start is not None:
                on_run_start()

        try:
            result = await _run_command_isolated(
                cmd,
                args,
                environment,
                request.workingDirectory,
                on_run_start=start,
                on_run_end=on_run_end,
                job_key=request.jobKey or None,
                resume_version=request.resumeVersion,
                on_admit=reserve,
            )
        except ConfinementUnavailable as error:
            return _confinement_refused(str(error))
        except _JobSetupError as error:
            result = {"ExitCode": 1, "Error": str(error)}
        finally:
            self._pending.pop(reservation, None)

        # Await, don't block: these share this loop, and the peer may unregister the job once this returns.
        for handler in installed:
            if handler is not None:
                await handler.aflush_pending()

        if self._report_start_failure and not started:
            # A stop can win before the execution lock is acquired. Keep its
            # exit code so the supervisor can restore the public stopped result.
            return PythonServerRunJobResult(
                result["ExitCode"], result["Error"], WORKER_START_FAILED
            )
        return _job_result(
            result["ExitCode"], result["Error"], stopped=bool(result.get("Stopped"))
        )

    async def GetServerInfo(self) -> PythonServerInfo:
        capabilities = [Capability.COMPLETION_REASON, Capability.TYPED_JOB]
        if _state.job_scope_provider is not None:
            capabilities.append(Capability.JOB_SCOPE)
        if self._can_confine():
            capabilities.append(Capability.FILE_CONFINEMENT)
        running = int(_state.lock is not None and _state.lock.locked())
        return PythonServerInfo(
            runtimeVersion=self.runtime_version,
            workerModel="inline",
            maxConcurrentJobs=1,
            runningJobs=running,
            readyWorkers=1 - running,
            capabilities=capabilities,
        )

    def _can_confine(self) -> bool:
        if not self._single_use or self._confined or landlock_abi() < MIN_LANDLOCK_ABI:
            return False
        try:
            return thread_count() == 1
        except OSError:
            # A restricted /proc must not prevent ordinary workers from attaching.
            return False

    async def StopJob(self, request: PythonServerStopJobRequest) -> bool:
        error = attempt_error(request)
        if error is not None:
            console.warning(f"Rejected StopJob: {error}")
            return False

        console.info(
            f"StopJob requested for {_run_id(request.jobKey, request.resumeVersion)} "
            f"(force={request.forceStop})"
        )
        return await stop_execution(
            request.jobKey, request.resumeVersion, force=request.forceStop
        )


async def start_ipc_server(pipe_name: str) -> None:
    """Serve the Python runtime over a uipath-ipc named pipe until it is closed."""
    from uipath_ipc import IpcServer, NamedPipeServerTransport

    _state.init()

    from uipath._cli import _ensure_runtime_initialized

    _ensure_runtime_initialized()

    from ._job_api import _MAX_MESSAGE_BYTES

    server = IpcServer(
        transport=NamedPipeServerTransport(pipe_name),
        services={IPythonRuntimeServer: PythonRuntimeService()},
        request_timeout=None,  # jobs are long-running; no server-side timeout
        max_message_size=_MAX_MESSAGE_BYTES,
    )
    console.success(f"IPC server listening on pipe '{pipe_name}'")
    async with server:
        await server.serve_forever()
