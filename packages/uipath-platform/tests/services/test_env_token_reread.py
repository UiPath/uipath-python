"""Without a job host, a client sends the token it was configured with."""

from unittest.mock import patch

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPath, UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import _token_renewal
from uipath.platform.common._base_service import BaseService
from uipath.platform.common.auth import TokenData

UNATTENDED = "UNATTENDED_USER_ACCESS_TOKEN"
ACCESS = "UIPATH_ACCESS_TOKEN"
JOB_KEY = "UIPATH_JOB_KEY"
URL = "https://cloud.uipath.com/org/tenant"


@pytest.fixture
def url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/endpoint"


@pytest.fixture
def renewal_running(monkeypatch: pytest.MonkeyPatch) -> None:
    """Act as if the job's token is being renewed."""
    monkeypatch.setattr(_token_renewal, "_running", 1)


@pytest.fixture
def env_config(
    config: UiPathApiConfig, monkeypatch: pytest.MonkeyPatch
) -> UiPathApiConfig:
    """The fixture config, flagged as UiPath() flags one built from the environment."""
    monkeypatch.setenv(ACCESS, config.secret)
    monkeypatch.delenv(UNATTENDED, raising=False)
    monkeypatch.delenv(JOB_KEY, raising=False)
    config.secret_from_environment = True
    return config


def _sent_auth(httpx_mock: HTTPXMock) -> list[str]:
    return [request.headers["Authorization"] for request in httpx_mock.get_requests()]


@pytest.mark.usefixtures("renewal_running")
class TestEnvironmentSecret:
    def test_a_caller_supplied_authorization_header_is_left_alone(
        self,
        httpx_mock: HTTPXMock,
        env_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        httpx_mock.add_response(url=url, status_code=200, json={})
        monkeypatch.setenv(ACCESS, "renewed")
        service = BaseService(config=env_config, execution_context=execution_context)

        service.request("GET", "/endpoint", headers={"authorization": "Bearer mine"})

        assert _sent_auth(httpx_mock) == ["Bearer mine"]

    def test_the_callers_headers_mapping_is_not_modified(
        self,
        httpx_mock: HTTPXMock,
        env_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
    ) -> None:
        httpx_mock.add_response(url=url, status_code=200, json={})
        service = BaseService(config=env_config, execution_context=execution_context)
        headers = {"X-Test": "1"}

        service.request("GET", "/endpoint", headers=headers)

        assert headers == {"X-Test": "1"}
        assert httpx_mock.get_requests()[0].headers["X-Test"] == "1"


@pytest.mark.usefixtures("renewal_running")
class TestStaticSecret:
    def test_an_explicit_secret_ignores_the_environment(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
        monkeypatch: pytest.MonkeyPatch,
        secret: str,
    ) -> None:
        httpx_mock.add_response(url=url, status_code=200, json={})
        monkeypatch.setenv(ACCESS, "renewed")
        service = BaseService(config=config, execution_context=execution_context)

        service.request("GET", "/endpoint")

        assert config.secret_from_environment is False
        assert _sent_auth(httpx_mock) == [f"Bearer {secret}"]
        assert config.secret == secret

    def test_the_flag_defaults_to_false(self) -> None:
        assert (
            UiPathApiConfig(base_url="https://x", secret="s").secret_from_environment
            is False
        )
        assert (
            UiPathApiConfig(
                base_url="https://x", secret="s", secret_from_environment=True
            ).secret_from_environment
            is True
        )


class TestWithoutRenewal:
    def test_a_client_keeps_its_token_when_no_renewal_runs(
        self,
        httpx_mock: HTTPXMock,
        env_config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        url: str,
        monkeypatch: pytest.MonkeyPatch,
        secret: str,
    ) -> None:
        httpx_mock.add_response(url=url, status_code=200, json={})
        service = BaseService(config=env_config, execution_context=execution_context)

        monkeypatch.setenv(ACCESS, "changed")
        service.request("GET", "/endpoint")

        assert _sent_auth(httpx_mock) == [f"Bearer {secret}"]
        assert env_config.secret == secret

    def test_outside_a_job_an_earlier_client_ignores_a_later_tenants_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(UNATTENDED, raising=False)
        monkeypatch.delenv(JOB_KEY, raising=False)
        monkeypatch.setenv("UIPATH_URL", URL)
        monkeypatch.setenv(ACCESS, "token-a")
        first = UiPath()

        monkeypatch.setenv("UIPATH_URL", "https://cloud.uipath.com/other/tenant")
        monkeypatch.setenv(ACCESS, "token-b")
        UiPath()

        assert first.api_client.default_headers["Authorization"] == "Bearer token-a"


@pytest.mark.usefixtures("renewal_running")
class TestUiPathFactory:
    def test_a_client_built_from_the_environment_keeps_its_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("UIPATH_URL", URL)
        monkeypatch.setenv(ACCESS, "env-token")
        monkeypatch.delenv(UNATTENDED, raising=False)
        monkeypatch.setenv(JOB_KEY, "job-a")
        sdk = UiPath()
        assert sdk._config.secret_from_environment is True
        assert sdk._config.environment_job_key == "job-a"
        assert sdk._config.secret == "env-token"

        monkeypatch.setenv(ACCESS, "renewed")

        assert sdk.api_client.default_headers["Authorization"] == "Bearer env-token"
        assert sdk._config.secret == "env-token"

    def test_an_explicit_secret_does_not(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("UIPATH_URL", URL)
        monkeypatch.setenv(ACCESS, "env-token")

        sdk = UiPath(secret="mine")
        monkeypatch.setenv(ACCESS, "renewed")

        assert sdk._config.secret_from_environment is False
        assert sdk.api_client.default_headers["Authorization"] == "Bearer mine"

    def test_client_credentials_do_not(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(ACCESS, "env-token")
        with patch(
            "uipath.platform._uipath.ExternalApplicationService.get_token_data",
            return_value=TokenData(access_token="app-token"),
        ):
            sdk = UiPath(base_url=URL, client_id="app", client_secret="s3cret")

        assert sdk._config.secret_from_environment is False
        assert sdk._config.secret == "app-token"
