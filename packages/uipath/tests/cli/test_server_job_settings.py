import dataclasses
import os
import sys
from pathlib import Path

import pytest
from uipath_ipc.wire.serialization import from_wire

from uipath._cli import _server_job_settings as job_settings
from uipath._cli._server_contract import PythonJobSettings, PythonServerRunRequest
from uipath._cli._server_job_settings import job_environment, malformed_job

KEY = "00000000-0000-4000-8000-000000000001"

DESCRIPTION_VALUES: dict[str, str | bool | int | list[str]] = {
    "organizationId": "org-id",
    "tenantId": "tenant-id",
    "tenantName": "tenant-name",
    "projectKey": "project-key",
    "folderKey": "folder-key",
    "url": "https://cloud.example/org/tenant",
    "robotKey": "robot-key",
    "traceId": "trace-id",
    "parentSpanId": "parent-span-id",
    "rootSpanId": "root-span-id",
    "userAccessToken": "access-token",
    "packageId": "package-id",
    "packageVersion": "1.2.3",
    "processKey": "process-key",
    "configPath": "config/path.json",
    "conversationId": "conversation-id",
    "isDebug": True,
    "sslCertFile": "cert-file",
    "sslCertDir": "cert-dir",
    "persistenceId": "persistence-id",
    "jobWorkingDirectory": "job-dir",
    "packageDirectory": "package-dir",
    "projectId": "project-id",
    "governanceEnabled": True,
    "governanceDirectory": "governance-dir",
    "governanceCondensedTraces": True,
    "runtimeVersion": "2.10.0",
    "memoryLimitMb": 512,
    "confineFileAccess": True,
    "readablePaths": ["/data/in"],
    "writablePaths": ["/data/out"],
}

EXPECTED = {
    "UIPATH_ORGANIZATION_ID": "org-id",
    "UIPATH_TENANT_ID": "tenant-id",
    "UIPATH_TENANT_NAME": "tenant-name",
    "PROJECT_KEY": "project-key",
    "UIPATH_FOLDER_KEY": "folder-key",
    "UIPATH_URL": "https://cloud.example/org/tenant",
    "UIPATH_ROBOT_KEY": "robot-key",
    "UIPATH_JOB_KEY": KEY,
    "UIPATH_TRACE_ID": "trace-id",
    "UIPATH_PARENT_SPAN_ID": "parent-span-id",
    "UIPATH_ROOT_SPAN_ID": "root-span-id",
    "UIPATH_ACCESS_TOKEN": "access-token",
    "UNATTENDED_USER_ACCESS_TOKEN": "access-token",
    "UIPATH_PROCESS_KEY": "package-id",
    "UIPATH_PROCESS_VERSION": "1.2.3",
    "UIPATH_PROCESS_UUID": "process-key",
    "UIPATH_CONFIG_PATH": "config/path.json",
    "UIPATH_CONVERSATION_ID": "conversation-id",
    "UIPATH_IS_DEBUG": "True",
    "SSL_CERT_FILE": "cert-file",
    "SSL_CERT_DIR": "cert-dir",
    "JOB_PERSISTENCE_ID": "persistence-id",
    "JOB_WORKING_DIRECTORY": "job-dir",
    "JOB_PACKAGE_DIRECTORY": "package-dir",
    "UIPATH_PROJECT_ID": "project-id",
    "UIPATH_GOVERNANCE_ENABLED": "true",
    "UIPATH_GOVERNANCE_DIR": "governance-dir",
    "UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces": "true",
}


def test_a_request_without_a_description_keeps_its_environment_map() -> None:
    request = PythonServerRunRequest(environmentVariables={"A": "1"})

    assert job_environment(request) == {"A": "1"}


def test_user_variables_without_a_description_are_not_applied() -> None:
    request = PythonServerRunRequest(
        environmentVariables={"A": "1"}, userVariables={"X": "1"}
    )

    assert job_environment(request) == {"A": "1"}


def test_every_description_field_is_covered() -> None:
    names = {f.name for f in dataclasses.fields(PythonJobSettings)}

    assert names == set(DESCRIPTION_VALUES)


def test_every_field_maps_to_its_variable() -> None:
    request = PythonServerRunRequest(
        jobKey=KEY,
        job=PythonJobSettings(**DESCRIPTION_VALUES),  # type: ignore[arg-type]
    )

    assert job_environment(request) == EXPECTED


