import hashlib
import json
import logging
import os
import re
import tomllib
from enum import IntEnum
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Literal, Optional, Tuple
from urllib.parse import urlsplit

import anyio
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from uipath._cli.models.uipath_json_schema import PackOptions, UiPathJsonConfig
from uipath.platform.common import UiPathConfig
from uipath.platform.constants import (
    LEGACY_EVAL_FOLDER,
    PYTHON_CONFIGURATION_FILE,
    UIPATH_CONFIG_FILE,
)

from .._utils._console import ConsoleLogger
from ._constants import is_binary_file
from ._studio_project import (
    ProjectFile,
    ProjectFolder,
    StudioClient,
    get_folder_by_name,
)

logger = logging.getLogger(__name__)


def resolve_existing_project_id(directory: str = ".") -> Optional[str]:
    """Return an already-established project id for this project, if any.

    Checks the Studio Web project env var first, then falls back to the legacy
    ``ProjectKey`` stored in ``.uipath/.telemetry.json``. Returns ``None`` when
    neither is present.

    Args:
        directory: The project root directory to look for the telemetry file in.
    """
    from ...telemetry._constants import _PROJECT_KEY, _TELEMETRY_CONFIG_FILE

    if project_id := UiPathConfig.project_id:
        return project_id

    telemetry_file = os.path.join(directory, ".uipath", _TELEMETRY_CONFIG_FILE)
    if os.path.exists(telemetry_file):
        try:
            with open(telemetry_file, "r") as f:
                telemetry_data = json.load(f)
                if project_id := telemetry_data.get(_PROJECT_KEY):
                    return project_id
        except (json.JSONDecodeError, IOError):
            pass

    return None


class Severity(IntEnum):
    LOG = 0
    WARNING = 1


class UpdateEvent(BaseModel):
    """Update about a file operation in progress."""

    file_path: str
    status: Literal[
        "downloading",
        "updated",
        "skipped",
        "up_to_date",
        "downloaded",
        "uploading",
        "updating",
        "deleting",
        "created_folder",
    ]
    message: str
    severity: Severity = Field(default=Severity.LOG)


class ProjectPullError(Exception):
    """Exception raised when pulling a project fails."""

    def __init__(self, project_id: str, message: str = "Failed to pull UiPath project"):
        self.project_id = project_id
        self.message = message
        super().__init__(self.message)


class FileInfo(BaseModel):
    """Information about a file to be included in the project.

    Attributes:
        file_path: The absolute path to the file
        relative_path: The path relative to the project root
        is_binary: Whether the file should be treated as binary
    """

    file_name: str
    file_path: str
    relative_path: str
    is_binary: bool


console = ConsoleLogger()


def get_project_config(directory: str) -> dict[str, Any]:
    """Retrieve and combine project configuration from uipath.json and pyproject.toml.

    Args:
        directory: The root directory containing the configuration files

    Returns:
        dict[str, str]: Combined configuration including project name, description,
            entry points, version, and authors

    Raises:
        SystemExit: If required configuration files are missing or invalid
    """
    config_path = os.path.join(directory, UIPATH_CONFIG_FILE)
    toml_path = os.path.join(directory, PYTHON_CONFIGURATION_FILE)

    if not os.path.isfile(config_path):
        console.error("uipath.json not found, please run `uipath init`.")
    if not os.path.isfile(toml_path):
        console.error("pyproject.toml not found.")

    with open(config_path, "r") as config_file:
        try:
            config_data = TypeAdapter(UiPathJsonConfig).validate_python(
                json.load(config_file)
            )
        except json.JSONDecodeError as e:
            console.error(f"uipath.json is not valid JSON. {e}")
        except ValidationError as e:
            reasons = "; ".join(
                f"{'.'.join(str(part) for part in reason['loc'])}: {reason['msg']}"
                for reason in e.errors()
            )
            console.error(f"uipath.json is not valid. {reasons}")

    toml_data = read_toml_project(toml_path)

    return {
        "project_name": toml_data["name"],
        "description": toml_data["description"],
        "version": toml_data["version"],
        "authors": toml_data["authors"],
        "dependencies": toml_data.get("dependencies", {}),
        "requires-python": toml_data.get("requires-python", None),
        "packOptions": config_data.pack_options or {},
    }


