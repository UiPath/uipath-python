import asyncio
from typing import Any

from uipath.platform.constants import ENV_JOB_KEY

from ._server_contract import (
    Capability,
    IPythonRuntimeServer,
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


class PythonRuntimeService(IPythonRuntimeServer):
    """``IPythonRuntimeServer`` implementation backed by run/debug/eval."""

    def __init__(self) -> None:
        """Resolve the runtime version this server reports."""
        self.runtime_version: str = runtime_version()

    async def Register(self, message: "Message[None]") -> bool:
        console.info("Runtime client registered.")
        return True

    async def RunJob(
        self, request: PythonServerRunRequest, *, message: "Message[None] | None" = None
    ) -> PythonServerRunJobResult:
        error = attempt_error(request)
        if error is not None:
            return _job_result(1, error)

        command_name = request.command
        if not isinstance(command_name, str) or not command_name:
            return _job_result(1, "Missing or invalid field: 'command'")

        cmd = COMMANDS.get(command_name)
        if cmd is None:
            return _job_result(1, f"Unknown command: {command_name}")

        args = parse_args(request.args)

        console.info(
            f"Running job {_run_id(request.jobKey, request.resumeVersion)}: {command_name} {args}"
        )

        environment = request.environmentVariables
        on_run_start: "Any" = None
        on_run_end: "Any" = None
        installed: "list[Any]" = []
        uninstall_access_token: "list[Any]" = []
        stream_output = request.streamOutputOverIpc
        client = message.client if message is not None else None
        if stream_output or client is not None:
            # Never stored: a captured callback goes stale on reconnect/restart.
            from ._job_api import (
                IPythonJobApi,
                clear_runtime_sinks,
                install_access_token_requests,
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
            # Access token requests ride along.
            if client is not None and problem is None:
                # get_callback only wraps the connection, so this cannot tell us whether the peer
                # actually hosts the contract; a peer that doesn't shows up as a failing send.
                callback = client.get_callback(IPythonJobApi)  # type: ignore[type-abstract]

                loop = asyncio.get_running_loop()
                job_key = request.jobKey
                resume_version = request.resumeVersion
                # Code in the job tells its job from the next by this variable.
                given = environment if isinstance(environment, dict) else {}
                environment = {**given, ENV_JOB_KEY: given.get(ENV_JOB_KEY) or job_key}

                def _install() -> None:
                    if stream_output:
                        installed.append(
                            install_runtime_sinks(
                                job_key, resume_version, callback, loop
                            )
                        )
                    # The job's environment is applied by now; jobs run one at a time.
                    uninstall_access_token.append(
                        install_access_token_requests(
                            job_key, resume_version, callback, loop
                        )
                    )

                def _uninstall() -> None:
                    if stream_output:
                        clear_runtime_sinks()
                    for uninstall in uninstall_access_token:
                        uninstall()

                on_run_start = _install
                on_run_end = _uninstall

        result = await _run_command_isolated(
            cmd,
            args,
            environment,
            request.workingDirectory,
            on_run_start=on_run_start,
            on_run_end=on_run_end,
            job_key=request.jobKey or None,
            resume_version=request.resumeVersion,
        )

        # Await, don't block: these share this loop, and the peer may unregister the job once this returns.
        for handler in installed:
            if handler is not None:
                await handler.aflush_pending()

        return _job_result(
            result["ExitCode"], result["Error"], stopped=bool(result.get("Stopped"))
        )

    async def GetServerInfo(self) -> PythonServerInfo:
        capabilities = [Capability.COMPLETION_REASON]
        if _state.job_scope_provider is not None:
            capabilities.append(Capability.JOB_SCOPE)
        running = int(_state.lock is not None and _state.lock.locked())
        return PythonServerInfo(
            runtimeVersion=self.runtime_version,
            workerModel="inline",
            maxConcurrentJobs=1,
            runningJobs=running,
            readyWorkers=1 - running,
            capabilities=capabilities,
        )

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
