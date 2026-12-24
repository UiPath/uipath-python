"""A failed simulation keeps the reason the simulate-component API gave."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_httpx import HTTPXMock

from uipath.eval.mocks import mockable
from uipath.eval.mocks._mock_runtime import (
    clear_execution_context,
    set_execution_context,
)
from uipath.eval.mocks._mocker import UiPathMockResponseGenerationError
from uipath.eval.mocks._simulated_error import UiPathSimulatedToolError
from uipath.eval.mocks._types import (
    ComponentSimulationConfig,
    MockingContext,
    SimulationStrategy,
)
from uipath.runtime.errors import UiPathBaseRuntimeError, UiPathErrorCategory


@mockable()
async def lookup() -> str:
    raise NotImplementedError()


@pytest.fixture(autouse=True)
def simulated_lookup(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("UIPATH_URL", "https://example.com/org/tenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "test-token")
    component = ComponentSimulationConfig(
        component_id="lookup", simulation_strategy=SimulationStrategy.MOCKITO
    )
    context = MockingContext(
        strategy=None, name="run", inputs={}, components=[component]
    )
    set_execution_context(context, MagicMock(), "exec")
    yield
    clear_execution_context()


def _failed(title: str, message: str) -> dict[str, Any]:
    return {"status": 2, "error": {"title": title, "message": message}}


async def test_a_raise_rule_fails_the_tool_with_its_message(
    httpx_mock: HTTPXMock,
) -> None:
    httpx_mock.add_response(
        status_code=422, json=_failed("SIMULATED_ERROR", "register offline")
    )

    with pytest.raises(UiPathSimulatedToolError) as raised:
        await lookup()

    assert isinstance(raised.value, UiPathBaseRuntimeError)
    assert isinstance(raised.value, UiPathMockResponseGenerationError)
    assert str(raised.value) == "register offline"
    assert raised.value.error_info.title == "Simulated error from 'lookup'"
    assert raised.value.error_info.category is UiPathErrorCategory.USER


async def test_another_failure_keeps_its_message(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        status_code=402, json=_failed("LICENSING_QUOTA_EXCEEDED", "No units left")
    )

    with pytest.raises(UiPathMockResponseGenerationError, match="No units left") as e:
        await lookup()

    assert not isinstance(e.value, UiPathSimulatedToolError)


@pytest.mark.parametrize(
    "body",
    [
        {"text": "not json"},
        {"json": {"title": "Not Found"}},
        {"json": {"error": {"code": "NOT_FOUND", "message": "no route"}}},
        {"json": {"status": 404, "error": {"message": "no route"}}},
        {"json": ["no"]},
    ],
    ids=["text", "other object", "error object", "other status", "list"],
)
async def test_a_response_that_is_not_a_simulation_is_an_api_failure(
    httpx_mock: HTTPXMock, body: dict[str, Any]
) -> None:
    httpx_mock.add_response(status_code=404, **body)

    with pytest.raises(UiPathMockResponseGenerationError, match="API call failed"):
        await lookup()
