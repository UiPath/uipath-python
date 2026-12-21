import json
from pathlib import Path

import pytest

from uipath.platform.common._config import (
    UiPathConfig,
    resolve_coded_agenthub_config,
)
from uipath.platform.constants import (
    AGENTHUB_CONFIG_CODED_AGENTS_PLAYGROUND,
    ENTRY_POINTS_FILE,
    ENV_BASE_URL,
    ENV_FOLDER_KEY,
    ENV_FOLDER_PATH,
    ENV_JOB_KEY,
    ENV_ORGANIZATION_ID,
    ENV_PROCESS_KEY,
    ENV_PROJECT_KEY,
    ENV_TENANT_ID,
    ENV_TENANT_NAME,
    ENV_TRACING_ENABLED,
    ENV_UIPATH_AGENT_ID,
    ENV_UIPATH_CLOUD_USER_ID,
    ENV_UIPATH_CONFIG_PATH,
    ENV_UIPATH_PROCESS_UUID,
    ENV_UIPATH_PROCESS_VERSION,
    ENV_UIPATH_PROJECT_FILES_SOURCE,
    ENV_UIPATH_PROJECT_ID,
    ENV_UIPATH_TRACE_ID,
    EVALS_FOLDER,
    LEGACY_EVAL_FOLDER,
    STUDIO_METADATA_FILE,
    UIPATH_BINDINGS_FILE,
    UIPATH_CONFIG_FILE,
    UIPROJ_FILE,
)

# Every env var read by ConfigurationManager properties. Cleared before each
# test so "returns None when unset" assertions don't pick up the real
# environment.
_ENV_VARS = (
    ENV_UIPATH_PROJECT_ID,
    ENV_UIPATH_AGENT_ID,
    ENV_UIPATH_CLOUD_USER_ID,
    ENV_UIPATH_PROJECT_FILES_SOURCE,
    ENV_PROJECT_KEY,
    ENV_TENANT_NAME,
    ENV_TENANT_ID,
    ENV_ORGANIZATION_ID,
    ENV_BASE_URL,
    ENV_FOLDER_KEY,
    ENV_FOLDER_PATH,
    ENV_PROCESS_KEY,
    ENV_UIPATH_PROCESS_UUID,
    ENV_UIPATH_TRACE_ID,
    ENV_UIPATH_PROCESS_VERSION,
    ENV_JOB_KEY,
    ENV_UIPATH_CONFIG_PATH,
    ENV_TRACING_ENABLED,
)


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)


class TestProjectId:
    def test_reads_env_var(self, monkeypatch):
        monkeypatch.setenv(ENV_UIPATH_PROJECT_ID, "file-source-id")
        assert UiPathConfig.project_id == "file-source-id"

    def test_returns_none_when_unset(self):
        assert UiPathConfig.project_id is None


class TestAgentId:
    def test_returns_explicit_agent_id_when_set(self, monkeypatch):
        monkeypatch.setenv(ENV_UIPATH_PROJECT_ID, "debug-project-guid")
        monkeypatch.setenv(ENV_UIPATH_AGENT_ID, "real-agent-id")
        assert UiPathConfig.agent_id == "real-agent-id"

    def test_falls_back_to_project_id_when_agent_id_unset(self, monkeypatch):
        monkeypatch.setenv(ENV_UIPATH_PROJECT_ID, "cloud-project-id")
        assert UiPathConfig.agent_id == "cloud-project-id"

    def test_returns_none_when_neither_set(self):
        assert UiPathConfig.agent_id is None


class TestCloudUserId:
    def test_returns_value_when_set(self, monkeypatch):
        monkeypatch.setenv(ENV_UIPATH_CLOUD_USER_ID, "user-guid")
        assert UiPathConfig.cloud_user_id == "user-guid"

    def test_returns_none_when_unset(self):
        assert UiPathConfig.cloud_user_id is None


class TestProjectFilesSource:
    def test_returns_value_when_set(self, monkeypatch):
        monkeypatch.setenv(ENV_UIPATH_PROJECT_FILES_SOURCE, "Local")
        assert UiPathConfig.project_files_source == "Local"

    def test_returns_none_when_unset(self):
        assert UiPathConfig.project_files_source is None


