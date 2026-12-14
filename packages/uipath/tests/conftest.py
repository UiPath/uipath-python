import base64
import json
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
from uipath.platform.common import _job_access_token, _token_renewal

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
def no_token_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with no token renewal running, and undo any a test starts."""
    monkeypatch.setattr(_token_renewal, "_running", 0)


@pytest.fixture(autouse=True)
def no_job_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with no job host answering token requests, and undo any a test installs."""
    monkeypatch.setattr(_job_access_token, "_source", None)


def jwt_token(name: str, exp: float | None) -> str:
    """An unsigned JWT for ``name`` that expires at ``exp`` (epoch seconds), or never says."""
    claims: dict[str, object] = {"sub": name}
    if exp is not None:
        claims["exp"] = exp
    parts = ({"alg": "none"}, claims)
    encoded = (
        base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
        for part in parts
    )
    return ".".join([*encoded, "signature"])


JOB_KEY = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
JOB_START = 1_800_000_000.0
START_TOKEN = jwt_token("start", JOB_START + 3600)
HOST_TOKEN = jwt_token("host", JOB_START + 7200)


@dataclass
class FakeClock:
    """The wall and monotonic clocks the job's access token reads, moved by hand."""

    wall: float = JOB_START
    mono: float = 1000.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


@pytest.fixture
def job_clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """Stop the job's access token clocks at ``JOB_START``, until the test advances them."""
    clock = FakeClock()
    monkeypatch.setattr(_job_access_token, "time", clock)
    return clock


@dataclass
class FakeJobTokenHost:
    """A job's host: answers each token request with ``answer(scopes)`` and records the scopes."""

    answer: Callable[[str | None], str] = lambda scopes: HOST_TOKEN
    requests: list[str | None] = field(default_factory=list)

    def request(self, scopes: str | None) -> "Future[str]":
        self.requests.append(scopes)
        future: Future[str] = Future()
        try:
            future.set_result(self.answer(scopes))
        except Exception as e:
            future.set_exception(e)
        return future


@pytest.fixture
def job_token_host(
    monkeypatch: pytest.MonkeyPatch, job_clock: FakeClock
) -> Iterator[FakeJobTokenHost]:
    """Run as job ``JOB_KEY`` at ``JOB_START``, started with ``START_TOKEN`` in UIPATH_ACCESS_TOKEN, whose host answers token requests."""
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", START_TOKEN)
    monkeypatch.delenv("UNATTENDED_USER_ACCESS_TOKEN", raising=False)
    host = FakeJobTokenHost()
    uninstall = _job_access_token.install_job_access_token(JOB_KEY, host.request)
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