def test_false_flags_are_written_as_their_forms() -> None:
    job = PythonJobSettings(
        isDebug=False, governanceEnabled=False, governanceCondensedTraces=False
    )

    env = job_environment(PythonServerRunRequest(job=job))

    assert env == {
        "UIPATH_IS_DEBUG": "False",
        "UIPATH_GOVERNANCE_ENABLED": "false",
        "UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces": "false",
    }


def test_empty_values_set_nothing() -> None:
    request = PythonServerRunRequest(
        jobKey=KEY, job=PythonJobSettings(tenantName="", folderKey=None)
    )

    assert job_environment(request) == {"UIPATH_JOB_KEY": KEY}


def test_an_empty_job_key_sets_nothing() -> None:
    env = job_environment(PythonServerRunRequest(job=PythonJobSettings()))

    assert "UIPATH_JOB_KEY" not in env


def test_values_are_written_as_they_arrive() -> None:
    request = PythonServerRunRequest(job=PythonJobSettings(tenantName="  Mixed Case "))

    assert job_environment(request)["UIPATH_TENANT_NAME"] == "  Mixed Case "


def test_a_user_variable_overrides_a_platform_value_but_not_the_late_ones() -> None:
    request = PythonServerRunRequest(
        jobKey=KEY,
        job=PythonJobSettings(tenantName="t", projectId="p", governanceEnabled=True),
        userVariables={
            "UIPATH_TENANT_NAME": "mine",
            "UIPATH_PROJECT_ID": "mine",
            "UIPATH_GOVERNANCE_ENABLED": "false",
            "X": "1",
        },
    )

    env = job_environment(request)

    assert (
        env["UIPATH_TENANT_NAME"],
        env["UIPATH_PROJECT_ID"],
        env["UIPATH_GOVERNANCE_ENABLED"],
        env["X"],
    ) == ("mine", "p", "true", "1")


def test_the_environment_map_is_the_lowest_layer() -> None:
    request = PythonServerRunRequest(
        environmentVariables={"UIPATH_TENANT_ID": "old", "NODE_OPTIONS": "x"},
        job=PythonJobSettings(tenantId="new"),
    )

    env = job_environment(request)

    assert (env["UIPATH_TENANT_ID"], env["NODE_OPTIONS"]) == ("new", "x")


def test_the_request_and_its_maps_are_left_unchanged() -> None:
    environment = {"A": "1"}
    users = {"X": "1"}
    request = PythonServerRunRequest(
        jobKey=KEY,
        environmentVariables=environment,
        job=PythonJobSettings(tenantId="t"),
        userVariables=users,
    )

    merged = job_environment(request)

    assert merged is not environment
    assert environment == {"A": "1"}
    assert users == {"X": "1"}
    assert request.job == PythonJobSettings(tenantId="t")


def test_the_confinement_fields_decode_from_the_wire() -> None:
    request = from_wire(
        {
            "jobKey": KEY,
            "workingDirectory": "/work",
            "job": {
                "confineFileAccess": True,
                "readablePaths": ["/a"],
                "writablePaths": ["/b", "/c"],
            },
        },
        PythonServerRunRequest,
    )

    assert request.job is not None
    assert request.job.confineFileAccess is True
    assert request.job.readablePaths == ["/a"]
    assert request.job.writablePaths == ["/b", "/c"]


def test_a_typed_request_decodes_from_the_wire() -> None:
    request = from_wire(
        {
            "jobKey": KEY,
            "command": "run",
            "job": {"tenantId": "t", "isDebug": True, "memoryLimitMb": 256},
            "userVariables": {"X": "1"},
        },
        PythonServerRunRequest,
    )

    assert request.job is not None
    assert (
        request.job.tenantId,
        request.job.isDebug,
        request.job.memoryLimitMb,
        request.userVariables,
    ) == ("t", True, 256, {"X": "1"})


def test_null_maps_on_the_wire_run_as_empty_maps() -> None:
    request = from_wire(
        {
            "jobKey": KEY,
            "job": {"tenantName": "t"},
            "environmentVariables": None,
            "userVariables": None,
        },
        PythonServerRunRequest,
    )

    env = job_environment(request)

    assert env["UIPATH_TENANT_NAME"] == "t"
    assert env["UIPATH_JOB_KEY"] == KEY


