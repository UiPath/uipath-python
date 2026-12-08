"""Where a project keeps its declarations and bindings files."""

import hashlib
import os
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from uipath.platform.constants import PYTHON_CONFIGURATION_FILE, UIPATH_BINDINGS_FILE

from ._model import DECLARATIONS_FILE_NAME

# Where the declarations may live, relative to the project root, in lookup order.
DECLARATIONS_PATHS = (
    DECLARATIONS_FILE_NAME,
    os.path.join("src", DECLARATIONS_FILE_NAME),
)


class NotAProjectError(Exception):
    """The folder holds no Python project the declarations could belong to."""


class DeclarationsChangedError(Exception):
    """The declarations file changed on disk after it was read, so writing would lose that change."""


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


@contextmanager
def _exclusive_lock(path: str) -> Iterator[None]:
    """An exclusive, machine-wide lock for editing ``path``, held on a lock file in the temp directory so nothing lands in the project."""
    digest = hashlib.sha1(os.path.abspath(path).encode("utf-8")).hexdigest()
    lock_path = os.path.join(tempfile.gettempdir(), f"uipath-resources-{digest}.lock")
    with open(lock_path, "a+") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def write_declarations_file(file: DeclarationsFile, content: str) -> None:
    """Writes ``content`` to the declarations file, creating it when needed.

    Under a lock, the file is compared with what the command read, then the
    text goes to a temporary file beside it that replaces the file. So a
    failed write never leaves a truncated ``uipath_resources.py``, and of two
    commands editing it at once the second sees the first's change and stops
    instead of overwriting it.

    Raises:
        DeclarationsChangedError: The file no longer reads as it did when the
            command started.
    """
    with _exclusive_lock(file.path):
        current = ""
        if os.path.isfile(file.path):
            with open(file.path, encoding="utf-8", newline="") as f:
                current = f.read()
        if current != file.content:
            raise DeclarationsChangedError(
                f"{file.relative_path} changed while the command ran; nothing was written. "
                f"Run the command again."
            )
        folder = os.path.dirname(file.path) or "."
        handle, temporary = tempfile.mkstemp(
            prefix=".uipath_resources-", suffix=".py.tmp", dir=folder
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            os.replace(temporary, file.path)
        except BaseException:
            if os.path.exists(temporary):
                os.remove(temporary)
            raise


def bindings_path(root: str) -> str:
    """The project's ``bindings.json``, at its root."""
    return os.path.join(root, UIPATH_BINDINGS_FILE)
