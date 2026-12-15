import importlib.metadata
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from uipath.platform.common import _user_agent
from uipath.platform.common._user_agent import user_agent_value

PREFIX = "UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.DocumentsService.extract"


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    _user_agent._versions.cache_clear()
    yield
    _user_agent._versions.cache_clear()


def site_packages(root: Path, *folders: str) -> str:
    """Make a folder holding the given dist-info folders, and return its path."""
    root.mkdir(parents=True, exist_ok=True)
    for folder in folders:
        (root / folder).mkdir()
    return str(root)


def test_reads_the_versions_from_the_dist_info_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = site_packages(
        tmp_path,
        "uipath-2.15.17.dist-info",
        "uipath_platform-0.3.41.dist-info",
        "UiPath.LangChain-0.9.1.dist-info",
        "uipath_core-0.5.6.dist-info",
        "httpx-0.28.1.dist-info",
        "uipathx-1.0.0.dist-info",
        "uipath_platform",
    )
    monkeypatch.setattr(sys, "path", [path])

    assert user_agent_value("DocumentsService.extract") == (
        f"{PREFIX}/2.15.17 uipath-core/0.5.6 uipath-langchain/0.9.1 uipath-platform/0.3.41"
    )


def test_the_first_path_with_a_package_wins(tmp_path: Path) -> None:
    first = site_packages(tmp_path / "a", "uipath_platform-0.3.41.dist-info")
    second = site_packages(
        tmp_path / "b",
        "uipath_platform-0.3.50.dist-info",
        "uipath_core-0.5.6.dist-info",
    )

    assert _user_agent._uipath_dist_infos([first, second]) == {
        "uipath-platform": "0.3.41",
        "uipath-core": "0.5.6",
    }


@pytest.mark.parametrize(
    ("folders", "expected"),
    [
        (["uipath-2.15.9.dist-info", "uipath-2.15.17.dist-info"], "2.15.17"),
        (["uipath-2.16.0rc1.dist-info", "uipath-2.16.0.dist-info"], "2.16.0"),
        (["uipath-2.16.0.dist-info", "uipath-2.16.0rc1.dist-info"], "2.16.0"),
    ],
)
def test_the_highest_version_wins_within_one_path(
    tmp_path: Path, folders: list[str], expected: str
) -> None:
    path = site_packages(tmp_path, *folders)

    assert _user_agent._uipath_dist_infos([path]) == {"uipath": expected}


def test_skips_paths_it_cannot_list(tmp_path: Path) -> None:
    archive = tmp_path / "packages.zip"
    archive.write_bytes(b"")
    path = site_packages(tmp_path / "site", "uipath_core-0.5.6.dist-info")

    assert _user_agent._uipath_dist_infos(
        [str(tmp_path / "missing"), str(archive), path]
    ) == {"uipath-core": "0.5.6"}


def test_leaves_out_names_that_would_break_the_header(tmp_path: Path) -> None:
    path = site_packages(
        tmp_path,
        "uipath_core-.dist-info",
        "uipath_core.dist-info",
        "uipath_bad name-1.0.0.dist-info",
        "uipath_runtime-0.1 beta.dist-info",
        "uipath_platform-0.3.41.dist-info",
    )

    assert _user_agent._uipath_dist_infos([path]) == {"uipath-platform": "0.3.41"}


def test_falls_back_to_the_metadata_for_the_uipath_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = site_packages(tmp_path, "uipath_platform-0.3.41.dist-info")
    monkeypatch.setattr(sys, "path", [path])
    monkeypatch.setattr(importlib.metadata, "version", lambda _: "2.15.17")

    assert user_agent_value("DocumentsService.extract") == (
        f"{PREFIX}/2.15.17 uipath-platform/0.3.41"
    )


def test_says_unknown_when_uipath_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_installed(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(sys, "path", [site_packages(tmp_path)])
    monkeypatch.setattr(importlib.metadata, "version", not_installed)

    assert user_agent_value("DocumentsService.extract") == f"{PREFIX}/unknown"


def test_reads_the_installed_packages_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    scan = _user_agent._uipath_dist_infos

    def counted(paths: list[str]) -> dict[str, str]:
        calls.append("scan")
        return scan(paths)

    monkeypatch.setattr(_user_agent, "_uipath_dist_infos", counted)
    monkeypatch.setattr(
        sys, "path", [site_packages(tmp_path, "uipath-2.15.17.dist-info")]
    )

    user_agent_value("DocumentsService.extract")
    user_agent_value("DocumentsService.classify")

    assert calls == ["scan"]


def test_matches_the_installed_metadata() -> None:
    tokens = _user_agent._versions().split(" ")

    for package in ("uipath-core", "uipath-platform"):
        assert f"{package}/{importlib.metadata.version(package)}" in tokens
