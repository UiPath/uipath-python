import os
import subprocess

from .._utils._console import ConsoleLogger

console = ConsoleLogger()


def handle_uv_operations(directory: str) -> None:
    """Keep the project's uv.lock in step with pyproject.toml before packaging.

    Runs 'uv lock' for every project that has a pyproject.toml: this creates
    uv.lock on the first pack and refreshes it afterwards. Shipping the lock
    lets the robot install with 'uv sync --locked' instead of resolving every
    dependency version from the package index on its first run.

    Args:
        directory: The project root directory where UV operations should be performed

    Note:
        Returns without a lock file, after a warning, when uv is not installed.
        Returns silently when the directory has no pyproject.toml.
    """
    if not is_uv_project(directory):
        return
    if not is_uv_available():
        console.warning(
            "uv not found: the package will ship without uv.lock, so each robot "
            "resolves the dependency versions on its first run. Install uv to lock "
            "them at pack time, or pass --nolock to skip this step on purpose."
        )
        return
    run_uv_lock(directory)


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
    """Check whether uv can lock the project.

    Any project with a pyproject.toml can be locked: 'uv lock' reads the
    standard [project] table, whatever tool the developer uses day to day.
    The lock file itself is what handle_uv_operations produces, so its
    absence is not a reason to skip.

    Args:
        directory: The project root directory to check

    Returns:
        bool: True if pyproject.toml exists in the directory, False otherwise
    """
    return os.path.exists(os.path.join(directory, "pyproject.toml"))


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
