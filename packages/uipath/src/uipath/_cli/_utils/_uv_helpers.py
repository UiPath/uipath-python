import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager

from .._utils._console import ConsoleLogger

console = ConsoleLogger()


def handle_uv_operations(directory: str) -> None:
    """Refresh the project's uv.lock so it matches pyproject.toml.

    Only projects that keep a uv.lock are touched: the file is theirs, so it
    is brought up to date in place. Projects without one are left alone here;
    pack gives them a lock through uv_lock_for_package instead.

    Args:
        directory: The project root directory where UV operations should be performed

    Note:
        Warns and returns without refreshing when uv is not installed.
    """
    if not is_uv_project(directory):
        return
    if not is_uv_available():
        console.warning(
            "uv not found: uv.lock was not refreshed and may not match pyproject.toml."
        )
        return
    run_uv_lock(directory)


@contextmanager
def uv_lock_for_package(directory: str) -> Iterator[str | None]:
    """Provide a uv.lock for the package without forcing one onto the project.

    A project that keeps a uv.lock gets it refreshed in place and None is
    yielded: the packager picks the file up from the project as usual. A
    project without one is locked into a temporary file, yielded for the
    duration of the block and removed afterwards, so developers who use another
    package manager locally never find a uv.lock in their working tree while the
    robot still installs with 'uv sync --locked'.

    Args:
        directory: The project root directory

    Yields:
        The path of a generated lock file outside the project, or None when the
        project ships its own uv.lock or none could be produced.
    """
    if not os.path.exists(os.path.join(directory, "pyproject.toml")):
        yield None
        return
    if is_uv_project(directory):
        handle_uv_operations(directory)
        yield None
        return
    if not is_uv_available():
        console.warning(
            "uv not found: the package will ship without uv.lock, so each robot "
            "resolves the dependency versions on its first run. Install uv to lock "
            "them at pack time, or pass --nolock to skip this step on purpose."
        )
        yield None
        return

    lock_path = os.path.join(directory, "uv.lock")
    with tempfile.TemporaryDirectory(prefix="uipath-pack-") as temp_dir:
        generated = os.path.join(temp_dir, "uv.lock")
        try:
            locked = run_uv_lock(directory)
        finally:
            # uv only writes next to pyproject.toml; move the result out even if
            # the lock was interrupted, so the project tree is left as found.
            if os.path.exists(lock_path):
                shutil.move(lock_path, generated)
        yield generated if locked and os.path.exists(generated) else None


def is_uv_available() -> bool:
    """Check if UV package manager is available in the system.

    Attempts to run 'uv --version' to verify UV is installed and accessible.

    Returns:
        bool: True if UV is available and working, False otherwise

    Note:
        This function will return False if:
        - UV is not installed
        - UV command fails to execute
        - Any unexpected error occurs during version check
    """
    try:
        subprocess.run(["uv", "--version"], capture_output=True, check=True, timeout=20)
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False
    except Exception as e:
        console.warning(
            f"An unexpected error occurred while checking uv availability: {str(e)}"
        )
        return False


def is_uv_project(directory: str) -> bool:
    """Check whether the project keeps its own uv.lock.

    Args:
        directory: The project root directory to check

    Returns:
        bool: True if uv.lock exists in the directory, False otherwise
    """
    return os.path.exists(os.path.join(directory, "uv.lock"))


def run_uv_lock(directory: str) -> bool:
    """Run 'uv lock' command to update the project's lock file.

    Executes UV lock command to ensure dependencies are properly locked
    and the lock file is up to date.

    Args:
        directory: The project root directory where the lock command should be run

    Returns:
        bool: True if the lock command succeeds, False if it fails for any reason

    Note:
        This function will log warnings and return False if:
        - The UV command fails to execute
        - UV is not found in the system
        - The lock command times out (60 seconds)
        - Any unexpected error occurs during execution
    """
    try:
        subprocess.run(
            ["uv", "lock"],
            cwd=directory,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return True
    except subprocess.CalledProcessError as e:
        console.warning(f"uv lock failed: {e.stderr}")
        return False
    except FileNotFoundError:
        console.warning("uv command not found. Skipping lock file update.")
        return False
    except Exception as e:
        console.warning(f"An unexpected error occurred while running uv lock: {str(e)}")
        return False