def validate_project_files(directory: str) -> None:
    required_files = [
        UiPathConfig.bindings_file_path,
        UiPathConfig.entry_points_file_path,
    ]

    missing_files = []
    for file_path in required_files:
        if not os.path.isfile(os.path.join(directory, str(file_path))):
            missing_files.append(f"'{file_path}'")

    if missing_files:
        missing_str = ", ".join(missing_files)
        console.error(
            f"Missing required files: {missing_str}. Please run 'uipath init'."
        )


def validate_config(config: dict[str, str]) -> None:
    """Validate the combined project configuration.

    Checks for required fields and invalid characters in project name and description.

    Args:
        config: The combined configuration dictionary from uipath.json and pyproject.toml

    Raises:
        SystemExit: If validation fails for any required field or contains invalid characters
    """
    if not config["project_name"] or config["project_name"].strip() == "":
        console.error(
            "Project name cannot be empty. Please specify a name in pyproject.toml."
        )

    if not config["description"] or config["description"].strip() == "":
        console.error(
            "Project description cannot be empty. Please specify a description in pyproject.toml."
        )

    if not config["authors"] or config["authors"].strip() == "":
        console.error(
            'Project authors cannot be empty. Please specify authors in pyproject.toml:\n    authors = [{ name = "John Doe" }]'
        )

    if not config["requires-python"] or config["requires-python"].strip() == "":
        console.error(
            "'requires-python' field cannot be empty. Please specify it in pyproject.toml:  requires-python = \">=3.11\""
        )

    invalid_chars = ["&", "<", ">", '"', "'", ";"]
    for char in invalid_chars:
        if char in config["description"]:
            console.error(f"Project description contains invalid character: '{char}'")

    invalid_chars += [" "]
    for char in invalid_chars:
        if char in config["project_name"]:
            console.error(f"Project name contains invalid character: '{char}'")


def validate_config_structure(config_data: dict[str, Any]) -> None:
    """Validate the structure of uipath.json configuration.

    Args:
        config_data: The raw configuration data from uipath.json

    Raises:
        SystemExit: If required fields are missing from the configuration
    """
    required_fields = ["entryPoints"]
    for field in required_fields:
        if field not in config_data:
            console.error(f"uipath.json is missing the required field: {field}.")


def ensure_config_file(directory: str) -> None:
    """Check if uipath.json exists in the specified directory.

    Args:
        directory: The directory to check for uipath.json

    Raises:
        SystemExit: If uipath.json is not found in the directory
    """
    if not os.path.isfile(os.path.join(directory, UIPATH_CONFIG_FILE)):
        console.error(
            "uipath.json not found. Please run `uipath init` in the project directory."
        )


def extract_dependencies_from_toml(project_data: Dict[str, Any]) -> Dict[str, str]:
    """Extract and parse dependencies from pyproject.toml project data.

    Args:
        project_data: The "project" section from pyproject.toml

    Returns:
        Dictionary mapping package names to version specifiers
    """
    dependencies: dict[str, str] = {}

    if "dependencies" not in project_data:
        return dependencies

    deps_list = project_data["dependencies"]
    if not isinstance(deps_list, list):
        console.warning("dependencies should be a list in pyproject.toml")
        return dependencies

    for dep in deps_list:
        if not isinstance(dep, str):
            console.warning(f"Skipping non-string dependency: {dep}")
            continue

        try:
            name, version_spec = parse_dependency_string(dep)
            if name:  # Only add if we got a valid name
                dependencies[name] = version_spec
        except Exception as e:
            console.warning(f"Failed to parse dependency '{dep}': {e}")
            continue

    return dependencies


