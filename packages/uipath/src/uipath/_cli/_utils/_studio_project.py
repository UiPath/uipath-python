import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager, suppress
from enum import Enum
from functools import wraps
from pathlib import PurePath
from typing import Any, AsyncIterator, Callable, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

from uipath.platform import UiPath
from uipath.platform.common import (
    ResourceOverwrite,
    ResourceOverwriteParser,
    UiPathConfig,
)
from uipath.platform.constants import (
    ENV_TENANT_ID,
    HEADER_SW_LOCK_KEY,
    HEADER_TENANT_ID,
    NODE_CONFIGURATION_FILE,
    PYTHON_CONFIGURATION_FILE,
    STUDIO_METADATA_FILE,
)
from uipath.platform.errors import EnrichedException
from uipath.tracing import traced

from ._studio_lock import (
    EMPTY_GUID,
    LockInfo,
    ProjectLockUnavailableError,
    create_lock_provider,
    raise_if_lock_conflict,
    renew_lock_until_cancelled,
)

logger = logging.getLogger(__name__)

# Binding types Studio's binding-overwrites endpoint never answers for.
_BINDING_TYPES_WITHOUT_OVERWRITES = frozenset(
    {"property", "timetrigger", "appstrigger", "ixp"}
)
# Binding types Studio answers with a connection id instead of a name and a folder path.
_CONNECTION_BINDING_TYPES = frozenset({"connection", "eventtrigger"})


def _is_solution_binding(metadata: Any) -> bool:
    """Whether a binding's metadata marks it as one a solution resolves.

    Solution support is stated outright, or implied by bindings version 2.2
    and later.
    """
    if not isinstance(metadata, dict):
        return False

    by_name = {str(name).lower(): value for name, value in metadata.items()}
    if str(by_name.get("solutionssupport")).lower() == "true":
        return True

    version = str(by_name.get("bindingsversion", "")).split(".")
    if len(version) < 2 or not (version[0].isdigit() and version[1].isdigit()):
        return False
    return (int(version[0]), int(version[1])) >= (2, 2)


def _overwrite_key_of(binding: Any) -> str | None:
    """The key Studio answers a binding under, or None for one it resolves nothing for.

    Follows the resource builder's own rule: a solution binding with a key and
    a value that is not an expression is answered as ``<resource>.<key>``.
    """
    if not isinstance(binding, dict):
        return None

    resource, key, value = (
        binding.get("resource"),
        binding.get("key"),
        binding.get("value"),
    )
    if not isinstance(resource, str) or not isinstance(key, str):
        return None
    if not resource or not key:
        return None
    if resource.lower() in _BINDING_TYPES_WITHOUT_OVERWRITES:
        return None
    if not _is_solution_binding(binding.get("metadata")):
        return None
    if not isinstance(value, dict) or all(
        isinstance(entry, dict) and entry.get("isExpression") is True
        for entry in value.values()
    ):
        return None
    return f"{resource}.{key}"


def _is_complete_overwrite(resource: str, overwrite: Any) -> bool:
    """Whether an overwrite holds what Studio always answers for its kind of resource.

    A connection is answered with its id, any other resource with its name and
    folder path. An entry that lacks them would leave a design-time value in place.
    """
    if not isinstance(overwrite, dict):
        return False
    if resource.lower() in _CONNECTION_BINDING_TYPES:
        return any(str(name).lower() == "connectionid" for name in overwrite)
    return "name" in overwrite and "folderPath" in overwrite


def _in_one_type_case(overwrite_key: str) -> str:
    """An overwrite key with its resource type lowercased; the binding key keeps its case."""
    resource, separator, key = overwrite_key.partition(".")
    return f"{resource.lower()}{separator}{key}"


class NonCodedAgentProjectException(Exception):
    """Raised when the targeted project is not a coded agent one."""

    pass


class NonPythonFunctionProjectException(Exception):
    """Raised when the targeted function project holds sources of another runtime."""

    pass


class StudioProjectType(str, Enum):
    """Project types reported by the Studio Web backend."""

    AGENT = "Agent"
    FUNCTION = "Function"


