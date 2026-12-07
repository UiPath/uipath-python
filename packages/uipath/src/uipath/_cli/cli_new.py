import contextlib
import importlib.metadata
import json
import os
import re
import shutil
import tomllib
import uuid
from collections.abc import Iterator

import click

from uipath.platform.constants import PYTHON_CONFIGURATION_FILE, UIPATH_CONFIG_FILE

from ._telemetry import track_command
from ._utils._console import ConsoleLogger
from ._utils._constants import AGENT_FRAMEWORKS_DOCS_URL
from ._utils._project_files import resolve_existing_project_id
from .middlewares import MiddlewareResult, Middlewares
from .models.agent_frameworks import AgentFramework
from .models.project_types import ProjectType

console = ConsoleLogger()

# The `uipath` minor release that scaffolded projects are capped to.
# Deliberately a constant: the guard test in tests/cli/test_new.py fails on
# every minor bump so the scaffold (pin, template, hints) gets reviewed
# alongside the release rather than drifting silently. The floor is the
# installed release itself: a Robot refuses a project on an older `uipath`
# than it supports, so a scaffold must never ask for less than the CLI that
# wrote it.
UIPATH_SCAFFOLD_MINOR = "2.15"


def generate_script(target_directory):
    template_path = os.path.join(
        os.path.dirname(__file__), "_templates/main.py.template"
    )
    target_path = os.path.join(target_directory, "main.py")

    shutil.copyfile(template_path, target_path)


def generate_pyproject(target_directory, project_name):
    project_toml_path = os.path.join(target_directory, PYTHON_CONFIGURATION_FILE)
    major, minor = (int(part) for part in UIPATH_SCAFFOLD_MINOR.split("."))
    floor = importlib.metadata.version("uipath")
    python = _python_floor(project_toml_path)
    toml_content = f"""[project]
name = "{project_name}"
version = "0.0.1"
description = "{project_name}"
authors = [{{ name = "John Doe", email = "john.doe@myemail.com" }}]
dependencies = [
    "uipath>={floor}, <{major}.{minor + 1}.0"
]
requires-python = "{python}"
"""

    with open(project_toml_path, "w") as f:
        f.write(toml_content)


# What `uv init` writes, plus the `uv add uipath` of the quickstart. These hold
# nothing to lose, so a function scaffold may replace them without --force.
UV_STARTER_MAIN = re.compile(
    r'def main\(\):\n    print\("Hello from [^"\n]*!"\)\n\n\n'
    r'if __name__ == "__main__":\n    main\(\)\n?'
)
UV_STARTER_PROJECT_KEYS = {
    "name",
    "version",
    "description",
    "readme",
    "requires-python",
    "dependencies",
    # uv 0.12 and later: the starter is a package built with uv_build.
    "authors",
    "scripts",
}
# name and requires-python come from the folder and --python, so they vary.
UV_STARTER_REQUIRES_PYTHON = re.compile(r">=\d+(\.\d+)*")
UV_STARTER_DEFAULTS = {
    "version": "0.1.0",
    "description": "Add your description here",
    "readme": "README.md",
}
# What `uv add uipath` writes. An extra or a pin is the author's choice.
UIPATH_REQUIREMENT = re.compile(r"uipath(>=\d+(\.\d+)*)?")
UV_BUILD_REQUIREMENT = re.compile(r"uv_build>=[\d.]+,<[\d.]+")


def _read_text(path: str) -> str | None:
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def _is_uv_starter(path: str) -> bool:
    name = os.path.basename(path)
    text = _read_text(path)
    if text is None or name not in ("main.py", PYTHON_CONFIGURATION_FILE):
        return False
    if name == "main.py":
        return UV_STARTER_MAIN.fullmatch(text) is not None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    if not data:
        return True
    project = data.get("project")
    if not set(data) <= {"project", "build-system"} or not isinstance(project, dict):
        return False
    script = project.get("name")
    authors = project.get("authors", [])
    dependencies = project.get("dependencies", [])
    return (
        set(project) <= UV_STARTER_PROJECT_KEYS
        and all(project.get(k, v) == v for k, v in UV_STARTER_DEFAULTS.items())
        and UV_STARTER_REQUIRES_PYTHON.fullmatch(
            str(project.get("requires-python", ">=3"))
        )
        is not None
        and isinstance(authors, list)
        and all(_is_uv_author(a) for a in authors)
        and isinstance(dependencies, list)
        and all(
            isinstance(d, str) and UIPATH_REQUIREMENT.fullmatch(d) for d in dependencies
        )
        and (
            "scripts" not in project
            or isinstance(script, str)
            and project["scripts"] == {script: f"{re.sub('[-.]', '_', script)}:main"}
        )
        and _is_uv_build_system(data.get("build-system"))
    )


