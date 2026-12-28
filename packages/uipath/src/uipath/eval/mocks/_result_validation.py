"""Checks a simulated result against the return type of the tool."""

from typing import Any

from pydantic import TypeAdapter, ValidationError

from ._simulated_error import UiPathSimulationUserError

# What pydantic reports at the root when a dict, model or dataclass gets something else.
_NOT_AN_OBJECT = {"dict_type", "model_type", "model_attributes_type", "dataclass_type"}


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    return "not an object"


def validate_result(tool_name: str, return_type: Any, value: Any) -> Any:
    """Return the simulated result as the tool's return type."""
    try:
        return TypeAdapter(return_type).validate_python(value)
    except ValidationError as error:
        if not any(
            e["loc"] == () and e["type"] in _NOT_AN_OBJECT for e in error.errors()
        ):
            raise
        # from None: the pydantic error quotes the value.
        raise UiPathSimulationUserError(
            "INVALID_ANSWER_VALUE",
            f"Could not simulate '{tool_name}'",
            f"The simulated result of '{tool_name}' has to be an object, but it is "
            f"{_kind(value)}. Change what the simulation returns for this tool.",
        ) from None
