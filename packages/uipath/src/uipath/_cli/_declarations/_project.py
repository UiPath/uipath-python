"""Where a project keeps its declarations and bindings files."""

import os
from dataclasses import dataclass

from uipath.platform.constants import PYTHON_CONFIGURATION_FILE, UIPATH_BINDINGS_FILE

from ._model import DECLARATIONS_FILE_NAME

# Where the declarations may live, relative to the project root, in lookup order.
DECLARATIONS_PATHS = (
    DECLARATIONS_FILE_NAME,
    os.path.join("src", DECLARATIONS_FILE_NAME),
)


class NotAProjectError(Exception):
    """The folder holds no Python project the declarations could belong to."""


@dataclass(frozen=True)
class DeclarationsFile:
    """The project's declarations file, or the one to create when there is none.

    Attributes:
        path: The file's absolute path.
        relative_path: The path relative to the project root, for messages.
        content: The file's text; ``""`` when it does not exist yet.
        exists: Whether the file exists.
    """

    path: str
    relative_path: str
    content: str
    exists: bool


def resolve_project_root(project_path: str | None) -> str:
    """The project folder: ``project_path`` or the working directory, as an absolute path.

    Raises:
        NotAProjectError: The folder has neither a ``pyproject.toml`` nor a
            declarations file, so there is no project to declare resources for.
    """
    root = os.path.abspath(project_path or os.getcwd())
    if not os.path.isdir(root):
        raise NotAProjectError(f"{root} is not a folder.")
    if find_declarations_path(root) is None and not os.path.isfile(
        os.path.join(root, PYTHON_CONFIGURATION_FILE)
    ):
        raise NotAProjectError(
            f"No {PYTHON_CONFIGURATION_FILE} in {root}. Run the command from the "
            f"project folder, or pass --project-path."
        )
    return root


def find_declarations_path(root: str) -> str | None:
    """The absolute path of the project's ``uipath_resources.py``, or ``None`` when it has none."""
    for relative in DECLARATIONS_PATHS:
        path = os.path.join(root, relative)
        if os.path.isfile(path):
            return path
    return None


def read_declarations_file(root: str) -> DeclarationsFile:
    """The project's declarations file, read, or the one ``uipath resources add`` would create."""
    path = find_declarations_path(root)
    if path is None:
        return DeclarationsFile(
            path=os.path.join(root, DECLARATIONS_FILE_NAME),
            relative_path=DECLARATIONS_FILE_NAME,
            content="",
            exists=False,
        )
    with open(path, encoding="utf-8", newline="") as f:
        content = f.read()
    return DeclarationsFile(
        path=path,
        relative_path=os.path.relpath(path, root),
        content=content,
        exists=True,
    )


def write_declarations_file(file: DeclarationsFile, content: str) -> None:
    """Writes ``content`` to the declarations file, creating it when needed."""
    with open(file.path, "w", encoding="utf-8", newline="") as f:
        f.write(content)


def bindings_path(root: str) -> str:
    """The project's ``bindings.json``, at its root."""
    return os.path.join(root, UIPATH_BINDINGS_FILE)
