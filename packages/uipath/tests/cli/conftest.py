import os

import pytest

from tests.cli.utils.project_details import ProjectDetails
from tests.cli.utils.workspace_fakes import FakeSdk


@pytest.fixture
def mock_env_vars(monkeypatch) -> dict[str, str]:
    """Fixture to provide mock environment variables and set them in os.environ."""
    env_vars = {
        "UIPATH_URL": "https://cloud.uipath.com/organization/tenant",
        "UIPATH_TENANT_ID": "e150b32b-8815-4560-8243-055ffc9b7523",
        "UIPATH_ORGANIZATION_ID": "62d19041-d1aa-454d-958d-1375329845dc",
        "UIPATH_ACCESS_TOKEN": "mock_token",
    }
    # Actually set the environment variables using monkeypatch
    for key, value in env_vars.items():
        monkeypatch.setenv(key, value)
    return env_vars


@pytest.fixture
def project_details() -> ProjectDetails:
    if os.path.isfile("mocks/pyproject.toml"):
        with open("mocks/pyproject.toml", "r") as file:
            data = file.read()
    else:
        with open("tests/cli/mocks/pyproject.toml", "r") as file:
            data = file.read()
    return ProjectDetails.from_toml(data)


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> FakeSdk:
    fake = FakeSdk()
    monkeypatch.setattr("uipath._utils._managed_workspace.UiPath", lambda: fake)
    return fake


@pytest.fixture
def managed_workspace_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UIPATH_FEATURE_EnableManagedWorkspace", "true")