def parse_dependency_string(dependency: str) -> Tuple[str, str]:
    """Parse a dependency string into package name and version specifier.

    Handles PEP 508 dependency specifications including:
    - Simple names: "requests"
    - Version specifiers: "requests>=2.28.0"
    - Complex specifiers: "requests>=2.28.0,<3.0.0"
    - Extras: "requests[security]>=2.28.0"
    - Environment markers: "requests>=2.28.0; python_version>='3.8'"

    Args:
        dependency: Raw dependency string from pyproject.toml

    Returns:
        Tuple of (package_name, version_specifier)

    Examples:
        "requests" -> ("requests", "*")
        "requests>=2.28.0" -> ("requests", ">=2.28.0")
        "requests>=2.28.0,<3.0.0" -> ("requests", ">=2.28.0,<3.0.0")
        "requests[security]>=2.28.0" -> ("requests", ">=2.28.0")
    """
    # Remove whitespace
    dependency = dependency.strip()

    # Handle environment markers (everything after semicolon)
    if ";" in dependency:
        dependency = dependency.split(";")[0].strip()

    # Pattern to match package name with optional extras and version specifiers
    # Matches: package_name[extras] version_specs
    pattern = r"^([a-zA-Z0-9]([a-zA-Z0-9._-]*[a-zA-Z0-9])?)(\[[^\]]+\])?(.*)"
    match = re.match(pattern, dependency)

    if not match:
        # Fallback for edge cases
        return dependency, "*"

    package_name = match.group(1)
    version_part = match.group(4).strip() if match.group(4) else ""

    # If no version specifier, return wildcard
    if not version_part:
        return package_name, "*"

    # Clean up version specifier
    version_spec = version_part.strip()

    # Validate that version specifier starts with a valid operator
    valid_operators = [">=", "<=", "==", "!=", "~=", ">", "<"]
    if not any(version_spec.startswith(op) for op in valid_operators):
        # If it doesn't start with an operator, treat as exact version
        if version_spec:
            version_spec = f"=={version_spec}"
        else:
            version_spec = "*"

    return package_name, version_spec


def read_toml_project(file_path: str) -> dict[str, Any]:
    """Read and parse pyproject.toml file with improved error handling and validation.

    Args:
        file_path: Path to pyproject.toml file

    Returns:
        Dictionary containing project metadata and dependencies
    """
    try:
        with open(file_path, "rb") as f:
            content = tomllib.load(f)
    except Exception as e:
        console.error(f"Failed to read or parse pyproject.toml: {e}")

    # Validate required sections
    if "project" not in content:
        console.error("pyproject.toml is missing the required field: project.")

    project = content["project"]

    # Validate required fields with better error messages
    required_fields = {
        "name": "Project name is required in pyproject.toml",
        "description": "Project description is required in pyproject.toml",
        "version": "Project version is required in pyproject.toml",
    }

    for field, error_msg in required_fields.items():
        if field not in project:
            console.error(
                f"pyproject.toml is missing the required field: project.{field}. {error_msg}"
            )

        # Check for empty values only if field exists
        if field in project and (
            not project[field]
            or (isinstance(project[field], str) and not project[field].strip())
        ):
            console.error(
                f"Project {field} cannot be empty. Please specify a {field} in pyproject.toml."
            )

    # Extract author information safely
    authors = project.get("authors", [])
    author_name = ""

    if authors and isinstance(authors, list) and len(authors) > 0:
        first_author = authors[0]
        if isinstance(first_author, dict):
            author_name = first_author.get("name", "")
        elif isinstance(first_author, str):
            # Handle case where authors is a list of strings
            author_name = first_author

    # Extract dependencies with improved parsing
    dependencies = extract_dependencies_from_toml(project)

    return {
        "name": project["name"].strip(),
        "description": project["description"].strip(),
        "version": project["version"].strip(),
        "authors": author_name.strip(),
        "dependencies": dependencies,
        "requires-python": project.get("requires-python", "").strip(),
    }


