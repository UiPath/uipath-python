import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.chat import UiPathLlmChatService, UiPathOpenAIService
from uipath.platform.common._base_service import BaseService
from uipath.platform.orchestrator import AssetsService

LLM_SERVICES = [UiPathLlmChatService, UiPathOpenAIService]
_BASE_SERVICE = "uipath.platform.common._base_service.BaseService"


@pytest.fixture
def async_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(f"{_BASE_SERVICE}.request_async.retry.sleep", fake_sleep)
    return sleeps


@pytest.fixture
def sync_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []
    monkeypatch.setattr(f"{_BASE_SERVICE}.request.retry.sleep", sleeps.append)
    return sleeps


def _rate_limited_then_ok(httpx_mock: HTTPXMock, retry_after: str) -> None:
    httpx_mock.add_response(status_code=429, headers={"retry-after": retry_after})
    httpx_mock.add_response(status_code=200, json={"ok": True})


@pytest.mark.parametrize("service_cls", LLM_SERVICES)
async def test_llm_services_wait_retry_after_up_to_600_seconds(
    service_cls: type[BaseService],
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    httpx_mock: HTTPXMock,
    async_sleeps: list[float],
):
    _rate_limited_then_ok(httpx_mock, "600")
    service = service_cls(config=config, execution_context=execution_context)

    response = await service.request_async("POST", "/llm")

    assert response.status_code == 200
    assert async_sleeps == [600.0]


@pytest.mark.parametrize("service_cls", LLM_SERVICES)
async def test_llm_services_cap_retry_after_at_600_seconds(
    service_cls: type[BaseService],
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    httpx_mock: HTTPXMock,
    async_sleeps: list[float],
):
    _rate_limited_then_ok(httpx_mock, "900")
    service = service_cls(config=config, execution_context=execution_context)

    await service.request_async("POST", "/llm")

    assert async_sleeps == [600.0]


def test_llm_service_sync_request_waits_retry_after_up_to_600_seconds(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    httpx_mock: HTTPXMock,
    sync_sleeps: list[float],
):
    _rate_limited_then_ok(httpx_mock, "600")
    service = UiPathLlmChatService(config=config, execution_context=execution_context)

    service.request("POST", "/llm")

    assert sync_sleeps == [600.0]


async def test_other_services_still_cap_retry_after_at_120_seconds(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    httpx_mock: HTTPXMock,
    async_sleeps: list[float],
):
    _rate_limited_then_ok(httpx_mock, "600")
    service = AssetsService(config=config, execution_context=execution_context)

    await service.request_async("GET", "/assets")

    assert async_sleeps == [120.0]
