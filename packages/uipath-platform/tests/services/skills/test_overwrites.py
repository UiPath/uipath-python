"""Tests for applying ``skillBundle`` resource overwrites to a bundle reference."""

from typing import Any

import pytest

from uipath.platform.common import ResourceOverwrite, ResourceOverwriteParser
from uipath.platform.common._bindings import GenericResourceOverwrite
from uipath.platform.skills import SkillBundleRef, VersionMode
from uipath.platform.skills._overwrites import (
    InvalidSkillBundleOverwrite,
    apply_skill_bundle_overwrite,
)


def _ctx(entries: dict[str, dict[str, Any]]) -> dict[str, ResourceOverwrite]:
    return {k: ResourceOverwriteParser.parse(k, v) for k, v in entries.items()}


def _entry(**fields: Any) -> dict[str, Any]:
    """A full overwrite entry: ``finance`` pinned to v3 in ``Shared/Skills``."""
    return {"name": "finance", "folderPath": "Shared/Skills", "version": "3", **fields}


def _pinned(**overrides: Any) -> SkillBundleRef:
    """A design-time ref: ``finance`` pinned to v3 in ``Shared/Skills``."""
    values: dict[str, Any] = {
        "name": "finance",
        "folderPath": "Shared/Skills",
        "versionMode": "pinned",
        "version": "3",
    }
    values.update(overrides)
    return SkillBundleRef.model_validate(values)


@pytest.mark.parametrize(
    ("entries", "version"),
    [
        (
            {
                "skillBundle.finance": _entry(version="1"),
                "skillBundle.finance.Shared/Skills": _entry(version="2"),
            },
            "2",
        ),
        ({"skillBundle.finance": _entry(version="5")}, "5"),
        ({"skillBundle.finance.Shared/Skills": _entry(version="6")}, "6"),
    ],
    ids=["folder-key-wins", "bare-key", "folder-key-alone"],
)
def test_the_most_specific_key_applies(
    entries: dict[str, dict[str, Any]], version: str
) -> None:
    out = apply_skill_bundle_overwrite(_pinned(), _ctx(entries))
    assert (out.folder_path, out.version) == ("Shared/Skills", version)


def test_a_dotted_bundle_name_gets_its_overwrite() -> None:
    ref = SkillBundleRef(name="my.bundle", version_mode=VersionMode.PINNED, version="1")
    out = apply_skill_bundle_overwrite(
        ref,
        _ctx({"skillBundle.my.bundle": _entry(name="my.bundle", version="4")}),
    )
    assert (out.name, out.folder_path, out.version) == (
        "my.bundle",
        "Shared/Skills",
        "4",
    )


def test_an_overwrite_replaces_everything_but_the_name() -> None:
    ref = _pinned()
    out = apply_skill_bundle_overwrite(
        ref,
        _ctx(
            {
                "skillBundle.finance": {
                    "name": "finance-eu",
                    "folderPath": "Prod",
                    "version": "latest",
                },
                "process.Other": {"name": "x", "folderPath": "y"},
            }
        ),
    )
    assert (out.name, out.lookup_name) == ("finance", "finance-eu")
    assert (out.folder_path, out.version_mode, out.version) == (
        "Prod",
        VersionMode.LATEST,
        None,
    )
    assert ref == _pinned()


_DIGEST = "sha256:" + "c0" * 32


@pytest.mark.parametrize(
    ("version", "mode", "kept"),
    [
        ("latest", VersionMode.LATEST, None),
        ("Latest", VersionMode.LATEST, None),
        ("lateſt", VersionMode.PINNED, "lateſt"),
        ("7", VersionMode.PINNED, "7"),
        ("reviewed", VersionMode.PINNED, "reviewed"),
        (_DIGEST, VersionMode.PINNED, _DIGEST),
    ],
    ids=["latest", "latest-any-case", "non-ascii-latest", "number", "tag", "digest"],
)
@pytest.mark.parametrize(
    "declared",
    [_pinned(), SkillBundleRef(name="finance", folder_path="Shared/Skills")],
    ids=["declared-pinned", "declared-latest"],
)
def test_the_version_selects_the_mode(
    declared: SkillBundleRef, version: str, mode: VersionMode, kept: str | None
) -> None:
    out = apply_skill_bundle_overwrite(
        declared, _ctx({"skillBundle.finance": _entry(version=version)})
    )
    assert (out.version_mode, out.version) == (mode, kept)


@pytest.mark.parametrize("version", [None, ""], ids=["missing", "empty"])
@pytest.mark.parametrize(
    "declared",
    [
        _pinned(version=_DIGEST),
        SkillBundleRef(name="finance", folder_path="Shared/Skills"),
    ],
    ids=["declared-pinned", "declared-latest"],
)
def test_an_overwrite_without_a_version_keeps_the_declared_one(
    declared: SkillBundleRef, version: str | None
) -> None:
    # A debug run inside a solution receives name and folder only.
    entry: dict[str, Any] = {"name": "finance-dev", "folderPath": "Solution/Skills"}
    if version is not None:
        entry["version"] = version
    out = apply_skill_bundle_overwrite(declared, _ctx({"skillBundle.finance": entry}))
    assert (out.lookup_name, out.folder_path) == ("finance-dev", "Solution/Skills")
    assert (out.version_mode, out.version) == (declared.version_mode, declared.version)


def test_a_version_mode_field_does_not_change_the_version() -> None:
    entry = {"name": "finance", "folderPath": "Prod", "versionMode": "latest"}
    out = apply_skill_bundle_overwrite(_pinned(), _ctx({"skillBundle.finance": entry}))
    assert (out.version_mode, out.version) == (VersionMode.PINNED, "3")