class UvConfigCredentialsError(ValueError):
    """Raised when a uv.toml about to be packaged carries credentials in a URL."""


def _urls_with_credentials(value: object, redacted: list[str]) -> None:
    """Collect every URL in a parsed TOML value that embeds a username or password."""
    if isinstance(value, dict):
        for item in value.values():
            _urls_with_credentials(item, redacted)
    elif isinstance(value, list):
        for item in value:
            _urls_with_credentials(item, redacted)
    elif isinstance(value, str) and "://" in value:
        parts = urlsplit(value)
        if parts.username or parts.password:
            host = parts.hostname or ""
            redacted.append(f"{parts.scheme}://***@{host}{parts.path}")


def reject_credentials_in_uv_config(path: str) -> None:
    """Refuse to package a uv.toml that would ship credentials.

    uv accepts index and find-links URLs with inline userinfo, and a package
    is downloadable by everyone who can see it in Orchestrator. uv reads the
    same credentials from the keyring or from UV_INDEX_<NAME>_USERNAME and
    UV_INDEX_<NAME>_PASSWORD, which stay on the machine that runs it.

    Args:
        path: The uv.toml about to be packaged

    Raises:
        UvConfigCredentialsError: If any URL in the file carries a username or password
    """
    with open(path, "rb") as f:
        data = tomllib.load(f)
    redacted: list[str] = []
    _urls_with_credentials(data, redacted)
    if redacted:
        raise UvConfigCredentialsError(
            "uv.toml carries credentials in "
            + ", ".join(redacted)
            + " and would ship them inside the package. Move them to the keyring or "
            "to UV_INDEX_<NAME>_USERNAME / UV_INDEX_<NAME>_PASSWORD, or exclude the "
            "file with packOptions.filesExcluded."
        )


