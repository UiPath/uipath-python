import os
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

if TYPE_CHECKING:
    from ._span_utils import ExecutionType


class UiPathApiConfig(BaseModel):
    base_url: str
    secret: str
    secret_from_environment: bool = False
    environment_job_key: str | None = None


class ConfigurationManager:
    _instance = None
    studio_solution_id: str | None = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"project_id={self.project_id!r}, "
            f"folder_key={self.folder_key!r}, "
            f"folder_path={self.folder_path!r}, "
            f"base_url={self.base_url!r}, "
            f"tenant_id={self.tenant_id!r}, "
            f"organization_id={self.organization_id!r}, "
            f"job_key={self.job_key!r}, "
            f"process_uuid={self.process_uuid!r}, "
            f"process_version={self.process_version!r})"
        )

    @property
    def bindings_file_path(self) -> Path:
        from uipath.platform.constants import UIPATH_BINDINGS_FILE

        return Path(UIPATH_BINDINGS_FILE)

    @property
    def config_file_path(self) -> Path:
        from uipath.platform.constants import (
            ENV_UIPATH_CONFIG_PATH,
            UIPATH_CONFIG_FILE,
        )

        return Path(os.environ.get(ENV_UIPATH_CONFIG_PATH, UIPATH_CONFIG_FILE))

    @property
    def config_file_name(self) -> str:
        from uipath.platform.constants import UIPATH_CONFIG_FILE

        return UIPATH_CONFIG_FILE

    @property
    def project_id(self) -> str | None:
        from uipath.platform.constants import ENV_UIPATH_PROJECT_ID

        return os.getenv(ENV_UIPATH_PROJECT_ID, None)

    @property
    def agent_id(self) -> str | None:
        from uipath.platform.constants import ENV_UIPATH_AGENT_ID

        return os.getenv(ENV_UIPATH_AGENT_ID) or self.project_id

    @property
    def cloud_user_id(self) -> str | None:
        from uipath.platform.constants import ENV_UIPATH_CLOUD_USER_ID

        return os.getenv(ENV_UIPATH_CLOUD_USER_ID, None)

    @property
    def project_files_source(self) -> str | None:
        from uipath.platform.constants import ENV_UIPATH_PROJECT_FILES_SOURCE

        return os.getenv(ENV_UIPATH_PROJECT_FILES_SOURCE, None)

    @property
    def project_key(self) -> str | None:
        from uipath.platform.constants import ENV_PROJECT_KEY

        return os.getenv(ENV_PROJECT_KEY, None)

    @property
    def tenant_name(self) -> str | None:
        from uipath.platform.constants import ENV_TENANT_NAME

        return os.getenv(ENV_TENANT_NAME, None)

    @property
    def tenant_id(self) -> str | None:
        from uipath.platform.constants import ENV_TENANT_ID

        return os.getenv(ENV_TENANT_ID, None)

    @property
    def organization_id(self) -> str | None:
        from uipath.platform.constants import ENV_ORGANIZATION_ID

        return os.getenv(ENV_ORGANIZATION_ID, None)

    @property
    def base_url(self) -> str | None:
        from uipath.platform.constants import ENV_BASE_URL

        return os.getenv(ENV_BASE_URL, None)

    @property
    def folder_key(self) -> str | None:
        from uipath.platform.constants import ENV_FOLDER_KEY

        return os.getenv(ENV_FOLDER_KEY, None)

    @property
    def folder_path(self) -> str | None:
        from uipath.platform.constants import ENV_FOLDER_PATH

        return os.getenv(ENV_FOLDER_PATH, None)

    @property
    def process_key(self) -> str | None:
        from uipath.platform.constants import ENV_PROCESS_KEY

        return os.getenv(ENV_PROCESS_KEY, None)

    @property
    def process_uuid(self) -> str | None:
        from uipath.platform.constants import ENV_UIPATH_PROCESS_UUID

        return os.getenv(ENV_UIPATH_PROCESS_UUID, None)

    @property
    def trace_id(self) -> str | None:
        from uipath.platform.constants import ENV_UIPATH_TRACE_ID

        return os.getenv(ENV_UIPATH_TRACE_ID, None)

    @property
    def process_version(self) -> str | None:
        from uipath.platform.constants import ENV_UIPATH_PROCESS_VERSION

        return os.getenv(ENV_UIPATH_PROCESS_VERSION, None)

    @property
    def is_studio_project(self) -> bool:
        return self.project_id is not None

    @property
    def job_key(self) -> str | None:
        from uipath.platform.constants import ENV_JOB_KEY

        return os.getenv(ENV_JOB_KEY, None)

    @property
    def has_legacy_eval_folder(self) -> bool:
        from uipath.platform.constants import LEGACY_EVAL_FOLDER

        eval_path = Path(os.getcwd()) / LEGACY_EVAL_FOLDER
        return eval_path.exists() and eval_path.is_dir()

    @property
    def has_eval_folder(self) -> bool:
        from uipath.platform.constants import EVALS_FOLDER

        coded_eval_path = Path(os.getcwd()) / EVALS_FOLDER
        return coded_eval_path.exists() and coded_eval_path.is_dir()

    @property
    def entry_points_file_path(self) -> Path:
        from uipath.platform.constants import ENTRY_POINTS_FILE

        return Path(ENTRY_POINTS_FILE)

    @property
    def uiproj_file_path(self) -> Path:
        from uipath.platform.constants import UIPROJ_FILE

        return Path(UIPROJ_FILE)

    @property
    def studio_metadata_file_path(self) -> Path:
        from uipath.platform.constants import STUDIO_METADATA_FILE

        return Path(".uipath", STUDIO_METADATA_FILE)

    @property
    def licensing_context(self) -> str | None:
        return self._read_internal_argument("licensingContext")

    @property
    def is_rooted_to_debug_job(self) -> bool:
        """Whether this job, which may be a deployed process, is rooted to a debug session (e.g. Maestro solution debug)."""
        return self._read_internal_argument("isDebug") is True

    @property
    def conversation_id(self) -> str | None:
        """The conversation id of a conversational run, or None for any other run.

        Read from the ``fpsProperties`` of the config file, where a conversational
        job carries it as ``conversationalService.conversationId``.
        """
        fps_properties = self._config_data.get("fpsProperties")
        if not isinstance(fps_properties, dict):
            return None
        conversation_id = fps_properties.get("conversationalService.conversationId")
        return (
            conversation_id
            if isinstance(conversation_id, str) and conversation_id
            else None
        )

    @property
    def is_evaluation_job(self) -> bool:
        """Whether this job was started by an evaluation run rather than a real one.

        Read from the ``fpsProperties`` of the config file, where an evaluation
        job carries ``evaluation.isEvaluation`` set to ``"true"``.
        """
        fps_properties = self._config_data.get("fpsProperties")
        if not isinstance(fps_properties, dict):
            return False
        value = fps_properties.get("evaluation.isEvaluation")
        return isinstance(value, str) and value.lower() == "true"

    @property
    def debug_resource_overwrites(self) -> dict[str, Any] | None:
        """The resource overwrites a debug job carries, or None when it carries none.

        Studio Web resolves them before it starts a debug and can put them in the
        job, so the run has no need to ask Studio for them. They are read from the
        ``fpsProperties`` of the config file: the job's own ``debug.executor`` when
        that has them, which is how a job started by another job of the debug gets
        them, otherwise the entry of this project in ``debug.master``.
        """
        return _resource_overwrites_of(self._debug_overwrites_executor_info)

    @property
    def debug_resource_overwrites_binding_keys(self) -> list[str] | None:
        """The bindings the resource overwrites of a debug job answer, or None when it names none.

        Studio Web names, as ``<resource>.<key>``, each binding of the project's
        bindings file it resolved the overwrites for. One named here with no
        entry among the overwrites has no overwrite. They are read from where
        ``debug_resource_overwrites`` reads the overwrites, so the two always
        belong together; a job can name bindings and carry no overwrites.
        """
        return _binding_keys_of(self._debug_overwrites_executor_info)

    @property
    def _debug_overwrites_executor_info(self) -> dict[str, Any] | None:
        """The executor info of the debug job that says what its resource overwrites are."""
        fps_properties = self._config_data.get("fpsProperties")
        if not isinstance(fps_properties, dict):
            return None

        own = _json_object(fps_properties.get("debug.executor"))
        if (
            _resource_overwrites_of(own) is not None
            or _binding_keys_of(own) is not None
        ):
            return own

        project_id = self.project_id
        master = _json_object(fps_properties.get("debug.master"))
        processes = master.get("processes") if master else None
        if not project_id or not isinstance(processes, list):
            return None

        for process in processes:
            if not isinstance(process, dict):
                continue
            executor_info = _json_object(process.get("executorInfo"))
            if executor_info and _same_id(executor_info.get("projectId"), project_id):
                return executor_info
        return None

    @property
    def is_tracing_enabled(self) -> bool:
        from uipath.platform.constants import ENV_TRACING_ENABLED

        return os.getenv(ENV_TRACING_ENABLED, "true").lower() == "true"

    def reset(self) -> None:
        """Reset mutable cached state to defaults."""
        self.studio_solution_id = None
        # Invalidate cached_property by removing from instance __dict__
        self.__dict__.pop("_config_data", None)

    def _read_internal_argument(self, key: str) -> Any:
        internal_args = self._internal_arguments
        return internal_args.get(key) if internal_args else None

    @property
    def _internal_arguments(self) -> dict[str, Any] | None:
        return self._config_data.get("runtime", {}).get("internalArguments")

    @cached_property
    def _config_data(self) -> dict[str, Any]:
        import json

        try:
            with open(self.config_file_path, "r") as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}