def test_an_overwrite_matching_the_declared_ref_changes_nothing() -> None:
    out = apply_skill_bundle_overwrite(
        _pinned(), _ctx({"skillBundle.finance": _entry()})
    )
    assert out == _pinned()
    assert out.source_name is None


@pytest.mark.parametrize(
    "overwrites",
    [
        None,
        {},
        _ctx({"skillBundle.ops": _entry(name="ops", version="9")}),
        _ctx({"skillBundle.finance.Other": _entry(version="8")}),
        _ctx({"asset.finance": {"name": "B", "folderPath": "F"}}),
        {
            "skillBundle.finance": GenericResourceOverwrite(
                resource_type="asset", name="B", folder_path="F"
            )
        },
    ],
    ids=[
        "no-context",
        "empty",
        "other-bundle",
        "other-folder",
        "other-kind",
        "wrong-type-under-key",
    ],
)
def test_nothing_matching_returns_the_ref_itself(
    overwrites: dict[str, ResourceOverwrite] | None,
) -> None:
    ref = _pinned()
    assert apply_skill_bundle_overwrite(ref, overwrites) is ref


def test_a_folder_key_is_not_tried_for_a_ref_without_a_folder() -> None:
    ref = SkillBundleRef(name="finance")
    ows = _ctx({"skillBundle.finance.Shared/Skills": _entry(version="8")})
    assert apply_skill_bundle_overwrite(ref, ows) is ref


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        (
            {"skillBundle.finance": _entry(name="../x")},
            "invalid overwrite 'skillBundle.finance': Value error, a skill bundle "
            "name must be a single folder name",
        ),
        (
            {"skillBundle.finance": _entry(folderPath=None)},
            "invalid overwrite 'skillBundle.finance': folderPath: Field required",
        ),
        (
            {
                "skillBundle.finance.Shared/Skills": _entry(name="../x"),
                "skillBundle.finance": _entry(version="5"),
            },
            "invalid overwrite 'skillBundle.finance.Shared/Skills': Value error, a "
            "skill bundle name must be a single folder name; the less specific key "
            "'skillBundle.finance' was not tried",
        ),
    ],
    ids=["unsafe-name", "no-folder", "folder-key"],
)
def test_an_invalid_overwrite_raises_instead_of_falling_back(
    entries: dict[str, dict[str, Any]], message: str
) -> None:
    entries = {
        k: {f: v for f, v in e.items() if v is not None} for k, e in entries.items()
    }
    with pytest.raises(InvalidSkillBundleOverwrite) as info:
        apply_skill_bundle_overwrite(_pinned(), _ctx(entries))
    assert str(info.value) == message


DIGEST = f"sha256:{'c' * 64}"


@pytest.mark.parametrize(
    ("entries", "mode", "version"),
    [
        (
            {
                "skillBundle.finance": _entry(version="1"),
                "version.finance.Version": {"version": DIGEST},
            },
            VersionMode.PINNED,
            DIGEST,
        ),
        (
            {
                "skillBundle.finance": _entry(version="1"),
                "version.finance.Version": {"version": "Latest"},
            },
            VersionMode.LATEST,
            None,
        ),
        ({"version.finance.Version": {"version": DIGEST}}, VersionMode.PINNED, DIGEST),
        ({"version.FINANCE.version": {"version": "7"}}, VersionMode.PINNED, "7"),
        (
            {
                "version.finance.Version": {"version": "1"},
                "version.finance.Shared/Skills.Version": {"version": "2"},
            },
            VersionMode.PINNED,
            "2",
        ),
        (
            {
                "version.FINANCE.Version": {"version": "1"},
                "version.finance.Version": {"version": "2"},
            },
            VersionMode.PINNED,
            "2",
        ),
        (
            {
                "skillBundle.finance": _entry(version="1"),
                "version.finance.Version": {"version": ""},
            },
            VersionMode.PINNED,
            "1",
        ),
        ({"version.ops.Version": {"version": "9"}}, VersionMode.PINNED, "3"),
    ],
    ids=[
        "child-wins-over-parent",
        "child-latest",
        "child-without-parent",
        "child-key-in-another-case",
        "folder-child-wins",
        "exact-case-wins",
        "blank-child-keeps-parent",
        "other-bundles-child",
    ],
)
def test_a_version_sub_binding_sets_the_version(
    entries: dict[str, dict[str, Any]], mode: VersionMode, version: str | None
) -> None:
    out = apply_skill_bundle_overwrite(_pinned(), _ctx(entries))
    assert (out.name, out.folder_path, out.version_mode, out.version) == (
        "finance",
        "Shared/Skills",
        mode,
        version,
    )


def test_a_version_sub_binding_keeps_the_parents_target() -> None:
    entries = {
        "skillBundle.finance": _entry(name="finance-eu", folderPath="Prod/Skills"),
        "version.finance.Version": {"version": "8"},
    }
    out = apply_skill_bundle_overwrite(_pinned(), _ctx(entries))
    assert (out.source_name, out.folder_path, out.version) == (
        "finance-eu",
        "Prod/Skills",
        "8",
    )


def test_an_invalid_version_sub_binding_raises() -> None:
    entries = {
        "skillBundle.finance": _entry(version="1"),
        "version.finance.Version": {"version": ["2"]},
    }
    with pytest.raises(InvalidSkillBundleOverwrite) as info:
        apply_skill_bundle_overwrite(_pinned(), _ctx(entries))
    assert str(info.value) == (
        "invalid overwrite 'version.finance.Version': "
        "version: Input should be a valid string"
    )
