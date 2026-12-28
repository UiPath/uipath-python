import importlib.metadata
import sys
from collections.abc import Callable, Iterator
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
    """Make a folder holding the given dist-info folders, and return its path.

    Each dist-info folder whose name splits into a name and a version gets a
    METADATA file that says so, as an installer writes it.
    """
    root.mkdir(parents=True, exist_ok=True)
    for folder in folders:
        (root / folder).mkdir()
        name, _, version = folder.removesuffix(".dist-info").partition("-")
        if version:
            (root / folder / "METADATA").write_text(
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            )
    return str(root)


def not_called(name: str) -> str:
    raise AssertionError(f"read the metadata of {name}")


def not_installed(name: str) -> str:
    raise importlib.metadata.PackageNotFoundError(name)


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
    monkeypatch.setattr(importlib.metadata, "version", not_called)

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
    "versions",
    [("2.16.0", "2.16.0.post1"), ("2.16.0rc1", "2.16.0rc2"), ("2.16.0rc1", "2.16.0")],
)
def test_two_folders_of_a_package_take_the_version_python_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, versions: tuple[str, str]
) -> None:
    path = site_packages(
        tmp_path, *(f"uipath_platform-{version}.dist-info" for version in versions)
    )
    # importlib.metadata searches sys.path.
    monkeypatch.setattr(sys, "path", [path, *sys.path])

    found = _user_agent._uipath_dist_infos([path])

    assert found == {"uipath-platform": importlib.metadata.version("uipath-platform")}
    assert found["uipath-platform"] in versions


def test_leaves_out_a_package_whose_two_folders_have_no_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Leftover folders without METADATA: importlib.metadata gives None. A later
    # path doesn't fill in, since Python doesn't import the package from there.
    path = site_packages(tmp_path / "a", "uipath_core-0.5.6.dist-info")
    for version in ("0.3.40", "0.3.41"):
        (tmp_path / "a" / f"uipath_platform-{version}.dist-info").mkdir()
    later = site_packages(tmp_path / "b", "uipath_platform-0.3.39.dist-info")
    monkeypatch.setattr(sys, "path", [path, later, *sys.path])

    assert _user_agent._uipath_dist_infos([path, later]) == {"uipath-core": "0.5.6"}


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


@pytest.mark.parametrize(
    ("metadata_version", "expected"),
    [(lambda _: "2.15.17", "2.15.17"), (not_installed, "unknown")],
    ids=["from_metadata", "not_installed"],
)
def test_uipath_without_a_dist_info_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    metadata_version: Callable[[str], str],
    expected: str,
) -> None:
    path = site_packages(tmp_path, "uipath_platform-0.3.41.dist-info")
    monkeypatch.setattr(sys, "path", [path])
    monkeypatch.setattr(importlib.metadata, "version", metadata_version)

    assert user_agent_value("DocumentsService.extract") == (
        f"{PREFIX}/{expected} uipath-platform/0.3.41"
    )


def test_reads_the_installed_packages_once(monkeypatch: pytest.MonkeyPatch) -> None:
    scans: list[object] = []
    scan = _user_agent._uipath_dist_infos

    def counted(paths: list[str]) -> dict[str, str]:
        scans.append(paths)
        return scan(paths)

    monkeypatch.setattr(_user_agent, "_uipath_dist_infos", counted)

    user_agent_value("DocumentsService.extract")
    user_agent_value("DocumentsService.classify")

    assert len(scans) == 1


def test_matches_the_installed_metadata() -> None:
    tokens = _user_agent._versions().split(" ")

    for package in ("uipath-core", "uipath-platform"):
        assert f"{package}/{importlib.metadata.version(package)}" in tokens