class ProjectFile(BaseModel):
    """Model representing a file in a UiPath project.

    Attributes:
        id: The unique identifier of the file
        name: The name of the file
        is_main: Whether this is a main file
        file_type: The type of the file
        is_entry_point: Whether this is an entry point
        ignored_from_publish: Whether this file is ignored during publish
        app_form_id: The ID of the associated app form
        external_automation_id: The ID of the external automation
        test_case_id: The ID of the associated test case
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        use_enum_values=True,
        arbitrary_types_allowed=True,
        extra="allow",
    )

    id: str = Field(alias="id")
    name: str = Field(alias="name")
    is_main: Optional[bool] = Field(default=None, alias="isMain")
    file_type: Optional[str] = Field(default=None, alias="fileType")
    is_entry_point: Optional[bool] = Field(default=None, alias="isEntryPoint")
    ignored_from_publish: Optional[bool] = Field(
        default=None, alias="ignoredFromPublish"
    )
    app_form_id: Optional[str] = Field(default=None, alias="appFormId")
    external_automation_id: Optional[str] = Field(
        default=None, alias="externalAutomationId"
    )
    test_case_id: Optional[str] = Field(default=None, alias="testCaseId")

    @field_validator("file_type", mode="before")
    @classmethod
    def convert_file_type(cls, v: Union[str, int, None]) -> Optional[str]:
        """Convert numeric file type to string.

        Args:
            v: The value to convert

        Returns:
            Optional[str]: The converted value or None
        """
        if isinstance(v, int):
            return str(v)
        return v


class ProjectFolder(BaseModel):
    """Model representing a folder in a UiPath project structure.

    Attributes:
        id: The unique identifier of the folder. Root folder id may be None.
        name: The name of the folder
        folders: List of subfolders
        files: List of files in the folder
        folder_type: The type of the folder
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        use_enum_values=True,
        arbitrary_types_allowed=True,
        extra="allow",
    )

    id: Optional[str] = Field(default=None, alias="id")
    name: str = Field(alias="name")
    folders: List["ProjectFolder"] = Field(default_factory=list)
    files: List[ProjectFile] = Field(default_factory=list)
    folder_type: Optional[str] = Field(default=None, alias="folderType")

    @field_validator("folder_type", mode="before")
    @classmethod
    def convert_folder_type(cls, v: Union[str, int, None]) -> Optional[str]:
        """Convert numeric folder type to string.

        Args:
            v: The value to convert

        Returns:
            Optional[str]: The converted value or None
        """
        if isinstance(v, int):
            return str(v)
        return v


class ProjectStructure(ProjectFolder):
    """Model representing the complete file structure of a UiPath project.

    Attributes:
        id: The unique identifier of the root folder (optional)
        name: The name of the root folder (optional)
        folders: List of folders in the project
        files: List of files at the root level
        folder_type: The type of the root folder (optional)
    """


class ResourceBuilderMetadataVersion(BaseModel):
    model_config = ConfigDict(extra="allow")

    supports_in_line_creation: bool = Field(
        default=False, alias="supportsInLineCreation"
    )


class ResourceBuilderMetadataEntry(BaseModel):
    model_config = ConfigDict(extra="allow")

    kind: str
    type: str | None = None
    versions: list[ResourceBuilderMetadataVersion] = Field(default_factory=list)


class VirtualResourceRequest(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
    )

    kind: str = Field(alias="kind")
    name: str = Field(alias="name")
    type: Optional[str] = Field(default=None, alias="type")
    activity_name: Optional[str] = Field(default=None, alias="activityName")
    api_version: Optional[str] = Field(default=None, alias="apiVersion")


class Status(str, Enum):
    ADDED = "ADDED"
    UNCHANGED = "UNCHANGED"
    UPDATED = "UPDATED"


class VirtualResourceResult(BaseModel):
    """Structured outcome of a virtual resource creation attempt.

    Only `ADDED` and `UNCHANGED` are possible — virtual resources are never
    updated in place.
    """

    status: Status


class ReferencedResourceFolder(BaseModel):
    """Folder reference for a referenced resource.

    Attributes:
        fully_qualified_name: The fully qualified name of the folder
        path: The path to the folder
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
    )

    folder_key: str = Field(alias="folderKey")
    fully_qualified_name: str = Field(alias="fullyQualifiedName")
    path: str = Field(alias="path")


type_mappings = {
    "text": "stringAsset",
    "integer": "integerAsset",
    "bool": "booleanAsset",
    "credential": "credentialAsset",
    "secret": "secretAsset",
    "orchestrator": "orchestratorBucket",
    "amazon": "amazonBucket",
    "azure": "azureBucket",
}


class ReferencedResourceRequest(BaseModel):
    """Request payload for creating a referenced resource.

    Attributes:
        key: The resource key
        kind: The kind of resource
        type: The type of resource
        folder: Folder of the referenced resource
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
    )

    key: str = Field(alias="key")
    kind: str = Field(alias="kind")
    type: Optional[str] = Field(alias="type")
    folder: ReferencedResourceFolder = Field(alias="folder")

    @field_validator("kind", mode="before")
    @classmethod
    def lowercase_kind(cls, v: str) -> str:
        return v[0].lower() + v[1:] if v else v

    @field_validator("type", mode="before")
    @classmethod
    def type_mapping(cls, v: Optional[str]) -> Optional[str]:
        if not v:
            return v
        if v.lower() in type_mappings:
            return type_mappings[v.lower()]
        return v[0].lower() + v[1:]


