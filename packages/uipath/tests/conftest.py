import os
import sys
import tempfile
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generator

import pytest
from click.testing import CliRunner

from uipath.platform import UiPathExecutionContext
from uipath.platform.common import _job_access_token

# Ensure local source package (src/uipath) is importable before tests collect
_PROJECT_ROOT: Path = Path(__file__).resolve().parents[1]
_SRC_PATH: Path = _PROJECT_ROOT / "src"
if _SRC_PATH.exists():
    sys.path.insert(0, str(_SRC_PATH))


@pytest.fixture
def runner() -> CliRunner:
    """Provide a Click CLI test runner."""
    return CliRunner()


@pytest.fixture
def temp_dir() -> Generator[str, None, None]:
    """Provide a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        yield tmp_dir


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clean environment variables before each test."""
    monkeypatch.delenv("UIPATH_URL", raising=False)
    monkeypatch.delenv("UIPATH_ACCESS_TOKEN", raising=False)


@pytest.fixture(autouse=True)
def no_job_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with no job host answering token requests, and undo any a test installs."""
    monkeypatch.setattr(_job_access_token, "_source", None)


JOB_KEY = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
START_TOKEN = "start-token"


def host_token(n: int) -> str:
    """The token ``FakeJobTokenHost`` answers its ``n``-th request with."""
    return f"host-token-{n}"


@dataclass
class FakeJobTokenHost:
    """A job's host: answers its n-th token request with ``host_token(n)``, or with ``answer(scopes)`` when set, and records the scopes; leaves requests pending when ``silent``."""

    answer: Callable[[str | None], str] | None = None
    silent: bool = False
    requests: list[str | None] = field(default_factory=list)
    pending: list["Future[str]"] = field(default_factory=list)

    def request(self, scopes: str | None) -> "Future[str]":
        self.requests.append(scopes)
        future: Future[str] = Future()
        if self.silent:
            self.pending.append(future)
            return future
        try:
            n = len(self.requests)
            future.set_result(self.answer(scopes) if self.answer else host_token(n))
        except Exception as e:
            future.set_exception(e)
        return future


@pytest.fixture
def job_token_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeJobTokenHost]:
    """Run as job ``JOB_KEY``, started with ``START_TOKEN`` in UIPATH_ACCESS_TOKEN, whose host answers token requests."""
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", START_TOKEN)
    monkeypatch.delenv("UNATTENDED_USER_ACCESS_TOKEN", raising=False)
    host = FakeJobTokenHost()
    uninstall = _job_access_token.install_job_access_token(host.request)
    yield host
    for future in host.pending:
        future.cancel()
    uninstall()


@pytest.fixture
def split_token_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeJobTokenHost]:
    """``job_token_host``, with another token in UNATTENDED_USER_ACCESS_TOKEN."""
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", START_TOKEN)
    monkeypatch.setenv("UNATTENDED_USER_ACCESS_TOKEN", "unattended-token")
    host = FakeJobTokenHost()
    uninstall = _job_access_token.install_job_access_token(host.request)
    yield host
    uninstall()


@pytest.fixture
def execution_context(monkeypatch: pytest.MonkeyPatch) -> UiPathExecutionContext:
    """Provide an execution context for testing."""
    monkeypatch.setenv("UIPATH_ROBOT_KEY", "test-robot-key")
    return UiPathExecutionContext()


@pytest.fixture
def mock_project(temp_dir: str) -> str:
    """Create a mock project structure for testing."""
    # Create sample files
    with open(os.path.join(temp_dir, "main.py"), "w") as f:
        f.write("def main(input): return input")

    return temp_dir


@pytest.fixture(autouse=True)
def no_real_uv_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep 'uv lock' off the network and off the disk.

    pack and push lock every project that has a pyproject.toml, so without
    this every CLI test would resolve dependencies against PyPI. Tests that
    check the locking behaviour patch these two names themselves.
    """
    from uipath._cli._utils import _uv_helpers

    monkeypatch.setattr(_uv_helpers, "is_uv_available", lambda: True)
    monkeypatch.setattr(_uv_helpers, "run_uv_lock", lambda directory: True)