@pytest.mark.parametrize(
    ("prop", "env_var", "value"),
    [
        ("project_key", ENV_PROJECT_KEY, "proj-key"),
        ("tenant_name", ENV_TENANT_NAME, "my-tenant"),
        ("tenant_id", ENV_TENANT_ID, "tenant-guid"),
        ("organization_id", ENV_ORGANIZATION_ID, "org-guid"),
        ("base_url", ENV_BASE_URL, "https://cloud.uipath.com/org/tenant"),
        ("folder_key", ENV_FOLDER_KEY, "folder-guid"),
        ("folder_path", ENV_FOLDER_PATH, "Shared/My Folder"),
        ("process_key", ENV_PROCESS_KEY, "process-key"),
        ("process_uuid", ENV_UIPATH_PROCESS_UUID, "process-uuid"),
        ("trace_id", ENV_UIPATH_TRACE_ID, "trace-id"),
        ("process_version", ENV_UIPATH_PROCESS_VERSION, "1.2.3"),
        ("job_key", ENV_JOB_KEY, "job-guid"),
    ],
)
class TestOptionalEnvVarProperties:
    def test_returns_value_when_set(self, monkeypatch, prop, env_var, value):
        monkeypatch.setenv(env_var, value)
        assert getattr(UiPathConfig, prop) == value

    def test_returns_none_when_unset(self, monkeypatch, prop, env_var, value):
        assert getattr(UiPathConfig, prop) is None


class TestFileNameProperties:
    def test_config_file_name(self):
        assert UiPathConfig.config_file_name == UIPATH_CONFIG_FILE

    def test_bindings_file_path(self):
        assert UiPathConfig.bindings_file_path == Path(UIPATH_BINDINGS_FILE)

    def test_entry_points_file_path(self):
        assert UiPathConfig.entry_points_file_path == Path(ENTRY_POINTS_FILE)

    def test_uiproj_file_path(self):
        assert UiPathConfig.uiproj_file_path == Path(UIPROJ_FILE)

    def test_studio_metadata_file_path(self):
        assert UiPathConfig.studio_metadata_file_path == Path(
            ".uipath", STUDIO_METADATA_FILE
        )

    def test_config_file_path_defaults_to_config_file(self):
        assert UiPathConfig.config_file_path == Path(UIPATH_CONFIG_FILE)

    def test_config_file_path_honors_override(self, monkeypatch):
        monkeypatch.setenv(ENV_UIPATH_CONFIG_PATH, "custom/config.json")
        assert UiPathConfig.config_file_path == Path("custom/config.json")


class TestIsStudioProject:
    def test_true_when_project_id_set(self, monkeypatch):
        monkeypatch.setenv(ENV_UIPATH_PROJECT_ID, "some-id")
        assert UiPathConfig.is_studio_project is True

    def test_false_when_project_id_unset(self):
        assert UiPathConfig.is_studio_project is False


class TestIsTracingEnabled:
    def test_defaults_to_true_when_unset(self):
        assert UiPathConfig.is_tracing_enabled is True

    @pytest.mark.parametrize("value", ["false", "False", "FALSE"])
    def test_false_when_disabled(self, monkeypatch, value):
        monkeypatch.setenv(ENV_TRACING_ENABLED, value)
        assert UiPathConfig.is_tracing_enabled is False

    def test_true_when_explicitly_enabled(self, monkeypatch):
        monkeypatch.setenv(ENV_TRACING_ENABLED, "true")
        assert UiPathConfig.is_tracing_enabled is True