def test_a_null_user_map_keeps_the_environment_map() -> None:
    request = from_wire(
        {
            "jobKey": KEY,
            "job": {},
            "environmentVariables": {"A": "1"},
            "userVariables": None,
        },
        PythonServerRunRequest,
    )

    assert job_environment(request)["A"] == "1"


@pytest.mark.parametrize("value", ["text", ["a"], 3])
def test_a_job_that_is_not_a_description_is_reported(value: object) -> None:
    request = from_wire({"jobKey": KEY, "job": value}, PythonServerRunRequest)

    refusal = malformed_job(request)

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None and "'job'" in refusal.error
    assert type(value).__name__ in refusal.error


def test_a_description_and_a_missing_job_are_not_reported() -> None:
    assert malformed_job(PythonServerRunRequest(job=PythonJobSettings())) is None
    assert malformed_job(PythonServerRunRequest()) is None


@pytest.mark.parametrize(
    ("field", "value", "kind", "type_name"),
    [
        ("memoryLimitMb", "512", "an integer", "str"),
        ("memoryLimitMb", True, "an integer", "bool"),
        ("isDebug", "yes", "a boolean", "str"),
        ("governanceEnabled", 1, "a boolean", "int"),
        ("tenantId", 7, "a string", "int"),
    ],
)
def test_a_description_field_of_the_wrong_type_is_reported(
    field: str, value: object, kind: str, type_name: str
) -> None:
    job = PythonJobSettings(**{field: value})  # type: ignore[arg-type]

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error == f"The 'job.{field}' field must be {kind} (got {type_name})"


@pytest.mark.parametrize(
    "field", [f.name for f in dataclasses.fields(PythonJobSettings)]
)
def test_every_description_field_is_type_checked(field: str) -> None:
    job = PythonJobSettings(**{field: object()})  # type: ignore[arg-type]

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert refusal.error is not None
    assert refusal.error.startswith(f"The 'job.{field}' field must be")


@pytest.mark.parametrize("map_name", ["environmentVariables", "userVariables"])
@pytest.mark.parametrize(
    ("value", "suffix"),
    [
        (["a"], " (got list)"),
        ({"A": 1}, ""),
        ({1: "a"}, ""),
    ],
)
def test_a_variable_map_that_is_not_a_map_of_strings_is_reported(
    map_name: str, value: object, suffix: str
) -> None:
    request = PythonServerRunRequest(job=PythonJobSettings(), **{map_name: value})  # type: ignore[arg-type]

    refusal = malformed_job(request)

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert (
        refusal.error
        == f"The '{map_name}' field must be a map of strings to strings{suffix}"
    )


def test_the_report_of_a_wrong_type_carries_no_value() -> None:
    token = PythonServerRunRequest(
        job=PythonJobSettings(userAccessToken=12345678)  # type: ignore[arg-type]
    )
    variable = PythonServerRunRequest(
        job=PythonJobSettings(),
        userVariables={"SECRET_NAME": 987654},  # type: ignore[dict-item]
    )

    texts = [malformed_job(token), malformed_job(variable)]

    for refusal in texts:
        assert refusal is not None and refusal.error is not None
        for forbidden in ("12345678", "987654", "SECRET_NAME"):
            assert forbidden not in refusal.error


def test_the_maps_are_not_checked_without_a_description() -> None:
    request = PythonServerRunRequest(job=None, userVariables=["a"])  # type: ignore[arg-type]

    assert malformed_job(request) is None


def test_the_confinement_fields_add_no_environment_variable() -> None:
    request = PythonServerRunRequest(
        workingDirectory="/work",
        job=PythonJobSettings(
            confineFileAccess=True,
            readablePaths=["/data/in"],
            writablePaths=["/data/out"],
        ),
    )

    assert job_environment(request) == {}


def test_lists_of_strings_are_not_reported() -> None:
    job = PythonJobSettings(
        confineFileAccess=True, readablePaths=["/a", "/b"], writablePaths=[]
    )

    assert malformed_job(PythonServerRunRequest(workingDirectory="/w", job=job)) is None


@pytest.mark.parametrize("field", ["readablePaths", "writablePaths"])
@pytest.mark.parametrize(
    ("value", "type_name"), [("/a", "str"), (["/a", 3], "list"), ({"/a"}, "set")]
)
def test_a_path_list_that_is_not_a_list_of_strings_is_reported(
    field: str, value: object, type_name: str
) -> None:
    job = PythonJobSettings(**{field: value})  # type: ignore[arg-type]

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert (
        refusal.error
        == f"The 'job.{field}' field must be a list of strings (got {type_name})"
    )


