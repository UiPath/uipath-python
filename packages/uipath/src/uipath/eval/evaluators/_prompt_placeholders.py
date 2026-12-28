"""Filling the {{Placeholders}} of a judge prompt."""

import json
import re
from collections.abc import Mapping
from typing import Any


def fill_placeholders(prompt: str, values: Mapping[str, str]) -> str:
    """Replace the known placeholders in one pass and leave any other as written."""
    # One pass, so a "{{...}}" inside the user's own input is never filled in turn.
    known = re.compile("|".join(re.escape(name) for name in values))
    return known.sub(lambda match: values[match.group()], prompt)


def as_prompt_json(value: Any) -> str:
    """Write a value the way the prompts expect it, with nothing for a missing one."""
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        # A coded agent can return a dict whose keys are dates.
        return str(value)
