"""A tool without a behavior runs for real, and its result is left as it is."""

from typing import Any

import pytest

from uipath.eval.mocks import mockable
from uipath.eval.mocks._mock_context import mocker_context
from uipath.eval.mocks._mockito_mocker import MockitoMocker
from uipath.eval.mocks._types import (
    MockingAnswer,
    MockingAnswerType,
    MockingBehavior,
    MockingContext,
    MockitoMockingStrategy,
)


@mockable()
async def find_order() -> dict[str, Any]:
    return None  # type: ignore[return-value]


@mockable()
def find_order_sync() -> dict[str, Any]:
    return None  # type: ignore[return-value]


@pytest.fixture(autouse=True)
def only_another_tool_is_mocked():
    answer = MockingAnswer(type=MockingAnswerType.RETURN, value={})
    behavior = MockingBehavior(function="other_tool", then=[answer])
    strategy = MockitoMockingStrategy(behaviors=[behavior])
    mocker_context.set(
        MockitoMocker(MockingContext(strategy=strategy, inputs={}, name="row"))
    )
    yield
    mocker_context.set(None)


async def test_async_tool():
    assert await find_order() is None


def test_sync_tool():
    assert find_order_sync() is None
