"""A simulated result of the wrong type says which tool and what it got."""

from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from uipath.eval.mocks import mockable
from uipath.eval.mocks._mock_context import mocker_context
from uipath.eval.mocks._mocker import Mocker
from uipath.eval.mocks._simulated_error import UiPathSimulationUserError
from uipath.runtime.errors import UiPathErrorCategory


class Order(BaseModel):
    id: int


@dataclass
class Receipt:
    id: int


@mockable()
async def create_order() -> dict[str, Any]:
    raise NotImplementedError()


@mockable()
async def get_order() -> Order:
    raise NotImplementedError()


@mockable()
async def get_receipt() -> Receipt:
    raise NotImplementedError()


@mockable()
def create_order_sync() -> dict[str, Any]:
    raise NotImplementedError()


@mockable()
async def find_order() -> dict[str, Any] | None:
    raise NotImplementedError()


@mockable()
async def describe() -> str:
    raise NotImplementedError()


@mockable()
async def list_ids() -> list[int]:
    raise NotImplementedError()


class Returns(Mocker):
    def __init__(self, value: Any) -> None:
        self.value = value

    async def response(self, func, params, invocation):
        return self.value


@pytest.fixture
def simulate():
    yield lambda value: mocker_context.set(Returns(value))
    mocker_context.set(None)


@pytest.mark.parametrize("tool", [create_order, get_order, get_receipt])
@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("secret-text", "text"),
        (["secret-item"], "a list"),
        (7719, "a number"),
        (True, "true or false"),
        (None, "null"),
    ],
)
async def test_value_that_is_not_an_object(simulate, tool, value, kind):
    simulate(value)

    with pytest.raises(UiPathSimulationUserError) as raised:
        await tool()

    info = raised.value.error_info
    name = tool.__name__
    assert info.category == UiPathErrorCategory.USER
    assert info.title == f"Could not simulate '{name}'"
    assert info.detail == (
        f"The simulated result of '{name}' has to be an object, but it is {kind}. "
        "Change what the simulation returns for this tool."
    )
    assert raised.value.__suppress_context__


async def test_optional_object(simulate):
    simulate("secret-text")
    with pytest.raises(UiPathSimulationUserError):
        await find_order()

    simulate(None)
    assert await find_order() is None


def test_sync_tool(simulate):
    simulate("secret-text")

    with pytest.raises(UiPathSimulationUserError):
        create_order_sync()


async def test_valid_object(simulate):
    simulate({"id": 7719})

    assert await create_order() == {"id": 7719}
    assert await get_order() == Order(id=7719)
    assert await get_receipt() == Receipt(id=7719)


async def test_plain_typed_tools(simulate):
    simulate("done")
    assert await describe() == "done"

    simulate([1, 2])
    assert await list_ids() == [1, 2]


@pytest.mark.parametrize(
    ("tool", "value"),
    [(describe, {"id": 1}), (list_ids, "text"), (get_order, {"id": "not a number"})],
)
async def test_other_mismatches_raise_as_before(simulate, tool, value):
    simulate(value)

    with pytest.raises(ValidationError):
        await tool()