@pytest.mark.parametrize("working_directory", ["work", "./work", "../work"])
def test_confinement_with_a_relative_working_directory_is_reported(
    working_directory: str,
) -> None:
    request = PythonServerRunRequest(
        workingDirectory=working_directory,
        job=PythonJobSettings(confineFileAccess=True),
    )

    refusal = malformed_job(request)

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None
    assert "workingDirectory" in refusal.error
    assert "absolute" in refusal.error


def test_a_relative_working_directory_is_accepted_without_confinement() -> None:
    request = PythonServerRunRequest(
        workingDirectory="work", job=PythonJobSettings(confineFileAccess=False)
    )

    assert malformed_job(request) is None


@pytest.mark.parametrize("field", ["readablePaths", "writablePaths"])
def test_a_relative_path_entry_is_reported(field: str) -> None:
    job = PythonJobSettings(**{field: ["/abs", "relative/dir"]})  # type: ignore[arg-type]

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None
    assert f"job.{field}" in refusal.error
    assert "absolute" in refusal.error
    assert "relative/dir" not in refusal.error


@pytest.mark.parametrize("field", ["readablePaths", "writablePaths"])
@pytest.mark.parametrize(
    "entry", ["/proc/meminfo", "/proc/self", "/proc/../proc/1", "//proc/self"]
)
def test_an_entry_below_proc_is_reported(field: str, entry: str) -> None:
    job = PythonJobSettings(**{field: [entry]})  # type: ignore[arg-type]

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None
    assert f"job.{field}" in refusal.error
    assert entry in refusal.error
    assert "only /proc itself" in refusal.error


@pytest.mark.parametrize("field", ["readablePaths", "writablePaths"])
@pytest.mark.parametrize("entry", ["/procedure", "/data/proc/x"])
def test_proc_look_alikes_are_accepted(field: str, entry: str) -> None:
    job = PythonJobSettings(**{field: [entry]})  # type: ignore[arg-type]

    assert malformed_job(PythonServerRunRequest(job=job)) is None


@pytest.mark.parametrize("entry", ["/proc", "/proc/"])
def test_proc_itself_is_accepted_in_the_readable_list(entry: str) -> None:
    job = PythonJobSettings(readablePaths=[entry])

    assert malformed_job(PythonServerRunRequest(job=job)) is None


@pytest.mark.parametrize("entry", ["/proc", "/proc/", "//proc"])
def test_proc_itself_in_the_writable_list_is_reported(entry: str) -> None:
    job = PythonJobSettings(writablePaths=[entry])

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None
    assert "job.writablePaths" in refusal.error
    assert entry in refusal.error


@pytest.mark.parametrize("field", ["readablePaths", "writablePaths"])
@pytest.mark.parametrize("entry", ["/data/a\x00b", "/proc/self\x00", "rel\x00ative"])
def test_a_path_entry_with_a_nul_character_is_reported(field: str, entry: str) -> None:
    job = PythonJobSettings(**{field: ["/abs", entry]})  # type: ignore[arg-type]

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None
    assert f"job.{field}" in refusal.error
    assert "\x00" not in refusal.error
    assert "NUL character" in refusal.error


@pytest.mark.skipif(sys.platform != "linux", reason="needs /proc")
@pytest.mark.parametrize("field", ["readablePaths", "writablePaths"])
def test_a_link_into_proc_is_reported(field: str, tmp_path: Path) -> None:
    link = tmp_path / "own"
    link.symlink_to(f"/proc/{os.getpid()}")
    job = PythonJobSettings(**{field: [str(link)]})  # type: ignore[arg-type]

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None
    assert f"job.{field}" in refusal.error
    assert "only /proc itself" in refusal.error


@pytest.mark.skipif(sys.platform != "linux", reason="needs /proc")
def test_a_link_to_proc_itself_is_reported_in_the_writable_list(
    tmp_path: Path,
) -> None:
    link = tmp_path / "proc"
    link.symlink_to("/proc")
    job = PythonJobSettings(writablePaths=[str(link)])

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert refusal.error is not None
    assert "job.writablePaths" in refusal.error