def _json_object(value: Any) -> dict[str, Any] | None:
    """The JSON object a job property holds, which a job keeps as text."""
    import json

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


def _resource_overwrites_of(
    executor_info: dict[str, Any] | None,
) -> dict[str, Any] | None:
    overwrites = executor_info.get("resourceOverwrites") if executor_info else None
    return overwrites if isinstance(overwrites, dict) and overwrites else None


def _binding_keys_of(executor_info: dict[str, Any] | None) -> list[str] | None:
    if not executor_info:
        return None
    # Beside overwrites that are not an object, which binding has an overwrite is unknown.
    overwrites = executor_info.get("resourceOverwrites")
    if overwrites is not None and not isinstance(overwrites, dict):
        return None
    keys = executor_info.get("resourceOverwritesBindingKeys")
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        return None
    return keys


def _same_id(value: Any, project_id: str) -> bool:
    return isinstance(value, str) and value.lower() == project_id.lower()


UiPathConfig = ConfigurationManager()


def resolve_coded_agenthub_config() -> str | None:
    """AgentHub config header value for a coded-agent run, or ``None`` when deployed.

    Design-time runs — local, Studio Web, or a debug session — return
    ``codedagentsplayground`` so the agent's LLM calls draw the CodedAgents.Playground
    licensing pool. A deployed run — a real Orchestrator job that is neither a Studio
    Web project nor rooted to a debug session — returns ``None``, which the LLM gateway
    resolves to the ``AgentHub.LLM`` operation code.
    """
    from uipath.platform.constants import AGENTHUB_CONFIG_CODED_AGENTS_PLAYGROUND

    deployed = (
        bool(UiPathConfig.job_key)
        and not UiPathConfig.is_studio_project
        and not UiPathConfig.is_rooted_to_debug_job
    )
    return None if deployed else AGENTHUB_CONFIG_CODED_AGENTS_PLAYGROUND


