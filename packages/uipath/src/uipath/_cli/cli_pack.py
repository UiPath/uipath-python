import json
import os
import uuid
import zipfile
from contextlib import nullcontext
from string import Template
from xml.sax.saxutils import escape

import click
from pydantic import TypeAdapter

from uipath._cli.models.runtime_schema import Bindings, EntryPoint, EntryPoints
from uipath._cli.models.uipath_json_schema import UiPathJsonConfig
from uipath.eval.constants import EVALS_FOLDER, LEGACY_EVAL_FOLDER
from uipath.platform.common import UiPathConfig
from uipath.platform.constants import (
    ENTRY_POINTS_FILE,
    PYTHON_CONFIGURATION_FILE,
    UIPATH_BINDINGS_FILE,
    UIPATH_CONFIG_FILE,
)

from ._telemetry import track_command
from ._utils._common import determine_project_type
from ._utils._console import ConsoleLogger
from ._utils._project_files import (
    FileInfo,
    ensure_config_file,
    files_to_include,
    get_project_config,
    read_toml_project,
    resolve_existing_project_id,
    validate_config,
)
from ._utils._uv_helpers import uv_lock_for_package

console = ConsoleLogger()

schema = "https://cloud.uipath.com/draft/2024-12/entry-point"

pack_options_spec_url = "https://github.com/UiPath/uipath-python/blob/main/packages/uipath/specs/uipath.spec.md#4-packoptions"


class PackageMetadataConflictError(Exception):
    """Raised when project files would be packaged over generated package metadata."""


def get_project_version(directory):
    toml_path = os.path.join(directory, PYTHON_CONFIGURATION_FILE)
    if not os.path.exists(toml_path):
        console.warning("pyproject.toml not found. Using default version 0.0.1")
        return "0.0.1"
    toml_data = read_toml_project(toml_path)
    return toml_data["version"]


def validate_config_structure(config_data):
    required_fields = ["entryPoints"]
    for field in required_fields:
        if field not in config_data:
            console.error(f"uipath.json is missing the required field: {field}.")


def generate_operate_file(
    entrypoints: list[EntryPoint],
    config: UiPathJsonConfig,
    dependencies=None,
    directory: str = ".",
):
    if not entrypoints:
        raise ValueError(
            "No entry points found in entry-points.json. Please run 'uipath init' to generate valid entry points."
        )

    # prefer id from uipath.json; fall back to the legacy
    # .telemetry.json or SW project id.
    if config.id:
        try:
            uuid.UUID(config.id)
        except ValueError:
            console.error(f"uipath.json 'id' must be a valid GUID, got '{config.id}'.")

    project_id = (
        config.id or resolve_existing_project_id(directory) or str(uuid.uuid4())
    )

    project_type = determine_project_type(entrypoints)
    first_entry = entrypoints[0]

    operate_json_data = {
        "$schema": schema,
        "projectId": project_id,
        "main": first_entry.file_path,
        "contentType": project_type,
        "targetFramework": "Portable",
        "targetRuntime": "python",
        "runtimeOptions": {
            "requiresUserInteraction": False,
            "isAttended": False,
            "isConversational": config.runtime_options.is_conversational,
        },
    }

    if dependencies:
        operate_json_data["dependencies"] = dependencies

    if config.internal_attributes:
        operate_json_data["internalAttributes"] = config.internal_attributes

    return operate_json_data


def generate_entrypoints_file(entrypoints: list[EntryPoint]):
    entrypoint_json_data = {
        "$schema": schema,
        "$id": ENTRY_POINTS_FILE,
        "entryPoints": [
            ep.model_dump(by_alias=True, exclude_none=True) for ep in entrypoints
        ],
    }

    return entrypoint_json_data


def generate_bindings_content() -> Bindings:
    return Bindings(
        version="2.0",
        resources=[],
    )


def generate_content_types_content():
    templates_path = os.path.join(
        os.path.dirname(__file__), "_templates", "[Content_Types].xml.template"
    )
    with open(templates_path, "r") as file:
        content_types_content = file.read()
    return content_types_content


