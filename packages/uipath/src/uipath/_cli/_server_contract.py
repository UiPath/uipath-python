"""Wire types and constants of the ``uipath server`` IPC contract.

Imports nothing from the job-running code, so a small process can depend on it.
"""

import importlib.metadata
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from uipath_ipc import Message
else:
    # uipath-ipc is a base dependency, so this only fires on a broken install. The annotation stays a
    # string forward-ref, so this placeholder is never subscripted.
    try:
        from uipath_ipc import Message
    except ImportError:  # pragma: no cover - no IPC means Register is never dispatched
        Message = object

__all__ = [
    "EARLY_STOP_TTL_SECONDS",
    "EXIT_CODE_BUSY",
    "EXIT_CODE_MEMORY_LIMIT",
    "EXIT_CODE_REFUSED",
    "EXIT_CODE_STOPPED",
    "PROTOCOL_VERSION",
    "RUNTIME_VERSION_ENV",
    "STOP_ESCALATION_SECONDS",
    "STOP_GRACE_SECONDS",
    "Capability",
    "IPythonRuntimeServer",
    "JobEndReason",
    "Message",
    "PythonJobSettings",
    "PythonJobUsage",
    "PythonServerInfo",
    "PythonServerRunJobResult",
    "PythonServerRunRequest",
    "PythonServerStopJobRequest",
    "reason_for_exit_code",
    "run_id",
    "runtime_version",
]

PROTOCOL_VERSION = 2

# Distinct from any click exit code, so a stop on request is not read as a failure.
EXIT_CODE_STOPPED = 143
EXIT_CODE_BUSY = 75
EXIT_CODE_REFUSED = 78
EXIT_CODE_MEMORY_LIMIT = 137

RUNTIME_VERSION_ENV = "UIPATH_SERVER_RUNTIME_VERSION"

STOP_GRACE_SECONDS = 30.0
STOP_ESCALATION_SECONDS = 10.0
# How long a stop that arrives before its execution's start waits for that start.
EARLY_STOP_TTL_SECONDS = 60.0


class JobEndReason:
    """Wire values of ``PythonServerRunJobResult.reason``."""

    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"
    KILLED = "killed"
    CRASHED = "crashed"
    BUSY = "busy"
    RUNTIME_MISMATCH = "runtime_mismatch"
    TENANT_MISMATCH = "tenant_mismatch"
    MEMORY_LIMIT = "memory_limit"


class Capability:
    """Feature names a server lists in ``PythonServerInfo.capabilities``.

    A client must check ``TYPED_JOB`` before it sends ``PythonServerRunRequest.job``: a
    server without it ignores ``job`` and runs the request with ``environmentVariables``
    alone, without any error.
    """

    COMPLETION_REASON = "completion-reason"
    CONCURRENT_JOBS = "concurrent-jobs"
    FORCE_STOP = "force-stop"
    TYPED_JOB = "typed-job"
    MEMORY_LIMIT = "memory-limit"
    USAGE = "usage"


@dataclass
class PythonJobSettings:
    """Typed description of a job; every field is optional."""

    organizationId: str | None = None
    tenantId: str | None = None
    tenantName: str | None = None
    projectKey: str | None = None
    folderKey: str | None = None
    url: str | None = None
    robotKey: str | None = None
    traceId: str | None = None
    parentSpanId: str | None = None
    rootSpanId: str | None = None
    userAccessToken: str | None = field(default=None, repr=False)
    packageId: str | None = None
    packageVersion: str | None = None
    processKey: str | None = None
    configPath: str | None = None
    conversationId: str | None = None
    isDebug: bool | None = None
    sslCertFile: str | None = None
    sslCertDir: str | None = None
    persistenceId: str | None = None
    jobWorkingDirectory: str | None = None
    packageDirectory: str | None = None
    projectId: str | None = None
    governanceEnabled: bool | None = None
    governanceDirectory: str | None = None
    governanceCondensedTraces: bool | None = None
    runtimeVersion: str | None = None
    memoryLimitMb: int | None = None


@dataclass
class PythonServerRunRequest:
    """camelCase fields match the wire keys.

    ``job`` is understood only by a server whose ``GetServerInfo`` lists
    ``Capability.TYPED_JOB``. Send it only to such a server: one without that capability
    ignores ``job`` and ``userVariables`` and runs the request with
    ``environmentVariables`` alone.
    """

    jobKey: str = ""
    resumeVersion: int | None = None
    command: str = ""
    # The peer sends a single string; HTTP callers and tests may pass a
    # pre-split list. parse_args accepts both.
    args: str | list[str] | None = None
    workingDirectory: str | None = None
    environmentVariables: dict[str, str] = field(default_factory=dict, repr=False)
    streamOutputOverIpc: bool = False
    job: PythonJobSettings | None = None
    userVariables: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass
class PythonServerStopJobRequest:
    jobKey: str = ""
    resumeVersion: int | None = None
    forceStop: bool = False


@dataclass
class PythonJobUsage:
    peakMemoryMb: int | None = None
    durationSeconds: float = 0.0


@dataclass
class PythonServerRunJobResult:
    exitCode: int = 0
    error: str | None = None
    reason: str | None = None
    usage: PythonJobUsage | None = None


@dataclass
class PythonServerInfo:
    protocolVersion: int = PROTOCOL_VERSION
    runtimeVersion: str = ""
    workerModel: str = ""
    maxConcurrentJobs: int = 1
    runningJobs: int = 0
    readyWorkers: int = 0
    capabilities: list[str] = field(default_factory=list)


class IPythonRuntimeServer(ABC):
    """Contract the job executor calls over uipath-ipc."""

    @abstractmethod
    async def Register(self, message: "Message[None]") -> bool:
        """Prove the connection is up."""

    @abstractmethod
    async def RunJob(
        self, request: PythonServerRunRequest, *, message: "Message[None] | None" = None
    ) -> PythonServerRunJobResult:
        """Run a job → PythonServerRunJobResult(exitCode, error, reason).

        ``message`` is injected by the dispatcher, which reads this contract — not the impl.
        """

    @abstractmethod
    async def StopJob(self, request: PythonServerStopJobRequest) -> bool:
        """Stop what runs under a job key; True once it no longer runs (bool avoids fire-and-forget)."""

    async def GetServerInfo(self) -> PythonServerInfo:
        """Describe the server: protocol version, runtime version, capacity and capabilities."""
        raise NotImplementedError


def run_id(job_key: str, resume_version: int | None) -> str:
    """Name of one job attempt: the job key, plus the resume version when there is one."""
    return job_key if resume_version is None else f"{job_key}-{resume_version}"


def reason_for_exit_code(exit_code: int) -> str:
    """Map a job's exit code to a ``JobEndReason`` value."""
    if exit_code == 0:
        return JobEndReason.COMPLETED
    if exit_code == EXIT_CODE_STOPPED:
        return JobEndReason.STOPPED
    return JobEndReason.FAILED


def runtime_version() -> str:
    """Version this server runs: the launcher's label, else the installed ``uipath``."""
    labelled = os.environ.get(RUNTIME_VERSION_ENV)
    if labelled:
        return labelled
    try:
        return importlib.metadata.version("uipath")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