def files_to_include(
    pack_options: Optional[PackOptions],
    directory: str,
    include_uv_lock: bool = True,
    directories_to_ignore: list[str] | None = None,
) -> tuple[list[FileInfo], list[str]]:
    """Get list of files to include in the project based on configuration.

    Walks through the directory tree and identifies files to include based on extensions
    and explicit inclusion rules. Skips virtual environments and hidden directories.

    Args:
        pack_options: File handling settings
        directory: Root directory to search for files
        include_uv_lock: Whether to include uv.lock file
        directories_to_ignore: List of directories to ignore

    Returns:
        tuple[list[FileInfo], list[str]]: Tuple of (included files, skipped file paths)
    """
    file_extensions_included = [".py", ".mermaid", ".json", ".yaml", ".yml", ".md"]
    files_included = [PYTHON_CONFIGURATION_FILE]
    files_excluded = []

    if directories_to_ignore is None:
        directories_to_ignore = []
    if include_uv_lock:
        # uv.toml shapes the lock (resolution mode, exclude-newer, indexes) and
        # the robot validates uv.lock against it on `uv sync --locked`, so the
        # two travel together. A project without the file is unaffected.
        files_included += ["uv.lock", "uv.toml"]
    if pack_options is not None:
        if pack_options.file_extensions_included:
            file_extensions_included.extend(pack_options.file_extensions_included)
        if pack_options.files_included:
            files_included.extend(pack_options.files_included)
        if pack_options.files_excluded:
            files_excluded.extend(pack_options.files_excluded)
        if pack_options.directories_excluded:
            directories_to_ignore.extend(pack_options.directories_excluded)

    def is_venv_dir(d: str) -> bool:
        """Check if a directory is a Python virtual environment.

        Args:
            d: Directory path to check

        Returns:
            bool: True if directory is a virtual environment, False otherwise
        """
        return (
            os.path.exists(os.path.join(d, "Scripts", "activate"))
            if os.name == "nt"
            else os.path.exists(os.path.join(d, "bin", "activate"))
        )

    extra_files: list[FileInfo] = []
    skipped_files: list[str] = []

    # Walk through directory and return all files in the allowlist
    for root, dirs, files in os.walk(directory):
        # Determine if we're in the root evals folder
        root_rel_path = os.path.relpath(root, directory)
        normalized_root_rel_path = root_rel_path.replace(os.sep, "/")
        is_root_evals_folder = normalized_root_rel_path == LEGACY_EVAL_FOLDER

        # Whether this directory is only being walked because an explicit
        # `files_included` entry lives under a dot/venv ancestor. In that case
        # files here must NOT be picked up merely because their extension is on
        # the allowlist -- that would leak unrelated hidden/venv contents (e.g.
        # `.config/secrets.json`). Only explicitly-listed files are packed here.
        root_under_pruned_dir = False
        ancestor = root
        while os.path.normpath(ancestor) != os.path.normpath(directory):
            if os.path.basename(ancestor).startswith(".") or is_venv_dir(ancestor):
                root_under_pruned_dir = True
                break
            ancestor = os.path.dirname(ancestor)

        # Skip directories that start with . or are a venv or are excluded,
        # unless an explicit `files_included` entry lives under them.
        included_dirs = []
        for d in dirs:
            dir_path = os.path.join(root, d)
            dir_rel_path = os.path.relpath(dir_path, directory)
            normalized_dir_rel_path = dir_rel_path.replace(os.sep, "/")

            if d.startswith(".") or is_venv_dir(dir_path):
                # Dot/venv directories are pruned by default, but still descend
                # when an always-include path lives under them so that
                # `packOptions.filesIncluded` entries are honored.
                has_included_descendant = any(
                    included == normalized_dir_rel_path
                    or included.startswith(normalized_dir_rel_path + "/")
                    for included in files_included
                )
                if not has_included_descendant:
                    continue

            # Check exclusion: by dirname (for root level) or by relative path
            should_exclude_dir = (
                (
                    (
                        d in directories_to_ignore and normalized_dir_rel_path == d
                    )  # name match for root level only
                    or normalized_dir_rel_path
                    in directories_to_ignore  # path match for nested directories
                )
                if directories_to_ignore is not None
                else False
            )

            if not should_exclude_dir:
                included_dirs.append(d)

        dirs[:] = included_dirs
        for file in files:
            file_extension = os.path.splitext(file)[1].lower()
            file_path = os.path.join(root, file)
            file_name = os.path.basename(file_path)
            rel_path = os.path.relpath(file_path, directory)

            # Normalize the path
            normalized_rel_path = rel_path.replace(os.sep, "/")

            # A file is explicitly requested when its project-relative path
            # matches a `files_included` entry. Root-level entries are bare
            # filenames, which already equal `normalized_rel_path` there, so a
            # single membership check covers both the base-directory filename
            # case and the nested relative-path case.
            explicitly_included = normalized_rel_path in files_included

            # Hidden files are excluded by default, but an explicit
            # `packOptions.filesIncluded` entry must still be honored.
            if file.startswith(".") and not explicitly_included:
                continue

            # Skip files in the root evals folder (but allow eval-set and evaluators subdirectories)
            if is_root_evals_folder:
                skipped_files.append(normalized_rel_path)
                continue

            # Check inclusion: by extension (only for visible files that are not
            # under a pruned dot/venv directory), or when the file is explicitly
            # listed by filename / relative path.
            should_include = (
                not file.startswith(".")
                and not root_under_pruned_dir
                and file_extension in file_extensions_included
            ) or explicitly_included

            # Check exclusion: by filename (for base directory only) or by relative path
            should_exclude = (
                (
                    file in files_excluded and normalized_rel_path == file
                )  # filename match for base directory only
                or normalized_rel_path
                in files_excluded  # path match for subdirectories
            )

            if should_include and not should_exclude:
                extra_files.append(
                    FileInfo(
                        file_name=file_name,
                        file_path=file_path,
                        relative_path=rel_path,
                        is_binary=is_binary_file(file_extension),
                    )
                )
    for packaged in extra_files:
        if packaged.relative_path.replace("\\", "/") == "uv.toml":
            reject_credentials_in_uv_config(packaged.file_path)

    return extra_files, skipped_files


