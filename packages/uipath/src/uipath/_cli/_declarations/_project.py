"""Where a project keeps its declarations and bindings files."""

import errno
import hashlib
import os
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator, TypeVar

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


_T = TypeVar("_T")
_WINDOWS_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08) if sys.platform == "win32" else ()


def _retry_sharing_error(relative_path: str, action: Callable[[], _T]) -> _T:
    """On Windows, opening a file and replacing it can briefly block each other."""
    delays = iter(_WINDOWS_RETRY_DELAYS)
    while True:
        try:
            return action()
        except PermissionError as exc:
            # open() may report only EACCES, while os.replace() gives a WinError.
            code = getattr(exc, "winerror", None)
            sharing_error = exc.errno == errno.EACCES and code in (None, 5, 32, 33)
            delay = next(delays, None) if sharing_error else None
            if delay is None:
                raise DeclarationsLockedError(
                    f"Cannot access {relative_path}. Check permissions and close any "
                    "program using the file, then run the command again."
                ) from exc
            time.sleep(delay)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def read_declarations_file(root: str) -> DeclarationsFile:
    """Read the project's declarations file, or return the one to create.

    Raises:
        DeclarationsLockedError: Access to the declarations file was denied.
    """
    path = find_declarations_path(root)
    if path is None:
        return DeclarationsFile(
            path=os.path.join(root, DECLARATIONS_FILE_NAME),
            relative_path=DECLARATIONS_FILE_NAME,
            content="",
            exists=False,
        )
    relative_path = os.path.relpath(path, root)
    return DeclarationsFile(
        path=path,
        relative_path=relative_path,
        content=_retry_sharing_error(relative_path, lambda: _read_text(path)),
        exists=True,
    )


class DeclarationsLockedError(Exception):
    """The declarations file could not be locked or accessed."""


class UnsafePathError(Exception):
    """The path to write is a symbolic link or not a regular file, so nothing is written through it."""


_LOCK_TIMEOUT_SECONDS = 10.0
_LOCK_POLL_SECONDS = 0.05


def _lock_directory() -> str:
    """A directory only this user can write, for lock files: ``<tmp>/uipath-resources-<user>`` with mode 0700, checked to be ours and not a symlink."""
    owner = (
        str(os.getuid())
        if hasattr(os, "getuid")
        else os.environ.get("USERNAME", "user")
    )
    folder = os.path.join(tempfile.gettempdir(), f"uipath-resources-{owner}")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise DeclarationsLockedError(
            f"{folder} is not a directory; remove it and run the command again."
        )
    if hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise DeclarationsLockedError(
            f"{folder} is not owned by you alone; remove it and run the command again."
        )
    return folder


def _open_lock_file(path: str) -> int:
    """Opens (creating if needed) the lock file for ``path`` without following a symlink planted in its place."""
    digest = hashlib.sha256(os.path.abspath(path).encode("utf-8")).hexdigest()[:32]
    lock_path = os.path.join(_lock_directory(), f"{digest}.lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    handle = os.open(lock_path, flags, 0o600)
    if hasattr(os, "getuid") and os.fstat(handle).st_uid != os.getuid():
        os.close(handle)
        raise DeclarationsLockedError(
            f"{lock_path} is not owned by you; remove it and run the command again."
        )
    return handle


def _try_lock(handle: int) -> bool:
    if sys.platform == "win32":
        import msvcrt

        try:
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def _exclusive_lock(
    path: str, timeout: float = _LOCK_TIMEOUT_SECONDS
) -> Iterator[None]:
    """An exclusive, machine-wide lock for editing ``path``.

    The lock file lives in a per-user 0700 directory under the temp folder,
    is opened without following symlinks and checked to be ours, and the lock
    is taken without blocking, polling up to ``timeout`` seconds, so a stuck
    or hostile holder cannot hang the command.

    Raises:
        DeclarationsLockedError: The lock could not be taken in time, or the
            lock location is not safely ours.
    """
    handle = _open_lock_file(path)
    try:
        deadline = time.monotonic() + timeout
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise DeclarationsLockedError(
                    f"Another command is editing {os.path.basename(path)}; wait for it "
                    f"to finish and run the command again."
                )
            time.sleep(_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        os.close(handle)


def replace_file(path: str, content: str, *, newline: str | None = None) -> None:
    """Writes ``content`` to ``path`` without ever leaving it truncated.

    An existing file is replaced atomically: the text goes to a temporary file
    beside it, which takes over the file's permissions and then replaces it. A
    new file is created exclusively, so the usual umask decides its permissions
    and a link planted at the path is never followed.

    Raises:
        UnsafePathError: The path is a symbolic link or not a regular file.
    """
    if os.path.islink(path) or (os.path.lexists(path) and not os.path.isfile(path)):
        raise UnsafePathError(
            f"{path} is a symbolic link or not a regular file; nothing was written. "
            f"Remove it and run the command again."
        )
    if not os.path.exists(path):
        # Exclusive creation never follows a link planted at the path.
        with open(path, "x", encoding="utf-8", newline=newline) as f:
            f.write(content)
        return
    folder = os.path.dirname(path) or "."
    handle, temporary = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}-", suffix=".tmp", dir=folder
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline=newline) as f:
            f.write(content)
        shutil.copymode(path, temporary)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise


def write_declarations_file(file: DeclarationsFile, content: str) -> None:
    """Writes ``content`` to the declarations file, creating it when needed.

    Under a lock, the file is compared with what the command read, then
    replaced through a temporary file (see :func:`replace_file`). So a failed
    write never leaves a truncated ``uipath_resources.py``, and of two
    commands editing it at once the second sees the first's change and stops
    instead of overwriting it.

    Raises:
        DeclarationsChangedError: The file no longer reads as it did when the
            command started.
        DeclarationsLockedError: The lock timed out or access to the file was denied.
    """

    def write_if_unchanged() -> None:
        current = _read_text(file.path) if os.path.isfile(file.path) else ""
        if current != file.content:
            raise DeclarationsChangedError(
                f"{file.relative_path} changed while the command ran; nothing was written. "
                f"Run the command again."
            )
        replace_file(file.path, content, newline="")

    with _exclusive_lock(file.path):
        # An editor outside the CLI may have saved the file during the wait.
        _retry_sharing_error(file.relative_path, write_if_unchanged)


def bindings_path(root: str) -> str:
    """The project's ``bindings.json``, at its root."""
    return os.path.join(root, UIPATH_BINDINGS_FILE)