def _is_uv_author(author: object) -> bool:
    return (
        isinstance(author, dict)
        and set(author) <= {"name", "email"}
        and all(isinstance(v, str) for v in author.values())
    )


def _is_uv_build_system(build_system: object) -> bool:
    if build_system is None:
        return True
    if not isinstance(build_system, dict) or set(build_system) != {
        "requires",
        "build-backend",
    }:
        return False
    requires = build_system["requires"]
    return (
        build_system["build-backend"] == "uv_build"
        and isinstance(requires, list)
        and len(requires) == 1
        and isinstance(requires[0], str)
        and UV_BUILD_REQUIREMENT.fullmatch(requires[0]) is not None
    )


def _python_floor(path: str) -> str:
    """Keep a higher minimum that `uv init --python` wrote, never go below 3.11."""
    default = ">=3.11"
    if not _is_uv_starter(path):
        return default
    found = (
        tomllib.loads(_read_text(path) or "")
        .get("project", {})
        .get("requires-python", default)
    )
    version = tuple(int(part) for part in found[2:].split("."))
    return found if version > (3, 11) else default


def existing_project_files(directory: str) -> list[str]:
    """Files a function scaffold would overwrite that hold more than a uv starter."""
    return [
        f
        for f in ("main.py", PYTHON_CONFIGURATION_FILE, UIPATH_CONFIG_FILE)
        if os.path.lexists(path := os.path.join(directory, f))
        and not _is_uv_starter(path)
    ]


def generate_uipath_json(target_directory):
    uipath_json_path = os.path.join(target_directory, UIPATH_CONFIG_FILE)
    project_id = resolve_existing_project_id(target_directory) or str(uuid.uuid4())
    uipath_config = {"id": project_id, "functions": {"main": "main.py:main"}}

    with open(uipath_json_path, "w") as f:
        json.dump(uipath_config, f, indent=2)


def installed_agent_frameworks() -> list[AgentFramework]:
    """Agent frameworks that can scaffold a project, in discovery order."""
    packages: dict[str, str] = {}
    for entry_point in importlib.metadata.entry_points(group="uipath.middlewares"):
        if entry_point.dist is not None:
            packages.setdefault(entry_point.module.split(".")[0], entry_point.dist.name)

    frameworks = []
    for middleware in Middlewares.get("new"):
        package = packages.get(middleware.__module__.split(".")[0])
        if package is not None:
            frameworks.append(AgentFramework(package=package, scaffold=middleware))
    return frameworks


def _select_agent_framework(
    frameworks: list[AgentFramework], requested: str
) -> AgentFramework:
    """Resolve `--agent-framework` against what is installed."""
    for framework in frameworks:
        if requested == framework.package:
            return framework

    installed = (
        "Installed: "
        + ", ".join(sorted(framework.package for framework in frameworks))
        + "."
        if frameworks
        else "No agent framework is installed."
    )
    console.error(
        f"No installed agent framework matches '{requested}'.\n"
        f"{installed}\n"
        f"See {AGENT_FRAMEWORKS_DOCS_URL} for the supported frameworks and "
        "their packages."
    )


@contextlib.contextmanager
def _working_directory(directory: str) -> Iterator[None]:
    """Run the enclosed block with `directory` as the current directory.

    The agent frameworks' `new` middlewares scaffold into the current
    directory, and they live in their own packages (uipath-langchain,
    uipath-llamaindex, uipath-openai-agents), so `--dir` reaches them through
    the cwd rather than through a signature every one of them would have to
    grow first.
    """
    previous = os.getcwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