@pytest.mark.parametrize(
    "field",
    [
        "workingDirectory",
        "jobWorkingDirectory",
        "packageDirectory",
        "governanceDirectory",
        "sslCertFile",
        "sslCertDir",
        "configPath",
    ],
)
@pytest.mark.parametrize("value", ["/proc", "/proc/self", "/work\x00dir"])
def test_typed_confinement_grants_are_checked_before_dispatch(
    field: str, value: str
) -> None:
    job = PythonJobSettings(confineFileAccess=True)
    request = PythonServerRunRequest(workingDirectory="/work", job=job)
    setattr(request if field == "workingDirectory" else job, field, value)
    result = malformed_job(request)
    assert result is not None
    assert result.reason == "failed"
    assert field in (result.error or "")
    assert value not in (result.error or "") or value == "/proc"


def test_typed_paths_on_an_ordinary_job_do_not_create_grants() -> None:
    job = PythonJobSettings(configPath="/proc/self/status")
    assert malformed_job(PythonServerRunRequest(job=job)) is None


@pytest.mark.parametrize("entry", ["/", "/data/..", "//"])
def test_root_cannot_be_a_directory_grant(entry: str) -> None:
    request = PythonServerRunRequest(
        workingDirectory="/work",
        job=PythonJobSettings(confineFileAccess=True, readablePaths=[entry]),
    )
    result = malformed_job(request)
    assert result is not None
    assert "filesystem root" in str(result.error)


def test_confinement_without_a_working_directory_is_reported() -> None:
    job = PythonJobSettings(confineFileAccess=True)

    refusal = malformed_job(PythonServerRunRequest(job=job))

    assert refusal is not None
    assert (refusal.exitCode, refusal.reason) == (1, "failed")
    assert refusal.error is not None
    assert "workingDirectory" in refusal.error


def test_a_description_with_well_typed_fields_is_not_reported() -> None:
    request = PythonServerRunRequest(
        job=PythonJobSettings(tenantId="t", isDebug=False, memoryLimitMb=512),
        environmentVariables={"A": "1"},
        userVariables={"B": "2"},
    )

    assert malformed_job(request) is None


def test_a_description_without_is_debug_leaves_the_variable_alone() -> None:
    kept = job_environment(
        PythonServerRunRequest(
            environmentVariables={"UIPATH_IS_DEBUG": "True"}, job=PythonJobSettings()
        )
    )
    absent = job_environment(
        PythonServerRunRequest(environmentVariables={}, job=PythonJobSettings())
    )

    assert kept["UIPATH_IS_DEBUG"] == "True"
    assert "UIPATH_IS_DEBUG" not in absent


def test_is_debug_is_written_as_true_or_false() -> None:
    on = job_environment(PythonServerRunRequest(job=PythonJobSettings(isDebug=True)))
    off = job_environment(PythonServerRunRequest(job=PythonJobSettings(isDebug=False)))

    assert on["UIPATH_IS_DEBUG"] == "True"
    assert off["UIPATH_IS_DEBUG"] == "False"


def test_a_user_variable_never_sets_a_governance_setting() -> None:
    request = PythonServerRunRequest(
        environmentVariables={"UIPATH_GOVERNANCE_ENABLED": "true"},
        job=PythonJobSettings(tenantId="t"),
        userVariables={
            "UIPATH_GOVERNANCE_ENABLED": "false",
            "uipath_governance_dir": "/x",
            "UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces": "false",
            "OTHER": "1",
        },
    )

    env = job_environment(request)

    assert env["UIPATH_GOVERNANCE_ENABLED"] == "true"
    assert env["OTHER"] == "1"
    assert "uipath_governance_dir" not in env
    assert "UIPATH_GOVERNANCE_DIR" not in env
    assert "UIPATH_FEATURE_EnablePythonGovernanceCondensedTraces" not in env


def test_a_user_variable_still_sets_the_project_id_the_description_leaves_out() -> None:
    request = PythonServerRunRequest(
        job=PythonJobSettings(), userVariables={"UIPATH_PROJECT_ID": "p"}
    )

    assert job_environment(request)["UIPATH_PROJECT_ID"] == "p"


@pytest.mark.parametrize("configured", [True, False])
@pytest.mark.parametrize("service", ["AGENTICGOVERNANCE", "ORCHESTRATOR", "OTHER"])
def test_per_service_urls_come_from_the_host(service: str, configured: bool) -> None:
    name = f"UIPATH_SERVICE_URL_{service}"
    settings = {name: "host"} if configured else {}
    request = PythonServerRunRequest(
        environmentVariables=dict(settings),
        job=PythonJobSettings(),
        userVariables={
            name: "job",
            name.lower(): "job",
            "CUSTOM_SERVICE_URL": "custom",
        },
    )

    assert job_environment(request) == {**settings, "CUSTOM_SERVICE_URL": "custom"}


