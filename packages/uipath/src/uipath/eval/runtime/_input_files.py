"""Finds evaluation inputs saved before an agent's input changed to or from a file."""

from typing import Any

from uipath.runtime.errors import (
    UiPathErrorCategory,
    UiPathErrorCode,
    UiPathRuntimeError,
)

from ..mocks._file_inputs import is_file_schema

_FILE_KEYS = {"ID", "FullName", "MimeType"}
_EMPTY: tuple[Any, ...] = (None, "", {}, [])
_JSON_TYPES: tuple[tuple[type | tuple[type, ...], str], ...] = (
    (bool, "boolean"),
    (str, "string"),
    ((int, float), "number"),
    (list, "array"),
    (dict, "object"),
)


def check_file_inputs(
    inputs: dict[str, Any], schema: dict[str, Any] | None, *, low_code: bool
) -> None:
    """Refuse an input that is a file where the agent wants none, or the other way around.

    The agent would start with an input it can't use, and a low-code agent then
    calls its tools with a file that isn't there until it runs out of iterations.
    Only this mix-up is refused: other inputs that don't follow the schema can work.

    Args:
        inputs: The input that the agent is about to get.
        schema: The input schema of the agent.
        low_code: Whether the agent is a low-code one, which can only read the
            files that its schema declares. A coded agent can read a file from an
            object without declared fields.

    Raises:
        UiPathRuntimeError: If an input was saved for another type.
    """
    properties = (schema or {}).get("properties")
    if not isinstance(properties, dict):
        return
    problems = [
        problem
        for name, value in inputs.items()
        if name in properties
        and (problem := _mismatch(name, value, properties[name], schema, low_code))
    ]
    if problems:
        raise UiPathRuntimeError(
            UiPathErrorCode.INPUT_INVALID_JSON,
            "Input type changed",
            f"The input type changed: {'; '.join(problems)}. "
            "Open this evaluation, set the input again and save it.",
            UiPathErrorCategory.USER,
            include_traceback=False,
        )


def _mismatch(
    name: str, value: Any, field: Any, root: dict[str, Any] | None, low_code: bool
) -> str | None:
    if value in _EMPTY:
        return None
    options = _options(field, root or {})
    # A schema that can't be read, or that accepts anything, refuses nothing.
    if not options:
        return None
    if _is_file(value):
        if any(_accepts_file(option, low_code) for option in options):
            return None
        kinds = " or ".join(dict.fromkeys(str(o.get("type")) for o in options))
        return f"'{name}' is a file in this evaluation, but the agent now expects type {kinds}"
    if all(is_file_schema(option) for option in options) and not _has_id(value):
        return (
            f"the agent now expects a file for '{name}', "
            f"but this evaluation has a value of type {_type_name(value)}"
        )
    return None


def _options(field: Any, root: dict[str, Any], depth: int = 0) -> list[dict[str, Any]]:
    """The types that a field can have, or none when that isn't known."""
    if not isinstance(field, dict) or depth > 10:
        return []
    if is_file_schema(field):
        return [field]
    ref = field.get("$ref")
    if isinstance(ref, str):
        target: Any = root
        for part in ref.removeprefix("#/").split("/"):
            target = target.get(part) if isinstance(target, dict) else None
        return _options(target, root, depth + 1)
    if isinstance(field.get("allOf"), list):
        rest = {key: value for key, value in field.items() if key != "allOf"}
        return _all_of([*field["allOf"], rest], root, depth)
    for key in ("anyOf", "oneOf"):
        if isinstance(field.get(key), list):
            found = [
                _options(branch, root, depth + 1)
                for branch in field[key]
                if not (isinstance(branch, dict) and branch.get("type") == "null")
            ]
            return [o for group in found for o in group] if all(found) else []
    declared = field.get("type")
    if isinstance(declared, list):
        return [{**field, "type": t} for t in declared if t != "null"]
    return [field] if isinstance(declared, str) else []


def _all_of(
    branches: list[Any], root: dict[str, Any], depth: int
) -> list[dict[str, Any]]:
    """The type that a value has when it follows every branch, or none when that isn't known."""
    merged: dict[str, Any] = {}
    unclear = False
    for branch in branches:
        options = _options(branch, root, depth + 1)
        if options and all(is_file_schema(option) for option in options):
            return options
        if len(options) != 1:
            # A branch with only a title or description says nothing about the type.
            unclear |= bool(options) or not _is_annotation(branch)
            continue
        [option] = options
        unclear |= merged.get("type", option["type"]) != option["type"]
        merged["type"] = option["type"]
        if isinstance(option.get("properties"), dict):
            merged["properties"] = {
                **merged.get("properties", {}),
                **option["properties"],
            }
    return [merged] if "type" in merged and not unclear else []


def _is_annotation(branch: Any) -> bool:
    return isinstance(branch, dict) and branch.keys() <= {
        "title",
        "description",
        "default",
        "examples",
    }


def _accepts_file(option: dict[str, Any], low_code: bool) -> bool:
    if is_file_schema(option):
        return True
    if option["type"] != "object":
        return False
    properties = option.get("properties")
    if isinstance(properties, dict) and properties:
        return "id" in {key.lower() for key in properties}
    return not low_code


def _is_file(value: Any) -> bool:
    return isinstance(value, dict) and _FILE_KEYS <= value.keys()


def _has_id(value: Any) -> bool:
    return isinstance(value, dict) and "id" in {str(key).lower() for key in value}


def _type_name(value: Any) -> str:
    return next(
        (name for kind, name in _JSON_TYPES if isinstance(value, kind)),
        type(value).__name__,
    )