class ResourceOverwriteData(BaseModel):
    """Represents the overwrite details from the API response.

    Attributes:
        name: The name of the resource being overwritten
        folder_path: The folder path of the overwrite resource
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
    )

    name: str = Field(alias="name")
    folder_path: str = Field(alias="folderPath")


def get_folder_by_name(
    structure: ProjectStructure, folder_name: str | None
) -> Optional[ProjectFolder]:
    """Get a folder from the project structure by name.

    Args:
        structure: The project structure
        folder_name: Name of the folder to find or None for root folder

    Returns:
        Optional[ProjectFolder]: The found folder or None
    """
    if not folder_name:
        return structure

    for folder in structure.folders:
        if folder.name == folder_name:
            return folder
    return None


def get_subfolder_by_name(
    parent_folder: ProjectFolder, subfolder_name: str
) -> Optional[ProjectFolder]:
    """Get a subfolder from within a parent folder by name.

    Args:
        parent_folder: The parent folder to search within
        subfolder_name: Name of the subfolder to find

    Returns:
        Optional[ProjectFolder]: The found subfolder or None
    """
    for folder in parent_folder.folders:
        if folder.name == subfolder_name:
            return folder
    return None


def resolve_path(
    folder: ProjectFolder,
    path: PurePath,
) -> ProjectFile | ProjectFolder:
    """Resolve a path relative to the folder.

    Args:
        folder: Project folder
        path: Path relative to the folder

    Returns: The resolved folder or file. If resolution fails, an assertion is raised.
    """
    root = path.parts
    while len(root) > 1:
        child = next(
            (folder for folder in folder.folders if folder.name == root[0]), None
        )
        assert child, "Path not found."
        folder = child
        root = root[1:]
    file = next((f for f in folder.files if f.name == root[0]), None)
    child = next((folder for folder in folder.folders if folder.name == root[0]), None)
    resolved = file or child
    assert resolved, "Path not found."
    return resolved


class AddedResource(BaseModel):
    """Represents a new file to be added during a structural migration."""

    content_file_path: Optional[str] = None
    parent_path: Optional[str] = None
    file_name: Optional[str] = None
    content_string: Optional[str] = None


class ModifiedResource(BaseModel):
    """Represents a file update during a structural migration."""

    id: str
    content_file_path: Optional[str] = None
    content_string: Optional[str] = None


class StructuralMigration(BaseModel):
    deleted_resources: List[str]
    added_resources: List[AddedResource]
    modified_resources: List[ModifiedResource]


class ReferencedResourceResponse(BaseModel):
    """Response from creating a referenced resource.

    Attributes:
        status: The status of the operation
        resource: The resource details
        saved: Whether the resource was saved
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
    )

    status: Status
    resource: dict[str, Any]
    saved: bool

    @field_validator("status", mode="before")
    @classmethod
    def parse_status(cls, v: str | Status) -> Status:
        """Parse status string to Status enum."""
        if isinstance(v, Status):
            return v
        if isinstance(v, str):
            upper_v = v.upper()
            for status in Status:
                if status.value == upper_v:
                    return status
            raise ValueError(f"Invalid status value: {v}")
        raise ValueError(
            f"Status must be a string or Status enum, got {type(v).__name__}"
        )


def with_lock_retry(func: Callable[..., Any]) -> Callable[..., Any]:
    """Send the project lock key with a Studio Web write.

    Inside ``StudioClient.lock_session()`` the key held for the whole push is
    used. Outside one, the legacy per-call lookup forwards the project key the
    project already reports, as before; a solution key alone does not cover a
    file write.
    """

    @wraps(func)
    async def wrapper(self: "StudioClient", *args, **kwargs):
        try:
            lock_key = self._session_lock_key()
            if lock_key is None:
                lock_info: LockInfo = await self._retrieve_lock()
                lock_key = lock_info.project_lock_key
            else:
                self._ensure_session_lock_held()
            if lock_key is not None:
                headers = kwargs.get("headers", {}) or {}
                headers[HEADER_SW_LOCK_KEY] = lock_key
                kwargs["headers"] = headers

            return await func(self, *args, **kwargs)
        except EnrichedException as e:
            raise_if_lock_conflict(e)
            raise

    return wrapper


class StudioSolutionsClient:
    def __init__(self, solution_id: str):
        from uipath.platform import UiPath

        self.uipath: UiPath = UiPath()
        self._solutions_base_url: str = f"/studio_/backend/api/Solution/{solution_id}"

    @traced(name="create_project", run_type="uipath")
    async def create_project_async(
        self,
        project_name: str,
        project_type: str = "Agent",
        trigger_type: str = "Manual",
        description: Optional[str] = None,
    ):
        """Create a new project in the specified solution.

        Args:
            project_name: The name for the new project
            project_type: The type of project to create (default: "Agent")
            trigger_type: The trigger type for the project (default: "Manual")

        Returns:
            dict: The created project details including project ID
        """
        data = {
            "createDefaultProjectCommand[projectType]": project_type,
            "createDefaultProjectCommand[triggerType]": trigger_type,
            "createDefaultProjectCommand[name]": project_name,
            "createDefaultProjectCommand[description]": description,
        }

        response = await self.uipath.api_client.request_async(
            "POST",
            url=f"{self._solutions_base_url}/projects",
            data=data,
            scoped="org",
        )

        return response.json()