def compute_normalized_hash(content: str) -> str:
    """Compute hash of normalized content.

    Args:
        content: Content to hash

    Returns:
        str: SHA256 hash of the normalized content
    """
    try:
        # Try to parse as JSON to handle formatting
        json_content = json.loads(content)
        normalized = json.dumps(json_content, indent=2)
    except json.JSONDecodeError:
        # Not JSON, normalize line endings
        normalized = content.replace("\r\n", "\n").replace("\r", "\n")

    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def collect_files_from_folder(
    folder: ProjectFolder, base_path: str, files_dict: Dict[str, ProjectFile]
) -> None:
    """Recursively collect all files from a folder and its subfolders.

    Args:
        folder: The folder to collect files from
        base_path: Base path for file paths
        files_dict: Dictionary to store collected files
    """
    # Add files from current folder
    for file in folder.files:
        file_path = os.path.join(base_path, file.name)
        files_dict[file_path] = file

    # Recursively process subfolders
    for subfolder in folder.folders:
        subfolder_path = os.path.join(base_path, subfolder.name)
        collect_files_from_folder(subfolder, subfolder_path, files_dict)


async def pull_project(
    project_id: str,
    download_configuration: dict[str | None, Path],
    studio_client: StudioClient,
) -> AsyncIterator[UpdateEvent]:
    """Pull project files.

    Yields:
        FileOperationUpdate: Progress updates for each file operation
    """
    try:
        structure = await studio_client.get_project_structure_async()
        for source_key, destination in download_configuration.items():
            source_folder = get_folder_by_name(structure, source_key)
            if source_folder:
                async for update in download_folder_files(
                    studio_client, source_folder, destination
                ):
                    yield update
            else:
                logger.warning(f"No '{source_key}' folder found in remote project")
    except Exception as e:
        raise ProjectPullError(project_id) from e


async def download_folder_files(
    studio_client: StudioClient,
    folder: ProjectFolder,
    base_path: Path,
) -> AsyncIterator[UpdateEvent]:
    """Download files from a folder recursively, yielding progress updates.

    Args:
        studio_client: Studio client
        folder: The folder to download files from
        base_path: Base path for local file storage

    Yields:
        FileOperationUpdate: Progress updates for each file operation
    """
    files_dict: Dict[str, ProjectFile] = {}
    collect_files_from_folder(folder, "", files_dict)

    for file_path, remote_file in files_dict.items():
        local_path = anyio.Path(base_path / file_path)
        await local_path.parent.mkdir(parents=True, exist_ok=True)

        response = await studio_client.download_project_file_async(remote_file)
        remote_content = response.read().decode("utf-8")
        remote_hash = compute_normalized_hash(remote_content)

        if await local_path.exists():
            local_content = await local_path.read_text(encoding="utf-8")
            local_hash = compute_normalized_hash(local_content)

            if local_hash != remote_hash:
                await local_path.write_text(
                    remote_content, encoding="utf-8", newline="\n"
                )

                yield UpdateEvent(
                    file_path=file_path,
                    status="updated",
                    message=f"Updated '{file_path}'",
                )
            else:
                yield UpdateEvent(
                    file_path=file_path,
                    status="up_to_date",
                    message=f"File '{file_path}' is up to date",
                )
        else:
            await local_path.write_text(remote_content, encoding="utf-8", newline="\n")

            yield UpdateEvent(
                file_path=file_path,
                status="downloaded",
                message=f"Downloaded '{file_path}'",
            )
