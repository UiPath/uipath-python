"""Body keys given as paths, expanded into the nested body a connector expects."""

import re
from typing import Any

_INDEXED_SEGMENT_RE = re.compile(r"^(.*?)\[(\d+)]$")
_WILDCARD_SUFFIX = "[*]"


def _is_path_key(key: str) -> bool:
    return "." in key or "[" in key


def expand_body_paths(body: dict[str, Any]) -> dict[str, Any]:
    """Build the nested body a connector expects from a body whose keys are paths.

    `{"fields.summary": "x"}` becomes `{"fields": {"summary": "x"}}`. A segment
    can address an array item (`items[2].name`) or every item of an array
    (`items[*].name`). Keys without a path are copied as they are, and nested
    values are never rewritten. A body with no path key is returned untouched.

    The caller's body is never changed: when a path is expanded, the dicts and
    lists it could write into are copied first.
    """
    if not any(isinstance(key, str) and _is_path_key(key) for key in body):
        return body

    output: dict[str, Any] = {}
    for key, value in body.items():
        # Copied, so a later path writes into the copy and not the caller's value
        value = _copy_containers(value)
        if isinstance(key, str) and _is_path_key(key):
            _assign_path(output, key, value)
        else:
            output[key] = value
    return output


def _copy_containers(value: Any) -> Any:
    """Copy the dicts and lists of a value; every other value is kept as it is."""
    if isinstance(value, dict):
        return {key: _copy_containers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_containers(item) for item in value]
    return value


def _assign_path(target: dict[str, Any], path: str, value: Any) -> None:
    segments = path.split(".")
    current = target

    for index, segment in enumerate(segments):
        is_last = index == len(segments) - 1

        indexed = _INDEXED_SEGMENT_RE.match(segment)
        if indexed:
            items = _list_in(current, indexed.group(1))
            position = int(indexed.group(2))
            while len(items) <= position:
                items.append({})
            if is_last:
                items[position] = value
                return
            current = _dict_at(items, position)
            continue

        if segment.endswith(_WILDCARD_SUFFIX):
            key = segment[: -len(_WILDCARD_SUFFIX)]
            _assign_to_every_item(current, key, ".".join(segments[index + 1 :]), value)
            return

        if is_last:
            current[segment] = value
            return
        current = _dict_in(current, segment)


def _list_in(parent: dict[str, Any], key: str) -> list[Any]:
    existing = parent.get(key)
    if isinstance(existing, list):
        return existing
    created: list[Any] = []
    parent[key] = created
    return created


def _dict_in(parent: dict[str, Any], key: str) -> dict[str, Any]:
    existing = parent.get(key)
    if isinstance(existing, dict):
        return existing
    created: dict[str, Any] = {}
    parent[key] = created
    return created


def _dict_at(items: list[Any], position: int) -> dict[str, Any]:
    existing = items[position]
    if isinstance(existing, dict):
        return existing
    created: dict[str, Any] = {}
    items[position] = created
    return created


def _assign_to_every_item(
    parent: dict[str, Any], key: str, remaining_path: str, value: Any
) -> None:
    if isinstance(value, list):
        # Replacing the list here would drop the items the path points into
        if remaining_path:
            raise ValueError(
                f"body key '{key}[*].{remaining_path}' cannot take a list value"
            )
        # A list value replaces the whole list
        parent[key] = value
        return

    items = _list_in(parent, key)
    if not items:
        items.append({})

    for position in range(len(items)):
        item = _dict_at(items, position)
        if remaining_path:
            _assign_path(item, remaining_path, value)
        elif isinstance(value, dict):
            _merge_into(item, value)


def _merge_into(current: dict[str, Any], incoming: dict[str, Any]) -> None:
    for key, value in incoming.items():
        if isinstance(value, dict):
            _merge_into(_dict_in(current, key), value)
        else:
            current[key] = value
