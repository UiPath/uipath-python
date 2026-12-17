import importlib
import json
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import _job_access_token, _user_agent
from uipath.platform.common._job_access_token import install_job_access_token
from uipath.platform.constants import ENV_JOB_KEY


@pytest.fixture
def base_url() -> str:
    return "https://test.uipath.com"


@pytest.fixture
def org() -> str:
    return "/org"


@pytest.fixture
def tenant() -> str:
    return "/tenant"


@pytest.fixture
def secret() -> str:
    return "secret"


@pytest.fixture
def config(base_url: str, org: str, tenant: str, secret: str) -> UiPathApiConfig:
    return UiPathApiConfig(base_url=f"{base_url}{org}{tenant}", secret=secret)


@dataclass
class JobHost:
    """A job's host: answers its n-th token request with ``host-token-n`` and records the asking thread."""

    asking_threads: list[int] = field(default_factory=list)

    def request(self, scopes: str | None) -> "Future[str]":
        self.asking_threads.append(threading.get_ident())
        future: Future[str] = Future()
        future.set_result(f"host-token-{len(self.asking_threads)}")
        return future


@pytest.fixture
def job_host(config: UiPathApiConfig, monkeypatch: pytest.MonkeyPatch) -> JobHost:
    """Run in job ``job-a`` with its host installed; ``config`` took its token from that job's environment."""
    monkeypatch.setattr(_job_access_token, "_source", None)
    monkeypatch.setenv(ENV_JOB_KEY, "job-a")
    config.secret_from_environment = True
    config.environment_job_key = "job-a"
    host = JobHost()
    install_job_access_token("job-a", host.request)
    return host


@pytest.fixture
def version(monkeypatch: pytest.MonkeyPatch) -> str:
    test_version = "1.0.0"
    monkeypatch.setattr(importlib.metadata, "version", lambda _: test_version)
    # The header's versions otherwise depend on what's installed.
    monkeypatch.setattr(_user_agent, "_versions", lambda: test_version)
    return test_version


@pytest.fixture
def execution_context(monkeypatch: pytest.MonkeyPatch) -> UiPathExecutionContext:
    monkeypatch.setenv("UIPATH_ROBOT_KEY", "test-robot-key")
    return UiPathExecutionContext()


@pytest.fixture
def recorded_spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    """Record every span, including any @traced would open, in memory."""
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    yield exporter
    provider.shutdown()


@pytest.fixture
def tests_data_path() -> Path:
    return Path(__file__).resolve().parent / "tests_data"


@pytest.fixture
def documents_tests_data_path(tests_data_path: Path) -> Path:
    return tests_data_path / "documents_service"


@pytest.fixture
def classification_response(documents_tests_data_path: Path) -> dict:  # type: ignore
    with open(documents_tests_data_path / "classification_response.json", "r") as f:
        return json.load(f)


@pytest.fixture
def create_validation_action_response(documents_tests_data_path: Path) -> dict:  # type: ignore
    with open(
        documents_tests_data_path
        / "extraction_validation_action_response_unassigned.json",
        "r",
    ) as f:
        return json.load(f)


@pytest.fixture
def jobs_service(config, execution_context):
    from uipath.platform.orchestrator import JobsService

    return JobsService(config, execution_context)


@pytest.fixture
def mock_env_vars(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Fixture to provide mock environment variables and set them in os.environ."""
    env_vars = {
        "UIPATH_URL": "https://cloud.uipath.com/organization/tenant",
        "UIPATH_TENANT_ID": "e150b32b-8815-4560-8243-055ffc9b7523",
        "UIPATH_ORGANIZATION_ID": "62d19041-d1aa-454d-958d-1375329845dc",
        "UIPATH_ACCESS_TOKEN": "mock_token",
    }
    for key, value in env_vars.items():
        monkeypatch.setenv(key, value)
    return env_vars