def _scaffold_agent(name: str, agent_framework: str | None) -> MiddlewareResult:
    """Offer the scaffold to the installed agent frameworks."""
    Middlewares.load_plugins()
    installed = installed_agent_frameworks()

    if agent_framework:
        # Dispatch to the chosen framework alone, so that another one cannot
        # claim the scaffold ahead of it.
        return _select_agent_framework(installed, agent_framework).scaffold(name)

    if len(installed) > 1:
        first = installed[0]
        console.warning(
            "Multiple agent frameworks are installed: "
            + ", ".join(framework.package for framework in installed)
            + f".\nScaffolding with the first one discovered: '{first.package}'. "
            f"To pick a different one, run `uipath new {name} --type agent "
            "--agent-framework <framework>`."
        )
        return first.scaffold(name)

    return Middlewares.next("new", name)


@click.command()
@click.argument("name", type=str, default="")
@click.option(
    "--type",
    "project_type",
    type=click.Choice([t.value for t in ProjectType]),
    default=ProjectType.AUTO.value,
    show_default=True,
    help="Project type to scaffold. 'auto' scaffolds an agent when an agent "
    "framework package (e.g. uipath-langchain) is installed and a function "
    "otherwise; 'function' always scaffolds a function; 'agent' scaffolds an "
    "agent and fails when no agent framework is installed.",
)
@click.option(
    "--agent-framework",
    "agent_framework",
    default=None,
    help="Agent framework to scaffold with, named by its package (e.g. "
    "`uipath-langchain`). Only valid together with `--type agent`; picks "
    "which framework scaffolds when several are installed.",
)
@click.option(
    "--dir",
    "target_dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Directory to scaffold the project into, created when missing. "
    "Defaults to the current directory.",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Overwrite main.py, pyproject.toml and uipath.json when they already exist. "
    "The files `uv init` writes are replaced without it. Applies to function "
    "projects; agent framework scaffolds decide for themselves.",
)
@track_command("new")
def new(
    name: str,
    project_type: str,
    agent_framework: str | None,
    target_dir: str | None,
    force: bool,
):
    """Generate a quick-start project."""
    directory = os.path.abspath(target_dir) if target_dir else os.getcwd()

    if not name:
        console.error(
            "Please specify a name for your project:\n`uipath new hello-world`"
        )

    scaffold_type = ProjectType(project_type)

    if agent_framework and scaffold_type is not ProjectType.AGENT:
        console.error(
            "`--agent-framework` can only be used together with `--type agent`."
        )

    if target_dir:
        os.makedirs(directory, exist_ok=True)

    # Agent frameworks scaffold through the `new` middleware chain. A function
    # project never consults them.
    if scaffold_type is not ProjectType.FUNCTION:
        with _working_directory(directory):
            result = _scaffold_agent(name, agent_framework)

        if result.error_message:
            console.error(
                result.error_message, include_traceback=result.should_include_stacktrace
            )

        if result.info_message:
            console.info(result.info_message)

        if not result.should_continue:
            return  # an agent framework scaffolded the project

        if scaffold_type is ProjectType.AGENT:
            console.error(
                "No agent framework is installed, so there is nothing to "
                "scaffold an agent with.\n"
                "Install the framework you want to use and run this command "
                f"again — see {AGENT_FRAMEWORKS_DOCS_URL} for the supported "
                "frameworks and their packages.\n"
                f"Or run `uipath new {name} --type function` to create a "
                "function project."
            )

    existing = existing_project_files(directory)
    if existing and not force:
        console.error(
            f"Refusing to overwrite existing {', '.join(repr(f) for f in existing)} "
            f"in {target_dir or 'the current directory'}. "
            "Run `uipath new` in an empty folder, or pass --force to overwrite."
        )

    location = f"in '{target_dir}'" if target_dir else "in current directory"
    with console.spinner(f"Creating new project {name} {location} ..."):
        generate_script(directory)
        console.success("Created 'main.py' file.")
        generate_pyproject(directory, name)
        console.success(f"Created '{PYTHON_CONFIGURATION_FILE}' file.")
        generate_uipath_json(directory)
        console.success(f"Created '{UIPATH_CONFIG_FILE}' file.")
        prefix = f"cd {target_dir} && " if target_dir else ""
        init_command = f"{prefix}uipath init"
        run_command = f"""{prefix}uipath run main '{{"message": "Hello World!"}}'"""
        console.hint(f"""Initialize project: {click.style(init_command, fg="cyan")}""")
        console.hint(f"""Run project: {click.style(run_command, fg="cyan")}""")


if __name__ == "__main__":
    new()