def test_typed_url_override_is_separate_from_host_service_routes() -> None:
    route = "UIPATH_SERVICE_URL_ORCHESTRATOR"
    request = PythonServerRunRequest(
        job=PythonJobSettings(tenantId="tenant", organizationId="org", url="platform"),
        environmentVariables={route: "host"},
        userVariables={"UIPATH_URL": "job", "UiPath_Service_Url_Orchestrator": "job"},
    )

    assert job_settings.identity_variable_error(request) is None
    env = job_environment(request)
    assert env["UIPATH_URL"] == "job"
    assert env[route] == "host"
    assert "UiPath_Service_Url_Orchestrator" not in env


def test_untyped_service_routes_still_use_the_executor_environment() -> None:
    route = "UIPATH_SERVICE_URL_ORCHESTRATOR"
    request = PythonServerRunRequest(
        environmentVariables={route: "host"}, userVariables={route: "job"}
    )

    assert job_environment(request) == {route: "host"}


def test_a_user_variable_cannot_set_the_governance_checker_flag() -> None:
    request = PythonServerRunRequest(
        environmentVariables={"UIPATH_FEATURE_EnablePythonGovernanceChecker": "true"},
        job=PythonJobSettings(tenantId="t"),
        userVariables={"uipath_feature_enablepythongovernancechecker": "false"},
    )

    env = job_environment(request)

    assert env["UIPATH_FEATURE_EnablePythonGovernanceChecker"] == "true"
    assert "uipath_feature_enablepythongovernancechecker" not in env


def test_on_windows_a_typed_project_id_wins_over_a_user_variable_in_another_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_settings, "_NAMES_IGNORE_CASE", True)
    request = PythonServerRunRequest(
        environmentVariables={"UIPATH_PROJECT_ID": "base"},
        job=PythonJobSettings(projectId="typed"),
        userVariables={"uipath_project_id": "user"},
    )

    env = job_environment(request)

    matching = [name for name in env if name.casefold() == "uipath_project_id"]
    assert matching == ["UIPATH_PROJECT_ID"]
    assert env["UIPATH_PROJECT_ID"] == "typed"


def test_on_windows_a_user_variable_replaces_a_host_variable_in_another_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_settings, "_NAMES_IGNORE_CASE", True)
    request = PythonServerRunRequest(
        environmentVariables={"My_Setting": "host"},
        job=PythonJobSettings(),
        userVariables={"MY_SETTING": "user"},
    )

    env = job_environment(request)

    matching = [name for name in env if name.casefold() == "my_setting"]
    assert matching == ["MY_SETTING"]
    assert env["MY_SETTING"] == "user"


def test_windows_keys_use_the_same_uppercase_spelling_as_os_environ(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_settings, "_NAMES_IGNORE_CASE", True)
    request = PythonServerRunRequest(
        job=PythonJobSettings(tenantId="one", organizationId="org"),
        environmentVariables={"INPUT": "host"},
        userVariables={
            "U\u0131PATH_TENANT_ID": "two",
            "U\u0131PATH_GOVERNANCE_ENABLED": "false",
            "\u0131nput": "user",
        },
    )
    assert job_settings.identity_variable_error(request) is not None
    env = job_environment(request)
    assert "U\u0131PATH_GOVERNANCE_ENABLED" not in env
    assert "INPUT" not in env
    assert env["\u0131nput"] == "user"


def test_elsewhere_names_that_differ_in_case_stay_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_settings, "_NAMES_IGNORE_CASE", False)
    request = PythonServerRunRequest(
        environmentVariables={"My_Setting": "host"},
        job=PythonJobSettings(),
        userVariables={"MY_SETTING": "user"},
    )

    env = job_environment(request)

    assert env["My_Setting"] == "host"
    assert env["MY_SETTING"] == "user"


def test_an_untyped_request_with_a_null_variable_map_has_an_empty_environment() -> None:
    request = PythonServerRunRequest(command="run")
    request.environmentVariables = None  # type: ignore[assignment]

    assert job_environment(request) == {}