class StudioProjectMetadata(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        use_enum_values=True,
        arbitrary_types_allowed=True,
        extra="allow",
    )

    schema_version: int = Field(alias="schemaVersion")
    last_push_date: str | None = Field(alias="lastPushDate", default=None)
    last_push_author: str | None = Field(alias="lastPushAuthor", default=None)
    code_version: str = Field(alias="codeVersion")


PROJECT_ID_FORBIDDEN_CHARACTERS = frozenset("/\\?#")


class StudioSolutionMissingError(RuntimeError):
    """Raised when a solution-scoped request is made for a project that has no solution."""

    pass


def validate_project_id(project_id: str) -> str:
    """Reject a project id that would not stay a single path segment.

    The id comes from ``UIPATH_PROJECT_ID`` and is interpolated into
    authenticated Studio Web URLs. A dot segment or a path, query or fragment
    delimiter would re-route those requests, so they are refused up front.
    Ordinary non-GUID ids are accepted.
    """
    if (
        not project_id
        or project_id in (".", "..")
        or any(character.isspace() for character in project_id)
        or PROJECT_ID_FORBIDDEN_CHARACTERS.intersection(project_id)
    ):
        raise ValueError(
            f"Invalid Studio Web project id {project_id!r}: it must be a single "
            "path segment without '/', '\\', '?', '#', whitespace or dot segments."
        )
    return project_id