def generate_nuspec_content(projectName, packageVersion, description, authors):
    variables = {
        "packageName": projectName,
        "packageVersion": packageVersion,
        "description": escape(description),
        "authors": escape(authors),
    }
    templates_path = os.path.join(
        os.path.dirname(__file__), "_templates", "package.nuspec.template"
    )
    with open(templates_path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    return Template(content).substitute(variables)


def generate_rels_content(nuspecPath, psmdcpPath):
    # /package/services/metadata/core-properties/254324ccede240e093a925f0231429a0.psmdcp
    templates_path = os.path.join(
        os.path.dirname(__file__), "_templates", ".rels.template"
    )
    nuspecId = "R" + str(uuid.uuid4()).replace("-", "")[:16]
    psmdcpId = "R" + str(uuid.uuid4()).replace("-", "")[:16]
    variables = {
        "nuspecPath": nuspecPath,
        "nuspecId": nuspecId,
        "psmdcpPath": psmdcpPath,
        "psmdcpId": psmdcpId,
    }
    with open(templates_path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    return Template(content).substitute(variables)


def generate_psmdcp_content(projectName, version, description, authors):
    templates_path = os.path.join(
        os.path.dirname(__file__), "_templates", ".psmdcp.template"
    )

    token = str(uuid.uuid4()).replace("-", "")[:32]
    random_file_name = f"{uuid.uuid4().hex[:16]}.psmdcp"
    variables = {
        "creator": escape(authors),
        "description": escape(description),
        "packageVersion": version,
        "projectName": projectName,
        "publicKeyToken": token,
    }
    with open(templates_path, "r", encoding="utf-8-sig") as f:
        content = f.read()

    return [random_file_name, Template(content).substitute(variables)]


def generate_package_descriptor_content(entrypoints: list[EntryPoint]):
    files = {
        "operate.json": "content/operate.json",
        ENTRY_POINTS_FILE: "content/entry-points.json",
        UIPATH_BINDINGS_FILE: "content/bindings_v2.json",
    }

    for entry in entrypoints:
        files[entry.file_path] = entry.file_path

    package_descriptor_content = {
        "$schema": "https://cloud.uipath.com/draft/2024-12/package-descriptor",
        "files": files,
    }

    return package_descriptor_content


def is_venv_dir(d):
    return (
        os.path.exists(os.path.join(d, "Scripts", "activate"))
        if os.name == "nt"
        else os.path.exists(os.path.join(d, "bin", "activate"))
    )


def archive_path_for(file: FileInfo) -> str:
    """Return the path a project file is packaged under."""
    return f"content/{file.relative_path}"


def raise_on_metadata_conflicts(
    metadata_files: dict[str, str], files: list[FileInfo]
) -> None:
    """Reject project files that would be written over generated package metadata.

    The zip format allows several entries to share a name, so a project file
    packaged at the same archive path as a generated metadata file yields a
    package with duplicate entries that fails at extraction time.

    Args:
        metadata_files: Archive path -> content of the generated metadata files
        files: Project files that would be packaged

    Raises:
        PackageMetadataConflictError: If any project file collides with metadata
    """
    reserved = {path.casefold() for path in metadata_files}
    conflicts = sorted(
        file.relative_path
        for file in files
        if archive_path_for(file).casefold() in reserved
    )
    if not conflicts:
        return

    conflict_list = "\n".join(f"  - {path}" for path in conflicts)
    raise PackageMetadataConflictError(
        f"These project files clash with generated package metadata:\n{conflict_list}\n"
        "Delete, rename, or exclude them via packOptions.filesExcluded: "
        f"{pack_options_spec_url}"
    )


def pack_fn(
    project_name,
    description,
    version,
    authors,
    directory,
    dependencies=None,
    include_uv_lock=True,
    generated_uv_lock: str | None = None,
):
    entry_points_file_path = os.path.join(
        directory, str(UiPathConfig.entry_points_file_path)
    )
    if not os.path.exists(entry_points_file_path):
        raise Exception(
            f"'{ENTRY_POINTS_FILE}' file not found. Please run 'uipath init'."
        )

    with open(entry_points_file_path, "r") as f:
        entry_points_data = EntryPoints.model_validate(json.load(f))

    entrypoints = entry_points_data.entrypoints

    config_path = os.path.join(directory, UIPATH_CONFIG_FILE)
    if not os.path.exists(config_path):
        console.error("uipath.json not found, please run `uipath init`.")

    with open(config_path, "r") as f:
        config_data = TypeAdapter(UiPathJsonConfig).validate_python(json.load(f))

    operate_file = generate_operate_file(
        entrypoints, config_data, dependencies, directory
    )

    # try to read bindings from bindings.json
    bindings_data: Bindings | None = None
    bindings_path = os.path.join(directory, str(UiPathConfig.bindings_file_path))
    if os.path.exists(bindings_path):
        with open(bindings_path, "r") as f:
            bindings_data = TypeAdapter(Bindings).validate_python(json.load(f))

    content_types_content = generate_content_types_content()
    [psmdcp_file_name, psmdcp_content] = generate_psmdcp_content(
        project_name, version, description, authors
    )
    nuspec_content = generate_nuspec_content(
        project_name, version, description, authors
    )
    rels_content = generate_rels_content(
        f"/{project_name}.nuspec",
        f"/package/services/metadata/core-properties/{psmdcp_file_name}",
    )
    package_descriptor_content = generate_package_descriptor_content(entrypoints)

    metadata_files = {
        f"./package/services/metadata/core-properties/{psmdcp_file_name}": psmdcp_content,
        "[Content_Types].xml": content_types_content,
        "content/package-descriptor.json": json.dumps(
            package_descriptor_content, indent=4
        ),
        "content/operate.json": json.dumps(operate_file, indent=4),
    }
    if bindings_data:
        metadata_files["content/bindings_v2.json"] = json.dumps(
            bindings_data.model_dump(by_alias=True), indent=4
        )
    metadata_files[f"{project_name}.nuspec"] = nuspec_content
    metadata_files["_rels/.rels"] = rels_content

    files, skipped_files = files_to_include(
        config_data.pack_options,
        directory,
        include_uv_lock,
        directories_to_ignore=[LEGACY_EVAL_FOLDER, EVALS_FOLDER],
    )

    # A lock produced for this package alone lives outside the project tree,
    # so the directory walk cannot find it; package it under the usual name.
    if include_uv_lock and generated_uv_lock is not None:
        files.append(
            FileInfo(
                file_name="uv.lock",
                file_path=generated_uv_lock,
                relative_path="uv.lock",
                is_binary=False,
            )
        )

    raise_on_metadata_conflicts(metadata_files, files)

    if any(file.relative_path.replace("\\", "/") == "uv.toml" for file in files):
        console.log(
            "Packaging uv.toml so the robot validates uv.lock against the same settings."
        )

    # Create .uipath directory if it doesn't exist
    os.makedirs(".uipath", exist_ok=True)

    with zipfile.ZipFile(
        f".uipath/{project_name}.{version}.nupkg", "w", zipfile.ZIP_DEFLATED
    ) as z:
        for archive_path, content in metadata_files.items():
            z.writestr(archive_path, content)

        for file in files:
            archive_path = archive_path_for(file)
            if file.is_binary:
                # Read binary files in binary mode
                with open(file.file_path, "rb") as f:
                    z.writestr(archive_path, f.read())
            else:
                try:
                    # Try UTF-8 first
                    with open(file.file_path, "r", encoding="utf-8") as f:
                        z.writestr(archive_path, f.read())
                except UnicodeDecodeError:
                    # If UTF-8 fails, try with utf-8-sig (for files with BOM)
                    try:
                        with open(file.file_path, "r", encoding="utf-8-sig") as f:
                            z.writestr(archive_path, f.read())
                    except UnicodeDecodeError:
                        # If that also fails, try with latin-1 as a fallback
                        with open(file.file_path, "r", encoding="latin-1") as f:
                            z.writestr(archive_path, f.read())


def ships_uv_lock(directory: str, nolock: bool) -> bool:
    """Decide whether the package carries a uv.lock at all.

    Three opt-outs, checked before any lock is generated so that a project
    without a local uv.lock is packaged the same way as one with it:
    ``--nolock``, ``packOptions.includeUvLock: false`` and ``uv.lock`` listed
    in ``packOptions.filesExcluded``.

    Args:
        directory: The project root directory
        nolock: Whether --nolock was passed

    Returns:
        bool: True if a uv.lock should be refreshed or generated and packaged
    """
    if nolock:
        return False
    config_path = os.path.join(directory, UIPATH_CONFIG_FILE)
    if not os.path.exists(config_path):
        return True
    with open(config_path, "r") as f:
        config_data = TypeAdapter(UiPathJsonConfig).validate_python(json.load(f))
    options = config_data.pack_options
    if not options.include_uv_lock:
        return False
    excluded = {
        path.replace("\\", "/").removeprefix("./") for path in options.files_excluded
    }
    return "uv.lock" not in excluded


def display_project_info(config):
    max_label_length = max(
        len(label) for label in ["Name", "Version", "Description", "Authors"]
    )

    max_length = 100
    description = config["description"]
    if len(description) >= max_length:
        description = description[: max_length - 3] + " ..."

    console.log(f"{'Name'.ljust(max_label_length)}: {config['project_name']}")
    console.log(f"{'Version'.ljust(max_label_length)}: {config['version']}")
    console.log(f"{'Description'.ljust(max_label_length)}: {description}")
    console.log(f"{'Authors'.ljust(max_label_length)}: {config['authors']}")


@click.command()
@click.argument(
    "root", type=click.Path(exists=True, file_okay=False, dir_okay=True), default="."
)
@click.option(
    "--nolock",
    is_flag=True,
    help="Skip running uv lock and exclude uv.lock from the package",
)
@track_command("pack")
def pack(root, nolock):
    """Pack the project."""
    version = get_project_version(root)

    ensure_config_file(root)
    config = get_project_config(root)
    validate_config(config)

    # The bindings a package carries are derived from uipath_resources.py.
    from .cli_resources import regenerate_bindings

    regenerate_bindings(root)

    with console.spinner("Packaging project ..."):
        try:
            # Lock the dependencies before packaging, unless the project opts out
            include_uv_lock = ships_uv_lock(root, nolock)
            lock = uv_lock_for_package(root) if include_uv_lock else nullcontext(None)
            with lock as generated_uv_lock:
                pack_fn(
                    config["project_name"],
                    config["description"],
                    version or config["version"],
                    config["authors"],
                    root,
                    config.get("dependencies"),
                    include_uv_lock=include_uv_lock,
                    generated_uv_lock=generated_uv_lock,
                )
            display_project_info(config)
            console.success("Project successfully packaged.")

        except PackageMetadataConflictError as e:
            console.error(str(e))
        except Exception as e:
            console.error(
                f"Failed to create package {config['project_name']}.{version or config['version']}: {str(e)}"
            )


if __name__ == "__main__":
    pack()