_DEBUG_EXECUTION_SOURCES = frozenset({"playground", "eval"})


def resolve_execution_type() -> "ExecutionType":
    """Whether the current run is a debug run or a deployed run.

    This is the value agent spans report as ``executionType`` and memory search
    sends to LLMOps, so both describe a run the same way. The run is ``Debug``
    when any of these says so, and ``Runtime`` otherwise:

    - ``UIPATH_IS_DEBUG=true``, set in the environment of debug and eval jobs.
    - Orchestrator's ``isDebug`` internal argument, which marks a debug job and
      every job started from it. A Maestro solution debug runs a deployed
      process with ``uipath run`` under one, so the command alone says runtime.
    - The CLI command: ``uipath debug`` / ``dev`` (playground) or ``eval``.

    Each signal can only turn a run into ``Debug``; none turns a debug run into
    ``Runtime``.
    """
    from uipath.platform.constants import ENV_IS_DEBUG

    from ._execution_context import UiPathExecutionContext
    from ._span_utils import ExecutionType

    is_debug = (
        os.getenv(ENV_IS_DEBUG, "").lower() == "true"
        or UiPathConfig.is_rooted_to_debug_job
        or UiPathExecutionContext().execution_source in _DEBUG_EXECUTION_SOURCES
    )
    return ExecutionType.DEBUG if is_debug else ExecutionType.RUNTIME