class TestEvalFolderDetection:
    def test_has_legacy_eval_folder(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        assert UiPathConfig.has_legacy_eval_folder is False
        (tmp_path / LEGACY_EVAL_FOLDER).mkdir()
        assert UiPathConfig.has_legacy_eval_folder is True

    def test_has_eval_folder(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        assert UiPathConfig.has_eval_folder is False
        (tmp_path / EVALS_FOLDER).mkdir()
        assert UiPathConfig.has_eval_folder is True


class TestResolveCodedAgentHubConfig:
    @pytest.fixture(autouse=True)
    def _isolated_config(self, monkeypatch, tmp_path):
        # Run in an empty dir so is_rooted_to_debug_job has no stray uipath.json,
        # and reset the cached internal arguments around each case.
        monkeypatch.chdir(tmp_path)
        UiPathConfig.reset()
        yield
        UiPathConfig.reset()

    def test_local_run_is_design_time(self):
        # No job key -> local/design-time -> coded playground marker.
        assert (
            resolve_coded_agenthub_config() == AGENTHUB_CONFIG_CODED_AGENTS_PLAYGROUND
        )

    def test_deployed_job_returns_none(self, monkeypatch):
        # Real job, not a studio project, not a debug session -> None (AgentHub.LLM).
        monkeypatch.setenv(ENV_JOB_KEY, "deployed-job")
        assert resolve_coded_agenthub_config() is None

    def test_studio_web_job_is_design_time(self, monkeypatch):
        # Job present but a studio project -> design-time.
        monkeypatch.setenv(ENV_JOB_KEY, "sw-job")
        monkeypatch.setenv(ENV_UIPATH_PROJECT_ID, "project-id")
        assert (
            resolve_coded_agenthub_config() == AGENTHUB_CONFIG_CODED_AGENTS_PLAYGROUND
        )

    def test_debug_rooted_job_is_design_time(self, monkeypatch, tmp_path):
        # Job present, no studio project, but rooted to a debug session -> design-time.
        monkeypatch.setenv(ENV_JOB_KEY, "debug-job")
        (tmp_path / "uipath.json").write_text(
            '{"runtime": {"internalArguments": {"isDebug": true}}}'
        )
        UiPathConfig.reset()
        assert (
            resolve_coded_agenthub_config() == AGENTHUB_CONFIG_CODED_AGENTS_PLAYGROUND
        )


class TestConversationId:
    @pytest.fixture(autouse=True)
    def _isolated_config(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        UiPathConfig.reset()
        yield
        UiPathConfig.reset()

    @staticmethod
    def _write_config(path: Path, content: str) -> None:
        path.write_text(content)
        UiPathConfig.reset()

    def test_reads_conversation_id_from_fps_properties(self, tmp_path):
        self._write_config(
            tmp_path / UIPATH_CONFIG_FILE,
            '{"fpsProperties": {"conversationalService.conversationId": "conv-1",'
            ' "conversationalService.exchangeId": "exchange-1"}}',
        )
        assert UiPathConfig.conversation_id == "conv-1"

    def test_returns_none_without_config_file(self):
        assert UiPathConfig.conversation_id is None

    @pytest.mark.parametrize(
        "content",
        [
            "{}",
            '{"runtime": {"internalArguments": {}}}',
            '{"fpsProperties": {}}',
            '{"fpsProperties": []}',
            '{"fpsProperties": {"conversationalService.conversationId": ""}}',
            '{"fpsProperties": {"conversationalService.conversationId": 42}}',
            "[]",
            "not json",
        ],
    )
    def test_returns_none_when_the_config_has_no_conversation_id(
        self, tmp_path, content
    ):
        self._write_config(tmp_path / UIPATH_CONFIG_FILE, content)
        assert UiPathConfig.conversation_id is None

    def test_honors_config_path_override(self, monkeypatch, tmp_path):
        custom = tmp_path / "custom.json"
        monkeypatch.setenv(ENV_UIPATH_CONFIG_PATH, str(custom))
        self._write_config(
            custom,
            '{"fpsProperties": {"conversationalService.conversationId": "conv-2"}}',
        )
        assert UiPathConfig.conversation_id == "conv-2"

    def test_reset_rereads_the_config_file(self, tmp_path):
        config = tmp_path / UIPATH_CONFIG_FILE
        self._write_config(
            config,
            '{"fpsProperties": {"conversationalService.conversationId": "conv-1"}}',
        )
        assert UiPathConfig.conversation_id == "conv-1"

        config.write_text(
            '{"fpsProperties": {"conversationalService.conversationId": "conv-2"}}'
        )
        assert UiPathConfig.conversation_id == "conv-1"

        UiPathConfig.reset()
        assert UiPathConfig.conversation_id == "conv-2"

    def test_internal_arguments_and_conversation_id_come_from_the_same_file(
        self, tmp_path
    ):
        self._write_config(
            tmp_path / UIPATH_CONFIG_FILE,
            '{"runtime": {"internalArguments": {"licensingContext": "ctx", "isDebug": true}},'
            ' "fpsProperties": {"conversationalService.conversationId": "conv-1"}}',
        )
        assert UiPathConfig.licensing_context == "ctx"
        assert UiPathConfig.is_rooted_to_debug_job is True
        assert UiPathConfig.conversation_id == "conv-1"


class TestIsEvaluationJob:
    @pytest.fixture(autouse=True)
    def _isolated_config(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        UiPathConfig.reset()
        yield
        UiPathConfig.reset()

    @pytest.mark.parametrize("value", ["true", "True"])
    def test_true_when_fps_properties_flag_it(self, tmp_path, value):
        (tmp_path / UIPATH_CONFIG_FILE).write_text(
            f'{{"fpsProperties": {{"evaluation.isEvaluation": "{value}"}}}}'
        )
        UiPathConfig.reset()
        assert UiPathConfig.is_evaluation_job is True

    @pytest.mark.parametrize(
        "content",
        [
            "{}",
            '{"fpsProperties": []}',
            '{"fpsProperties": {"evaluation.isEvaluation": "false"}}',
            '{"fpsProperties": {"evaluation.isEvaluation": true}}',
            "not json",
        ],
    )
    def test_false_otherwise(self, tmp_path, content):
        (tmp_path / UIPATH_CONFIG_FILE).write_text(content)
        UiPathConfig.reset()
        assert UiPathConfig.is_evaluation_job is False

    def test_false_without_config_file(self):
        assert UiPathConfig.is_evaluation_job is False


class TestDebugResourceOverwrites:
    _PROJECT_ID = "11111111-1111-1111-1111-111111111111"
    _OVERWRITES = {"asset.A": {"name": "B", "folderPath": "F"}}

    @pytest.fixture(autouse=True)
    def _isolated_config(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(ENV_UIPATH_PROJECT_ID, self._PROJECT_ID)
        UiPathConfig.reset()
        yield
        UiPathConfig.reset()

    @staticmethod
    def _write_fps_properties(tmp_path: Path, fps_properties: object) -> None:
        (tmp_path / UIPATH_CONFIG_FILE).write_text(
            json.dumps({"fpsProperties": fps_properties})
        )
        UiPathConfig.reset()

    @staticmethod
    def _master(*executor_infos: dict[str, object]) -> str:
        return json.dumps(
            {
                "processes": [
                    {"name": "P", "executorInfo": json.dumps(executor_info)}
                    for executor_info in executor_infos
                ]
            }
        )

    def test_reads_them_from_the_debug_executor_of_the_job(self, tmp_path):
        self._write_fps_properties(
            tmp_path,
            {"debug.executor": json.dumps({"resourceOverwrites": self._OVERWRITES})},
        )
        assert UiPathConfig.debug_resource_overwrites == self._OVERWRITES

    def test_reads_them_from_the_entry_of_this_project_in_the_debug_master(
        self, tmp_path
    ):
        self._write_fps_properties(
            tmp_path,
            {
                # The job a debug starts itself has an executor info of its own.
                "debug.executor": json.dumps(
                    {"projectId": self._PROJECT_ID, "command": "debug"}
                ),
                "debug.master": self._master(
                    {
                        "projectId": "another-project",
                        "resourceOverwrites": {"asset.Other": {"name": "Other"}},
                    },
                    {
                        "projectId": self._PROJECT_ID.upper(),
                        "resourceOverwrites": self._OVERWRITES,
                    },
                ),
            },
        )
        assert UiPathConfig.debug_resource_overwrites == self._OVERWRITES

    def test_returns_none_without_config_file(self):
        assert UiPathConfig.debug_resource_overwrites is None

    @pytest.mark.parametrize(
        "fps_properties",
        [
            [],
            {},
            {"debug.executor": "not json"},
            {"debug.executor": "[]"},
            {"debug.executor": '{"resourceOverwrites": {}}'},
            {"debug.executor": '{"resourceOverwrites": []}'},
            {"debug.master": "not json"},
            {"debug.master": '{"processes": {}}'},
            {"debug.master": '{"processes": ["x", {"executorInfo": "not json"}]}'},
        ],
    )
    def test_returns_none_when_the_job_carries_none(self, tmp_path, fps_properties):
        self._write_fps_properties(tmp_path, fps_properties)
        assert UiPathConfig.debug_resource_overwrites is None

    def test_ignores_the_entries_of_other_projects_in_the_debug_master(self, tmp_path):
        self._write_fps_properties(
            tmp_path,
            {
                "debug.master": self._master(
                    {
                        "projectId": "another-project",
                        "resourceOverwrites": self._OVERWRITES,
                    }
                )
            },
        )
        assert UiPathConfig.debug_resource_overwrites is None

    def test_ignores_the_debug_master_without_a_project_id(self, monkeypatch, tmp_path):
        monkeypatch.delenv(ENV_UIPATH_PROJECT_ID)
        self._write_fps_properties(
            tmp_path,
            {
                "debug.master": self._master(
                    {
                        "projectId": self._PROJECT_ID,
                        "resourceOverwrites": self._OVERWRITES,
                    }
                )
            },
        )
        assert UiPathConfig.debug_resource_overwrites is None

    def test_reads_the_binding_keys_from_beside_the_overwrites(self, tmp_path):
        self._write_fps_properties(
            tmp_path,
            {
                "debug.executor": json.dumps(
                    {"projectId": self._PROJECT_ID, "command": "debug"}
                ),
                "debug.master": self._master(
                    {
                        "projectId": self._PROJECT_ID,
                        "resourceOverwrites": self._OVERWRITES,
                        "resourceOverwritesBindingKeys": ["asset.A", "process.B"],
                    }
                ),
            },
        )
        assert UiPathConfig.debug_resource_overwrites == self._OVERWRITES
        assert UiPathConfig.debug_resource_overwrites_binding_keys == [
            "asset.A",
            "process.B",
        ]

    @pytest.mark.parametrize("binding_keys", [[], ["process.B"]])
    def test_reads_the_binding_keys_of_a_job_that_carries_no_overwrites(
        self, tmp_path, binding_keys
    ):
        self._write_fps_properties(
            tmp_path,
            {
                "debug.master": self._master(
                    {
                        "projectId": self._PROJECT_ID,
                        "resourceOverwritesBindingKeys": binding_keys,
                    }
                )
            },
        )
        assert UiPathConfig.debug_resource_overwrites is None
        assert UiPathConfig.debug_resource_overwrites_binding_keys == binding_keys

    def test_does_not_pair_the_overwrites_of_the_job_with_the_binding_keys_of_the_master(
        self, tmp_path
    ):
        # A job another job of the debug started: its list is not the one Studio named keys for.
        self._write_fps_properties(
            tmp_path,
            {
                "debug.executor": json.dumps({"resourceOverwrites": self._OVERWRITES}),
                "debug.master": self._master(
                    {
                        "projectId": self._PROJECT_ID,
                        "resourceOverwritesBindingKeys": ["process.B"],
                    }
                ),
            },
        )
        assert UiPathConfig.debug_resource_overwrites == self._OVERWRITES
        assert UiPathConfig.debug_resource_overwrites_binding_keys is None

    def test_prefers_the_binding_keys_of_the_job_to_the_entry_in_the_master(
        self, tmp_path
    ):
        self._write_fps_properties(
            tmp_path,
            {
                "debug.executor": json.dumps({"resourceOverwritesBindingKeys": []}),
                "debug.master": self._master(
                    {
                        "projectId": self._PROJECT_ID,
                        "resourceOverwrites": self._OVERWRITES,
                    }
                ),
            },
        )
        assert UiPathConfig.debug_resource_overwrites is None
        assert UiPathConfig.debug_resource_overwrites_binding_keys == []

    @pytest.mark.parametrize(
        "executor_info",
        [
            {"resourceOverwrites": {"asset.A": {"name": "B"}}},
            {
                "resourceOverwrites": ["asset.A"],
                "resourceOverwritesBindingKeys": ["asset.A"],
            },
            {
                "resourceOverwrites": "asset.A",
                "resourceOverwritesBindingKeys": ["asset.A"],
            },
            {"resourceOverwritesBindingKeys": "asset.A"},
            {"resourceOverwritesBindingKeys": {"asset.A": True}},
            {"resourceOverwritesBindingKeys": ["asset.A", 7]},
            {"resourceOverwritesBindingKeys": None},
        ],
    )
    def test_returns_no_binding_keys_when_the_job_names_none(
        self, tmp_path, executor_info
    ):
        self._write_fps_properties(
            tmp_path, {"debug.executor": json.dumps(executor_info)}
        )
        assert UiPathConfig.debug_resource_overwrites_binding_keys is None

    @pytest.mark.parametrize("overwrites", [{}, None])
    def test_reads_the_binding_keys_from_beside_an_empty_list_of_overwrites(
        self, tmp_path, overwrites
    ):
        self._write_fps_properties(
            tmp_path,
            {
                "debug.executor": json.dumps(
                    {
                        "resourceOverwrites": overwrites,
                        "resourceOverwritesBindingKeys": ["asset.A"],
                    }
                )
            },
        )
        assert UiPathConfig.debug_resource_overwrites_binding_keys == ["asset.A"]

    def test_returns_no_binding_keys_without_config_file(self):
        assert UiPathConfig.debug_resource_overwrites_binding_keys is None
