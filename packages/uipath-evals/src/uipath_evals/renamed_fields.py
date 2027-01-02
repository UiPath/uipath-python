"""The field names of an execution before uipath 2.12, kept for existing custom evaluators until 3.0."""

import warnings
from collections.abc import Mapping
from typing import Any

_RENAMED_FIELDS = {
    "agent_output": "workload_output",
    "agent_trace": "workload_trace",
}


def warn_renamed_field(old_name: str, stacklevel: int) -> None:
    """Tell the caller which name to use instead."""
    warnings.warn(
        f"{old_name} is deprecated and will be removed in uipath 3.0; "
        f"use {_RENAMED_FIELDS[old_name]} instead.",
        FutureWarning,
        stacklevel=stacklevel + 1,
    )


def with_new_names(values: Mapping[str, Any], stacklevel: int) -> dict[str, Any]:
    """Return the values with every old name replaced."""
    renamed = dict(values)
    for old_name, new_name in _RENAMED_FIELDS.items():
        if old_name not in renamed:
            continue
        warn_renamed_field(old_name, stacklevel=stacklevel + 1)
        # When code that supports both versions sets both, the new name wins.
        renamed.setdefault(new_name, renamed.pop(old_name))
    return renamed
