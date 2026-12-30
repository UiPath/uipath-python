"""Tests for the ``version`` resource overwrite type: a ``Version`` sub-binding."""

from typing import Any

import pytest

from uipath.platform.common import (
    ResourceOverwriteParser,
    VersionResourceOverwrite,
)


def _parse(key: str, entry: dict[str, Any]) -> VersionResourceOverwrite:
    ow = ResourceOverwriteParser.parse(key, entry)
    assert isinstance(ow, VersionResourceOverwrite)
    return ow


@pytest.mark.parametrize(
    "version",
    ["latest", "3", "approved", f"sha256:{'a' * 64}"],
)
def test_the_version_is_kept_as_sent(version: str) -> None:
    ow = _parse("version.finance.Version", {"version": version})
    assert (ow.version, ow.problem) == (version, None)
    assert (ow.resource_identifier, ow.folder_identifier) == (version, "")


@pytest.mark.parametrize("entry", [{}, {"version": ""}, {"version": "  "}])
def test_an_entry_without_a_version_has_none(entry: dict[str, Any]) -> None:
    ow = _parse("version.finance.Version", entry)
    assert (ow.version, ow.problem) == (None, None)


def test_other_fields_are_ignored() -> None:
    ow = _parse("version.finance.Version", {"version": "3", "name": "ops"})
    assert ow.version == "3"


def test_an_invalid_entry_parses_with_its_problem() -> None:
    ow = _parse("version.finance.Version", {"version": ["3"]})
    assert ow.version is None
    assert ow.problem == "version: Input should be a valid string"


@pytest.mark.parametrize(
    ("key", "respelled"),
    [
        ("version.finance.Version", "version.finance.Version"),
        ("VeRsIoN.finance.Version", "version.finance.Version"),
    ],
)
def test_the_type_is_respelled_and_known(key: str, respelled: str) -> None:
    assert ResourceOverwriteParser.in_this_sdks_spelling(key) == respelled
    assert ResourceOverwriteParser.knows(respelled)
