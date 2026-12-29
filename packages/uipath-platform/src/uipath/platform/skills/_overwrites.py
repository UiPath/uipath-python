"""Deploy-time overrides for skill bundles, read from the SDK's resource-overwrite context."""

from __future__ import annotations

import logging
from typing import Mapping

from pydantic import ValidationError

from ..common._bindings import (
    ResourceOverwrite,
    SkillBundleResourceOverwrite,
    VersionMode,
    VersionResourceOverwrite,
    _resource_overwrites,
)
from ._constants import (
    OVERWRITE_TYPE,
    VERSION_OVERWRITE_SUFFIX,
    VERSION_OVERWRITE_TYPE,
)
from .skills import SkillBundleRef

logger = logging.getLogger(__name__)


class InvalidSkillBundleOverwrite(Exception):
    """The deploy-time override of a bound bundle is not a valid binding."""


def current_overwrites() -> Mapping[str, ResourceOverwrite] | None:
    """The resource overwrites active for this run, if a context installed them.

    Returns:
        The map ``ResourceOverwritesContext`` set, keyed
        ``<type>.<name>[.<folder>]``, or ``None`` outside such a context.
    """
    return _resource_overwrites.get()


def apply_skill_bundle_overwrite(
    ref: SkillBundleRef, overwrites: Mapping[str, ResourceOverwrite] | None
) -> SkillBundleRef:
    """The reference with its ``skillBundle.<name>[.<folder>]`` override applied.

    ``skillBundle.<name>.<folder>`` wins over ``skillBundle.<name>``. The
    override replaces the folder of the declared reference, and its version
    when the override has one: ``latest`` takes the newest version, any other
    value pins it. Without a version the declared one is kept. Its ``name``
    only changes the lookup target (``source_name``), so ``ref.name`` stays the
    agent-side identity. An invalid override is never replaced by the declared
    reference: a broken pin must not load another version.

    A ``Version`` sub-binding entry, ``version.<name>[.<folder>].Version`` in
    any case, sets the version instead of the ``skillBundle`` entry's own, and
    applies without a ``skillBundle`` entry too.

    Args:
        ref: The bound bundle as the agent declares it.
        overwrites: The active overwrite map, usually ``current_overwrites()``.

    Returns:
        A new reference built from the override, or ``ref`` itself when
        nothing matches or the map is empty.

    Raises:
        InvalidSkillBundleOverwrite: The matching override is not a valid
            binding; the message says which key and why.
    """
    if not overwrites:
        return ref
    child_version = _version_child(ref, overwrites)
    candidates = (
        [f"{OVERWRITE_TYPE}.{ref.name}.{ref.folder_path}"] if ref.folder_path else []
    )
    candidates.append(f"{OVERWRITE_TYPE}.{ref.name}")
    for key in candidates:
        overwrite = overwrites.get(key)
        if not isinstance(overwrite, SkillBundleResourceOverwrite):
            continue
        problem = overwrite.problem
        if problem is None:
            version_mode, version = _mode_and_version(
                ref, child_version if child_version is not None else overwrite.version
            )
            try:
                return SkillBundleRef(
                    name=ref.name,
                    source_name=None if overwrite.name == ref.name else overwrite.name,
                    folder_path=overwrite.folder_path,
                    version_mode=version_mode,
                    version=version,
                )
            except ValidationError as e:
                problem = _first_error(e)
        bare_key = f"{OVERWRITE_TYPE}.{ref.name}"
        if key != bare_key and bare_key in overwrites:
            problem += f"; the less specific key '{bare_key}' was not tried"
        raise InvalidSkillBundleOverwrite(f"invalid overwrite '{key}': {problem}")
    if child_version is None:
        return ref
    version_mode, version = _mode_and_version(ref, child_version)
    return SkillBundleRef(
        name=ref.name,
        source_name=ref.source_name,
        folder_path=ref.folder_path,
        version_mode=version_mode,
        version=version,
    )


def _version_child(
    ref: SkillBundleRef, overwrites: Mapping[str, ResourceOverwrite]
) -> str | None:
    """The version of the ``Version`` sub-binding entry for ``ref``, if any.

    ``version.<name>.<folder>.Version`` wins over ``version.<name>.Version``.
    Keys match in any case; an exact match wins over one in another case.

    Raises:
        InvalidSkillBundleOverwrite: The matching entry is not valid.
    """
    parent_keys = [f"{ref.name}.{ref.folder_path}"] if ref.folder_path else []
    parent_keys.append(ref.name)
    entries = {
        key: entry
        for key, entry in overwrites.items()
        if isinstance(entry, VersionResourceOverwrite)
    }
    in_lower_case = {key.lower(): key for key in reversed(list(entries))}
    for parent_key in parent_keys:
        wanted = f"{VERSION_OVERWRITE_TYPE}.{parent_key}.{VERSION_OVERWRITE_SUFFIX}"
        key = wanted if wanted in entries else in_lower_case.get(wanted.lower())
        if key is None:
            continue
        entry = entries[key]
        if entry.problem is not None:
            raise InvalidSkillBundleOverwrite(
                f"invalid overwrite '{key}': {entry.problem}"
            )
        return entry.version
    return None


def _mode_and_version(
    ref: SkillBundleRef, version: str | None
) -> tuple[VersionMode, str | None]:
    """The mode and version an override's ``version`` selects for ``ref``."""
    if version is None:
        return ref.version_mode, ref.version
    if version.isascii() and version.casefold() == VersionMode.LATEST.value:
        return VersionMode.LATEST, None
    return VersionMode.PINNED, version


def _first_error(error: ValidationError) -> str:
    """The first validation message on one line, instead of pydantic's report."""
    return str(error.errors()[0]["msg"])
