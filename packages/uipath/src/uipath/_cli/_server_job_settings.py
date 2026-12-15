"""Turns a typed job description into the environment a job runs with."""

import os
import posixpath
import sys
from dataclasses import fields
from typing import Any, get_args, get_type_hints

from ._server_contract import (
    JobEndReason,
    PythonJobSettings,
    PythonServerRunJobResult,
    PythonServerRunRequest,
)

__all__ = ["identity_variable_error", "job_environment", "malformed_job"]

_NAMES_IGNORE_CASE = sys.platform == "win32"

_ORGANIZATION_ID = "UIPATH_ORGANIZATION_ID"
_TENANT_ID = "UIPATH_TENANT_ID"
_URL = "UIPATH_URL"
_TOKENS = ("UIPATH_ACCESS_TOKEN", "UNATTENDED_USER_ACCESS_TOKEN")
_IDENTITY_VARIABLES = (_TENANT_ID, _ORGANIZATION_ID, _URL, *_TOKENS)

_EARLY_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("organizationId", (_ORGANIZATION_ID,)),
    ("tenantId", (_TENANT_ID,)),
    ("tenantName", ("UIPATH_TENANT_NAME",)),
    ("projectKey", ("PROJECT_KEY",)),
    ("folderKey", ("UIPATH_FOLDER_KEY",)),
    ("url", (_URL,)),
    ("robotKey", ("UIPATH_ROBOT_KEY",)),
    ("traceId", ("UIPATH_TRACE_ID",)),
    ("parentSpanId", ("UIPATH_PARENT_SPAN_ID",)),
    ("rootSpanId", ("UIPATH_ROOT_SPAN_ID",)),
    ("userAccessToken", _TOKENS),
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
    if job.isDebug is not None:
        env["UIPATH_IS_DEBUG"] = str(job.isDebug)
    return env


_GOVERNANCE_VARIABLES = frozenset(
    name.upper()
    for name in (
        "UIPATH_GOVERNANCE_ENABLED",
        "UIPATH_GOVERNANCE_DIR",
        "UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces",
        "UIPATH_FEATURE_EnablePythonGovernanceChecker",
    )
)


def _user_variables(request: PythonServerRunRequest) -> dict[str, str]:
    variables = {}
    for name, value in (request.userVariables or {}).items():
        key = name.upper()
        if key in _GOVERNANCE_VARIABLES or key.startswith("UIPATH_SERVICE_URL_"):
            continue
        variables[name] = value
    return variables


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


_KIND_WORDS: dict[Any, str] = {
    str: "a string",
    bool: "a boolean",
    int: "an integer",
    list[str]: "a list of strings",
}


def _failed(error: str) -> PythonServerRunJobResult:
    return PythonServerRunJobResult(1, error, JobEndReason.FAILED)


def _field_kinds() -> list[tuple[str, Any]]:
    hints = get_type_hints(PythonJobSettings)
    kinds: list[tuple[str, Any]] = []
    for field in fields(PythonJobSettings):
        kind = next(a for a in get_args(hints[field.name]) if a is not type(None))
        kinds.append((field.name, kind))
    return kinds


def _is_of_kind(value: object, kind: Any) -> bool:
    if kind is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == list[str]:
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    return isinstance(value, kind)


def _merged(*layers: dict[str, str]) -> dict[str, str]:
    if not _NAMES_IGNORE_CASE:
        return {name: value for layer in layers for name, value in layer.items()}
    # Windows os.environ uppercases names. Preserve the last spelling and
    # value for every key that will refer to the same environment entry.
    by_name = {
        name.upper(): (name, value) for layer in layers for name, value in layer.items()
    }
    return dict(by_name.values())


def identity_variable_error(request: PythonServerRunRequest) -> str | None:
    """Check user overrides against the host's typed identity before admission.

    A job may override its URL or credentials, but cannot supply its own admission
    identity. On Windows the last spelling wins, just as in the environment merge.
    Error messages never include the values.
    """
    job = request.job
    overrides = request.userVariables
    if job is None or not overrides:
        return None
    if _NAMES_IGNORE_CASE:
        overrides = {name.upper(): value for name, value in overrides.items()}
    if not (job.tenantId or "").strip() or not (job.organizationId or "").strip():
        for name in _IDENTITY_VARIABLES:
            key = name.upper() if _NAMES_IGNORE_CASE else name
            if key in overrides:
                return f"The job variable {name} requires job.tenantId and job.organizationId"
        return None
    for name, declared in (
        (_TENANT_ID, job.tenantId),
        (_ORGANIZATION_ID, job.organizationId),
    ):
        key = name.upper() if _NAMES_IGNORE_CASE else name
        if declared and overrides.get(key, declared).casefold() != declared.casefold():
            return f"The job variable {name} conflicts with the declared job identity"
    return None


