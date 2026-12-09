"""Turns a typed job description into the environment a job runs with."""

from ._server_contract import (
    JobEndReason,
    PythonJobSettings,
    PythonServerRunJobResult,
    PythonServerRunRequest,
)

__all__ = ["job_environment", "malformed_job"]

_EARLY_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("organizationId", ("UIPATH_ORGANIZATION_ID",)),
    ("tenantId", ("UIPATH_TENANT_ID",)),
    ("tenantName", ("UIPATH_TENANT_NAME",)),
    ("projectKey", ("PROJECT_KEY",)),
    ("folderKey", ("UIPATH_FOLDER_KEY",)),
    ("url", ("UIPATH_URL",)),
    ("robotKey", ("UIPATH_ROBOT_KEY",)),
    ("traceId", ("UIPATH_TRACE_ID",)),
    ("parentSpanId", ("UIPATH_PARENT_SPAN_ID",)),
    ("rootSpanId", ("UIPATH_ROOT_SPAN_ID",)),
    ("userAccessToken", ("UIPATH_ACCESS_TOKEN", "UNATTENDED_USER_ACCESS_TOKEN")),
    ("packageId", ("UIPATH_PROCESS_KEY",)),
    ("packageVersion", ("UIPATH_PROCESS_VERSION",)),
    ("processKey", ("UIPATH_PROCESS_UUID",)),
    ("configPath", ("UIPATH_CONFIG_PATH",)),
    ("conversationId", ("UIPATH_CONVERSATION_ID",)),
    ("sslCertFile", ("SSL_CERT_FILE",)),
    ("sslCertDir", ("SSL_CERT_DIR",)),
    ("persistenceId", ("JOB_PERSISTENCE_ID",)),
    ("jobWorkingDirectory", ("JOB_WORKING_DIRECTORY",)),
    ("packageDirectory", ("JOB_PACKAGE_DIRECTORY",)),
)


def _put(env: dict[str, str], value: str | None, *names: str) -> None:
    if value:
        for name in names:
            env[name] = value


def _flag(value: bool | None) -> str | None:
    return None if value is None else str(value).lower()


def _early(request: PythonServerRunRequest, job: PythonJobSettings) -> dict[str, str]:
    env: dict[str, str] = {}
    for field_name, names in _EARLY_FIELDS:
        _put(env, getattr(job, field_name), *names)
    _put(env, request.jobKey, "UIPATH_JOB_KEY")
    env["UIPATH_IS_DEBUG"] = str(bool(job.isDebug))
    return env


def _late(job: PythonJobSettings) -> dict[str, str]:
    env: dict[str, str] = {}
    _put(env, job.projectId, "UIPATH_PROJECT_ID")
    _put(env, _flag(job.governanceEnabled), "UIPATH_GOVERNANCE_ENABLED")
    _put(env, job.governanceDirectory, "UIPATH_GOVERNANCE_DIR")
    _put(
        env,
        _flag(job.governanceCondensedTraces),
        "UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces",
    )
    return env


def job_environment(request: PythonServerRunRequest) -> dict[str, str]:
    """Environment a job runs with.

    Without a typed description this is the request's ``environmentVariables``. With one it
    is a new dict: ``environmentVariables``, then the description's settings, then
    ``userVariables``, then the settings a user variable may not override. A map that
    arrives as null counts as empty.
    """
    job = request.job
    if job is None:
        return request.environmentVariables
    return {
        **(request.environmentVariables or {}),
        **_early(request, job),
        **(request.userVariables or {}),
        **_late(job),
    }


def malformed_job(request: PythonServerRunRequest) -> PythonServerRunJobResult | None:
    """Answer for a request whose ``job`` is present but is not a job description.

    Args:
        request: The request to check.

    Returns:
        A failed result naming the problem, or None when ``job`` is absent or a
        description.
    """
    job = request.job
    if job is None or isinstance(job, PythonJobSettings):
        return None
    return PythonServerRunJobResult(
        1,
        f"The 'job' field is not a job description (got {type(job).__name__})",
        JobEndReason.FAILED,
    )