class StudioClient:
    def __init__(self, project_id: str, uipath: Optional[UiPath] = None):
        project_id = validate_project_id(project_id)
        self.uipath: UiPath = uipath or UiPath()
        self.file_operations_base_url: str = (
            f"/studio_/backend/api/Project/{project_id}/FileOperations"
        )
        self._lock_operations_base_url: str = (
            f"/studio_/backend/api/Project/{project_id}/Lock"
        )
        self._project_id = project_id
        self._resources_cache: Optional[List[dict[str, Any]]] = None
        self._project_structure_cache: Optional[ProjectStructure] = None
        self._project_details_cache: Optional[dict[str, Any]] = None
        self._session_lock: Optional[LockInfo] = None
        self._session_lock_renewal: Optional[asyncio.Task[None]] = None

    def _session_lock_key(self) -> Optional[str]:
        return self._session_lock.header_key if self._session_lock else None

    def _ensure_session_lock_held(self) -> None:
        """Refuse a write once the session's lease renewal has ended with an error."""
        renewal = self._session_lock_renewal
        if renewal is None or not renewal.done() or renewal.cancelled():
            return
        error = renewal.exception()
        if error is None:
            return
        if isinstance(error, ProjectLockUnavailableError):
            raise error
        raise ProjectLockUnavailableError(
            "The Studio Web project lock could not be renewed; the push stops "
            "rather than write without it."
        ) from error

    def _lock_headers(self) -> dict[str, str]:
        lock_key = self._session_lock_key()
        return {HEADER_SW_LOCK_KEY: lock_key} if lock_key else {}

    async def _request_resource_write(self, method: str, **kwargs: Any) -> Any:
        """A resource-builder write; a lock conflict aborts the push instead of counting as a failed resource."""
        self._ensure_session_lock_held()
        try:
            return await self.uipath.api_client.request_async(
                method, scoped="org", **kwargs
            )
        except EnrichedException as e:
            raise_if_lock_conflict(e)
            raise

    @asynccontextmanager
    async def lock_session(self) -> AsyncIterator[LockInfo]:
        """Hold the project lock for every write made inside the block.

        Picks server-driven or client-driven locking from the tenant's
        configuration, acquires once, renews the lease in the background for
        as long as the block runs, and releases in ``finally`` unless the lock
        was borrowed from another session of the same user. A release failure
        is logged, never raised: the push itself already succeeded.

        Raises:
            ProjectLockUnavailableError: another user or session holds the lock.
        """
        provider = await create_lock_provider(
            self.uipath, self._project_id, self._get_solution_id
        )
        lock_info = await provider.acquire()
        if lock_info.header_key is None:
            raise ProjectLockUnavailableError(
                "Studio Web did not return a lock key for the project."
            )
        self._session_lock = lock_info
        self._session_lock_renewal = asyncio.create_task(
            renew_lock_until_cancelled(provider, lock_info)
        )
        try:
            yield lock_info
        finally:
            self._session_lock = None
            renewal, self._session_lock_renewal = self._session_lock_renewal, None
            if renewal is not None:
                renewal.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await renewal
            try:
                await provider.release(lock_info)
            except Exception as e:
                # The exception text carries the DELETE URL and with it a lock
                # key that stays valid until expiry: report only what failed.
                status = getattr(e, "status_code", None)
                logger.warning(
                    "Could not release the Studio Web project lock (%s); it expires on its own.",
                    f"HTTP {status}" if status else type(e).__name__,
                )

    async def _get_project_details(self) -> dict[str, Any]:
        if self._project_details_cache is None:
            response = await self.uipath.api_client.request_async(
                "GET",
                url=f"/studio_/backend/api/Project/{self._project_id}",
                scoped="org",
            )
            self._project_details_cache = response.json()
        return self._project_details_cache

    async def _get_solution_id(self) -> Optional[str]:
        # implement property cache logic as coroutines are not supported
        if (solution_id := UiPathConfig.studio_solution_id) is not None:
            return solution_id
        details = await self._get_project_details()
        # A standalone project's details may carry no solutionId at all.
        UiPathConfig.studio_solution_id = details.get("solutionId")
        return UiPathConfig.studio_solution_id

    async def _require_solution_id(self) -> str:
        """The solution id for a solution-scoped resource-builder request.

        Locking tolerates a standalone project; a resource import does not,
        so the request is refused here rather than sent to ``/solutions/None``.
        """
        solution_id = await self._get_solution_id()
        if not solution_id or solution_id == EMPTY_GUID:
            # Shared by push, debug and eval: the caller adds any command-specific advice.
            raise StudioSolutionMissingError(
                f"Studio Web project {self._project_id} is not part of a solution, "
                "so its solution-scoped resources are unavailable."
            )
        return solution_id

    async def get_project_type_async(self) -> Optional[str]:
        return (await self._get_project_details()).get("projectType")

    async def ensure_coded_project_async(self):
        """Validate that the targeted Studio Web project accepts a Python code push.

        Function projects are created without a configuration file because they
        may hold either Python or TypeScript/JavaScript sources, so they are
        identified by their project type and only rejected once they already
        hold sources of another runtime.
        """
        structure = await self.get_project_structure_async()
        # An empty structure means a never-pushed project: allow the first push.
        if not structure.files and not structure.folders:
            return

        root_file_names = {file.name for file in structure.files}
        if PYTHON_CONFIGURATION_FILE in root_file_names:
            return

        if await self.get_project_type_async() == StudioProjectType.FUNCTION:
            if NODE_CONFIGURATION_FILE in root_file_names:
                raise NonPythonFunctionProjectException()
            return

        raise NonCodedAgentProjectException()

    async def get_project_metadata_async(self) -> Optional[StudioProjectMetadata]:
        structure = await self.get_project_structure_async()

        folder = get_folder_by_name(structure, ".uipath")
        if not folder:
            return None
        try:
            file = next(
                file for file in folder.files if file.name == STUDIO_METADATA_FILE
            )
        except StopIteration:
            return None
        response = await self.download_project_file_async(file)
        return StudioProjectMetadata.model_validate_json(
            response.read().decode("utf-8")
        )

    async def get_resource_builder_metadata(
        self,
    ) -> list[ResourceBuilderMetadataEntry]:
        response = await self.uipath.api_client.request_async(
            "GET",
            url="/studio_/backend/api/resourcebuilder/metadata",
            scoped="org",
        )
        return [
            ResourceBuilderMetadataEntry.model_validate(entry)
            for entry in response.json()
        ]

    async def _get_existing_resources(self) -> List[dict[str, Any]]:
        if self._resources_cache is not None:
            return self._resources_cache

        solution_id = await self._require_solution_id()
        response = await self.uipath.api_client.request_async(
            "GET",
            url=f"/studio_/backend/api/resourcebuilder/solutions/{solution_id}/entities",
            scoped="org",
        )
        resources_data = response.json().get("resources", [])
        self._resources_cache = [
            {"name": r.get("name"), "kind": r.get("kind")} for r in resources_data
        ]
        return self._resources_cache

    async def get_resource_overwrites(self) -> dict[str, ResourceOverwrite]:
        """Get resource overwrites from the solution.

        An entry of a kind this SDK does not know is skipped with a warning, so
        a kind added later does not fail a debug or eval run. A malformed entry
        of a known kind still raises.

        A debug job that carries the overwrites of this project's bindings is not
        asked of Studio at all: those are what Studio would answer with. That
        holds too for a job that names the bindings it answers and carries no
        overwrite for some, or for any, of them.

        Returns:
            dict[str, ResourceOverwrite]: Dict of resource overwrites
        """
        carried = UiPathConfig.debug_resource_overwrites
        binding_keys = UiPathConfig.debug_resource_overwrites_binding_keys
        if carried is not None or binding_keys is not None:
            of_bindings = self._carried_of_bindings(carried or {}, binding_keys)
            if of_bindings is not None:
                logger.info(
                    "Resource overwrites carried by the debug job (%d entries):\n%s",
                    len(of_bindings),
                    json.dumps(of_bindings, indent=2),
                )
                return self._parse_resource_overwrites(
                    self._in_this_sdks_spelling(of_bindings), origin="the debug job"
                )
            logger.info(
                "The resource overwrites the debug job carries do not cover the "
                "project's bindings; asking Studio for them"
            )

        if not os.path.exists(UiPathConfig.bindings_file_path):
            logger.warning(
                "Bindings file not found at %s, no overwrites to fetch from Studio",
                UiPathConfig.bindings_file_path,
            )
            return {}

        with open(UiPathConfig.bindings_file_path, "rb") as f:
            file_content = f.read()

        logger.info(
            "Resource bindings (%s):\n%s",
            UiPathConfig.bindings_file_path,
            file_content.decode(),
        )

        solution_id = await self._require_solution_id()
        tenant_id = os.getenv(ENV_TENANT_ID, None)

        files = [
            (
                "file",
                (
                    os.path.basename(UiPathConfig.bindings_file_path),
                    file_content,
                    "application/json",
                ),
            )
        ]

        response = await self.uipath.api_client.request_async(
            "POST",
            url=f"/studio_/backend/api/resourcebuilder/{solution_id}/binding-overwrites",
            scoped="org",
            headers={HEADER_TENANT_ID: tenant_id},
            files=files,
        )
        data = response.json()

        logger.info(
            "Resource overwrites received for solution %s (%d entries):\n%s",
            solution_id,
            len(data),
            json.dumps(data, indent=2),
        )

        return self._parse_resource_overwrites(data, origin="Studio")

    @staticmethod
    def _carried_of_bindings(
        carried: dict[str, Any], binding_keys: list[str] | None = None
    ) -> dict[str, Any] | None:
        """The carried overwrites of the bindings Studio resolves for this project.

        That is what Studio would answer for the bindings file: entries for
        anything else, a resource the project does not bind for one, are left
        out, as Studio leaves them out. None when the file cannot be read as a
        bindings file, or when one of those bindings has no complete entry, so
        Studio is asked. A project with no bindings file binds nothing.

        A binding with no entry at all is not asked for when ``binding_keys``,
        the bindings the job says it answers, names it: Studio resolved it and
        found no overwrite. A binding that the job does not name is still asked
        for, for example when the project's bindings file is not the one Studio
        resolved.
        """
        if not os.path.exists(UiPathConfig.bindings_file_path):
            return {}

        try:
            with open(UiPathConfig.bindings_file_path, encoding="utf-8") as f:
                bindings = json.load(f)
        except (OSError, ValueError):
            return None

        resources = bindings.get("resources") if isinstance(bindings, dict) else None
        if not isinstance(resources, list):
            return None

        resource_of: dict[str, str] = {}
        for binding in resources:
            if not isinstance(binding, dict):
                return None
            key = _overwrite_key_of(binding)
            if key is not None:
                resource_of[_in_one_type_case(key)] = binding["resource"]

        of_bindings = {
            key: overwrite
            for key, overwrite in carried.items()
            if _in_one_type_case(key) in resource_of
            and _is_complete_overwrite(resource_of[_in_one_type_case(key)], overwrite)
        }
        covered = {_in_one_type_case(key) for key in of_bindings}
        without_overwrite = {_in_one_type_case(key) for key in binding_keys or []} - {
            _in_one_type_case(key) for key in carried
        }
        return of_bindings if covered | without_overwrite >= set(resource_of) else None

    @staticmethod
    def _in_this_sdks_spelling(carried: dict[str, Any]) -> dict[str, Any]:
        """Respell the resource types of the overwrites a debug job carries.

        Studio resolves them for every runtime of the solution, so a type can
        come in another runtime's case ("Connection.<key>"). An entry already in
        this SDK's spelling wins over a respelled one with the same key, and of
        two respelled ones the first wins. The entry left out is logged.
        """
        respelled: dict[str, Any] = {}
        for key, value in carried.items():
            own_spelling = ResourceOverwriteParser.in_this_sdks_spelling(key)
            if own_spelling != key and (
                own_spelling in carried or own_spelling in respelled
            ):
                logger.warning(
                    "Skipping resource overwrite '%s' from the debug job: "
                    "'%s' is already there",
                    key,
                    own_spelling,
                )
                continue
            respelled[own_spelling] = value
        return respelled

    @staticmethod
    def _parse_resource_overwrites(
        data: dict[str, Any], origin: str
    ) -> dict[str, ResourceOverwrite]:
        overwrites: dict[str, ResourceOverwrite] = {}
        for key, value in data.items():
            if not ResourceOverwriteParser.knows(key):
                logger.warning(
                    "Skipping resource overwrite '%s' from %s: unknown kind '%s'",
                    key,
                    origin,
                    key.split(".")[0],
                )
                continue
            overwrites[key] = ResourceOverwriteParser.parse(key, value)
        return overwrites

    async def create_virtual_resource(
        self, virtual_resource_request: VirtualResourceRequest
    ) -> VirtualResourceResult:
        """Create a virtual resource, or report UNCHANGED if already present.

        Returns UNCHANGED when the same name+kind already exists in the
        solution. Name collisions with a different kind are not checked
        client-side — they surface as a server error via EnrichedException.
        """
        name = virtual_resource_request.name
        kind = virtual_resource_request.kind
        existing_resources = await self._get_existing_resources()

        if any(r["name"] == name and r["kind"] == kind for r in existing_resources):
            return VirtualResourceResult(status=Status.UNCHANGED)

        solution_id = await self._require_solution_id()
        response = await self._request_resource_write(
            "POST",
            url=f"/studio_/backend/api/resourcebuilder/solutions/{solution_id}/resources/virtual",
            json=virtual_resource_request.model_dump(exclude_none=True),
            headers=self._lock_headers(),
        )
        resource_key = response.json()["key"]
        await self._update_resource_specs(resource_key, new_specs={"name": name})

        if self._resources_cache is not None:
            self._resources_cache.append({"name": name, "kind": kind})

        return VirtualResourceResult(status=Status.ADDED)

    async def create_referenced_resource(
        self, referenced_resource_request: ReferencedResourceRequest
    ) -> ReferencedResourceResponse:
        """Create a referenced resource.

        Args:
            referenced_resource_request: The referenced resource request details

        Returns:
            ReferencedResourceResponse: Serialized response with status, resource details, and saved flag
        """
        tenant_id = os.getenv(ENV_TENANT_ID, None)

        solution_id = await self._require_solution_id()
        response = await self._request_resource_write(
            "POST",
            url=f"/studio_/backend/api/resourcebuilder/solutions/{solution_id}/resources/reference",
            json=referenced_resource_request.model_dump(
                by_alias=True, exclude_none=True
            ),
            headers={HEADER_TENANT_ID: tenant_id, **self._lock_headers()},
        )

        return ReferencedResourceResponse.model_validate(response.json())

    async def _update_resource_specs(
        self, resource_key: str, new_specs: dict[str, Any]
    ):
        solution_id = await self._require_solution_id()
        tenant_id = os.getenv(ENV_TENANT_ID, None)

        await self._request_resource_write(
            "PATCH",
            url=f"/studio_/backend/api/resourcebuilder/solutions/{solution_id}/resources/{resource_key}/configuration",
            json=new_specs,
            headers={HEADER_TENANT_ID: tenant_id, **self._lock_headers()},
        )

    @traced(name="get_project_structure", run_type="uipath")
    async def get_project_structure_async(
        self, force: bool = False
    ) -> ProjectStructure:
        """Retrieve the project's file structure from UiPath Cloud.

        Makes an API call to fetch the complete file structure of a project,
        including all files and folders. The response is validated against
        the ProjectStructure model. Results are cached unless force is True.

        Args:
            force: If True, bypass cache and fetch fresh data from the API

        Returns:
            ProjectStructure: The complete project structure

        Raises:
            EnrichedException: If the request fails with a non-2xx status,
                including 404 when the project (or the base URL) is wrong.
        """
        if not force and self._project_structure_cache is not None:
            return self._project_structure_cache

        # A 404 propagates: Studio Web now creates project.uiproj with every project.
        response = await self.uipath.api_client.request_async(
            "GET",
            url=f"{self.file_operations_base_url}/Structure",
            scoped="org",
        )
        self._project_structure_cache = ProjectStructure.model_validate(response.json())
        return self._project_structure_cache

    @traced(name="create_folder", run_type="uipath")
    @with_lock_retry
    async def create_folder_async(
        self,
        folder_name: str,
        parent_id: Optional[str] = None,
        headers: Optional[dict[str, Any]] = None,
    ) -> str:
        """Create a folder in the project.

        Args:
            folder_name: Name of the folder to create
            parent_id: Optional parent folder ID
            headers: HTTP headers (automatically injected by decorator)

        Returns:
            str: The created folder ID
        """
        data = {"name": folder_name}
        if parent_id:
            data["parent_id"] = parent_id
        response = await self.uipath.api_client.request_async(
            "POST",
            url=f"{self.file_operations_base_url}/Folder",
            scoped="org",
            json=data,
            headers=headers or {},
        )
        return response.json()

    @traced(name="download_file", run_type="uipath")
    async def download_file_async(self, file_id: str) -> Any:
        response = await self.uipath.api_client.request_async(
            "GET",
            url=f"{self.file_operations_base_url}/File/{file_id}",
            scoped="org",
        )
        return response

    @traced(name="download_file", run_type="uipath")
    async def download_project_file_async(self, file: ProjectFile) -> Any:
        response = await self.uipath.api_client.request_async(
            "GET",
            url=f"{self.file_operations_base_url}/File/{file.id}",
            scoped="org",
        )
        return response

    @traced(name="upload_file", run_type="uipath")
    @with_lock_retry
    async def upload_file_async(
        self,
        *,
        local_file_path: Optional[str] = None,
        file_content: Optional[str | bytes] = None,
        file_name: str,
        folder: Optional[ProjectFolder] = None,
        remote_file: Optional[ProjectFile] = None,
        headers: Optional[dict[str, Any]] = None,
    ) -> tuple[str, str]:
        if local_file_path:
            with open(local_file_path, "rb") as f:
                file_content = f.read()
        files_data = {"file": (file_name, file_content, "application/octet-stream")}

        if remote_file:
            # File exists in source_code folder, use PUT to update
            response = await self.uipath.api_client.request_async(
                "PUT",
                files=files_data,
                url=f"{self.file_operations_base_url}/File/{remote_file.id}",
                scoped="org",
                headers=headers or {},
            )
            action = "Updated"
        else:
            response = await self.uipath.api_client.request_async(
                "POST",
                url=f"{self.file_operations_base_url}/File",
                data={"parentId": folder.id} if folder else None,
                files=files_data,
                scoped="org",
                headers=headers or {},
            )
            action = "Uploaded"

        # response contains only the uploaded file identifier
        return response.json(), action

    @traced(name="delete_file", run_type="uipath")
    @with_lock_retry
    async def delete_item_async(
        self,
        item_id: str,
        headers: Optional[dict[str, Any]] = None,
    ) -> None:
        await self.uipath.api_client.request_async(
            "DELETE",
            url=f"{self.file_operations_base_url}/Delete/{item_id}",
            scoped="org",
            headers=headers or {},
        )

    def _resolve_content_and_filename(
        self,
        *,
        content_string: Optional[str],
        content_file_path: Optional[str],
        file_name: Optional[str] = None,
        modified: bool = False,
    ) -> tuple[bytes, Optional[str]]:
        """Resolve multipart content bytes and filename for a resource.

        Args:
            content_string: Inline content as a string.
            content_file_path: Path to a local file to read if inline content is not provided.
            file_name: Explicit filename to use when adding a new resource.

        Returns:
            A tuple of (content_bytes, filename).

        Raises:
            FileNotFoundError: If a provided file path does not exist.
            ValueError: If a filename cannot be determined.
        """
        content_bytes: bytes = b""
        resolved_name: Optional[str] = None
        if content_string is not None:
            content_bytes = content_string.encode("utf-8")
        elif content_file_path:
            if os.path.exists(content_file_path):
                with open(content_file_path, "rb") as f:
                    content_bytes = f.read()
            else:
                raise FileNotFoundError(f"File not found: {content_file_path}")

        if file_name:
            resolved_name = file_name
        elif content_file_path:
            resolved_name = os.path.basename(content_file_path)
        elif not modified:
            raise ValueError(
                "Unable to determine filename for multipart upload. "
                "When providing inline content (content_string), you must also provide file_name. "
                "Alternatively, set content_file_path so the filename can be inferred. "
                f"Received file_name={file_name!r}, content_file_path={content_file_path!r}."
            )

        return content_bytes, resolved_name

    @traced(name="synchronize_files", run_type="uipath")
    @with_lock_retry
    async def perform_structural_migration_async(
        self,
        structural_migration: StructuralMigration,
        headers: Optional[dict[str, Any]] = None,
    ) -> Any:
        """Perform structural migration of project files.

        Args:
            structural_migration: The structural migration data containing deleted and added resources
            headers: HTTP headers (automatically injected by decorator)

        Returns:
            Any: The API response
        """
        files: Any = []
        deleted_resources_json = json.dumps(structural_migration.deleted_resources)

        files.append(
            (
                "DeletedResources",
                (None, deleted_resources_json),
            )
        )
        for i, added_resource in enumerate(structural_migration.added_resources):
            content_bytes, filename = self._resolve_content_and_filename(
                content_string=added_resource.content_string,
                content_file_path=added_resource.content_file_path,
                file_name=added_resource.file_name,
            )

            files.append((f"AddedResources[{i}].Content", (filename, content_bytes)))

            if added_resource.parent_path:
                files.append(
                    (
                        f"AddedResources[{i}].ParentPath",
                        (None, added_resource.parent_path),
                    )
                )

        for i, modified_resource in enumerate(structural_migration.modified_resources):
            content_bytes, _ = self._resolve_content_and_filename(
                content_string=modified_resource.content_string,
                content_file_path=modified_resource.content_file_path,
                modified=True,
            )

            files.append((f"ModifiedResources[{i}].Content", content_bytes))
            files.append(
                (
                    f"ModifiedResources[{i}].Id",
                    (None, modified_resource.id),
                )
            )
        response = await self.uipath.api_client.request_async(
            "POST",
            url=f"{self.file_operations_base_url}/StructuralMigration",
            scoped="org",
            files=files,
            headers=headers or {},
        )

        return response

    async def _retrieve_lock(self) -> LockInfo:
        response = await self.uipath.api_client.request_async(
            "GET",
            url=f"{self._lock_operations_base_url}",
            scoped="org",
        )
        return LockInfo.model_validate(response.json())