def job_environment(request: PythonServerRunRequest) -> dict[str, str]:
    """Environment a job runs with.

    Without a typed description this is the request's ``environmentVariables``. With one it
    is a new dict: ``environmentVariables``, then the description's settings, then
    ``userVariables``, then the settings a user variable may not override. Governance
    settings and per-service routes (``UIPATH_SERVICE_URL_*``) come from the host.
    Ignore these names in ``userVariables`` regardless of case, even if the host
    supplies no value. The separate ``UIPATH_URL`` override still requires both IDs.
    On Windows, where names ignore case, a later layer's entry replaces an earlier entry
    whose name differs only in case. A map that arrives as null counts as empty.
    """
    job = request.job
    if job is None:
        environment = request.environmentVariables
        return environment if isinstance(environment, dict) else {}
    return _merged(
        request.environmentVariables or {},
        _early(request, job),
        _user_variables(request),
        _late(job),
    )


def _is_absolute(path: str | None) -> bool:
    return bool(path) and (os.path.isabs(str(path)) or posixpath.isabs(str(path)))


def _normalized(path: str) -> str:
    return "/" + posixpath.normpath(path).lstrip("/")


def _spellings(path: str) -> tuple[str, str]:
    return _normalized(path), _normalized(os.path.realpath(path))


def _grant_problem(name: str, path: str) -> str | None:
    listed = name in ("job.readablePaths", "job.writablePaths")
    label = f"The entry {path!r} of '{name}'" if listed else f"The '{name}' field"
    if "\x00" in path:
        return f"{label} contains a NUL character"
    if not _is_absolute(path):
        # Relative settings such as configPath do not grant any access.
        return f"Every entry of '{name}' must be an absolute path" if listed else None
    spellings = _spellings(path)
    if "/" in spellings:
        return f"{label} would grant the filesystem root"
    if any(p.startswith("/proc/") for p in spellings):
        return f"{label} is below /proc; only /proc itself can be listed"
    if "/proc" in spellings and name != "job.readablePaths":
        return f"{label} is /proc, which is allowed only in 'job.readablePaths'"
    return None


def _listed_path_problem(job: PythonJobSettings) -> str | None:
    for name in ("readablePaths", "writablePaths"):
        for path in getattr(job, name) or []:
            if problem := _grant_problem(f"job.{name}", path):
                return problem
    return None


def _confinement_problem(
    request: PythonServerRunRequest, job: PythonJobSettings
) -> str | None:
    if job.confineFileAccess:
        directory = request.workingDirectory
        if not isinstance(directory, str) or not _is_absolute(directory):
            return (
                "The 'job.confineFileAccess' field needs a 'workingDirectory' that is "
                "an absolute path"
            )
        # The typed directories and files also become Landlock rules.
        for field, value in (
            ("workingDirectory", directory),
            ("job.jobWorkingDirectory", job.jobWorkingDirectory),
            ("job.packageDirectory", job.packageDirectory),
            ("job.governanceDirectory", job.governanceDirectory),
            ("job.sslCertFile", job.sslCertFile),
            ("job.sslCertDir", job.sslCertDir),
            ("job.configPath", job.configPath),
        ):
            if value and (problem := _grant_problem(field, value)):
                return problem
    # Validate explicit path lists even when the job does not request confinement.
    return _listed_path_problem(job)


def malformed_job(request: PythonServerRunRequest) -> PythonServerRunJobResult | None:
    """Answer for a request whose ``job`` is present but unusable.

    A job is unusable when it is not a job description, when a field of the description
    is not of its declared type, or when ``environmentVariables`` or ``userVariables``
    is not a map of strings to strings. It is also unusable when ``confineFileAccess`` is
    set without an absolute working directory, or when a typed path used for
    confinement contains NUL or points at or below ``/proc``. Entries in the path
    lists must be absolute and free of NUL characters. Only ``readablePaths`` may
    list ``/proc`` itself. These checks cover paths and their symlink targets. Nothing
    is checked when ``job`` is absent. The text names fields and type names only, never a
    value; the exceptions are the answers for a path below ``/proc``, for ``/proc`` in
    ``writablePaths`` and for a path with a NUL character, which name that path in a form
    that is safe to print.

    Args:
        request: The request to check.

    Returns:
        A failed result naming the problem, or None when ``job`` is absent or usable.
    """
    job = request.job
    if job is None:
        return None
    if not isinstance(job, PythonJobSettings):
        return _failed(
            f"The 'job' field is not a job description (got {type(job).__name__})"
        )
    for name, kind in _field_kinds():
        value = getattr(job, name)
        if value is not None and not _is_of_kind(value, kind):
            return _failed(
                f"The 'job.{name}' field must be {_KIND_WORDS[kind]} "
                f"(got {type(value).__name__})"
            )
    problem = _confinement_problem(request, job)
    if problem is not None:
        return _failed(problem)
    for map_name in ("environmentVariables", "userVariables"):
        value = getattr(request, map_name)
        if value is None:
            continue
        if not isinstance(value, dict):
            return _failed(
                f"The '{map_name}' field must be a map of strings to strings "
                f"(got {type(value).__name__})"
            )
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            return _failed(
                f"The '{map_name}' field must be a map of strings to strings"
            )
    return None
