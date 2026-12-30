#!/usr/bin/env python3
"""Tests for verify_pypi_release.py."""

import hashlib
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

import verify_pypi_release
from verify_pypi_release import PUBLISHER, main

WHEEL = "pkg_a-1.0.0-py3-none-any.whl"
SDIST = "pkg_a-1.0.0.tar.gz"
FILES = {WHEEL: b"our wheel", SDIST: b"our sdist"}


@pytest.fixture()
def dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A repository with one package, and the files this run built."""
    package = tmp_path / "packages" / "pkg-a"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(
        '[project]\nname = "pkg-a"\nversion = "1.0.0"\n'
    )
    folder = tmp_path / "dist"
    folder.mkdir()
    (folder / ".gitignore").write_text("*")
    for name, content in FILES.items():
        (folder / name).write_bytes(content)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(verify_pypi_release.time, "sleep", lambda _: None)
    return "dist"


def _pypi(
    files: dict[str, bytes], publishers: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    pages: dict[str, Any] = {
        f"https://pypi.org/integrity/pkg-a/1.0.0/{name}/provenance": {
            "attestation_bundles": [{"publisher": p} for p in found]
        }
        for name, found in publishers.items()
    }
    if files:
        pages["https://pypi.org/pypi/pkg-a/1.0.0/json"] = {
            "urls": [
                {
                    "filename": name,
                    "digests": {"sha256": hashlib.sha256(content).hexdigest()},
                }
                for name, content in files.items()
            ]
        }
    return pages


def _run(pages: dict[str, Any], *args: str) -> int:
    with (
        mock.patch("sys.argv", ["verify_pypi_release.py", "pkg-a", *args]),
        mock.patch.object(
            verify_pypi_release, "get_json", side_effect=lambda url: pages.get(url, {})
        ),
    ):
        return main()


OURS = {name: [PUBLISHER] for name in FILES}


def test_published_in_this_run(dist: str) -> None:
    assert _run(_pypi(FILES, OURS), dist) == 0


def test_published_by_us_in_an_earlier_run(dist: str) -> None:
    rebuilt_since = {name: content + b" older build" for name, content in FILES.items()}
    assert _run(_pypi(rebuilt_since, OURS)) == 0


def test_not_on_pypi(dist: str) -> None:
    assert _run(_pypi({}, {}), dist) == 1


@pytest.mark.parametrize("args", [(), ("dist",)], ids=["skipped", "published"])
@pytest.mark.parametrize(
    "publisher",
    [
        None,
        {**PUBLISHER, "repository": "someone/uipath-python"},
        {**PUBLISHER, "workflow": "other.yml"},
        {**PUBLISHER, "environment": None},
        {"kind": "GitLab", "repository": "UiPath/uipath-python"},
    ],
    ids=["no provenance", "repository", "workflow", "environment", "kind"],
)
def test_same_version_from_somebody_else(
    dist: str, publisher: dict[str, Any] | None, args: tuple[str, ...]
) -> None:
    publishers = {name: [publisher] for name in FILES} if publisher else {}
    assert _run(_pypi(FILES, publishers), *args) == 1


def test_one_file_from_somebody_else(dist: str) -> None:
    assert _run(_pypi(FILES, {WHEEL: [PUBLISHER]})) == 1


def test_a_second_publisher_on_a_file(dist: str) -> None:
    second = {**PUBLISHER, "repository": "someone/uipath-python"}
    assert _run(_pypi(FILES, {**OURS, SDIST: [PUBLISHER, second]})) == 1


@pytest.mark.parametrize(
    "on_pypi",
    [
        {**FILES, WHEEL: b"another wheel"},
        {WHEEL: FILES[WHEEL]},
        {**FILES, "x.whl": b""},
    ],
    ids=["other content", "missing file", "extra file"],
)
def test_files_that_this_run_did_not_build(
    dist: str, on_pypi: dict[str, bytes]
) -> None:
    assert _run(_pypi(on_pypi, {name: [PUBLISHER] for name in on_pypi}), dist) == 1


def test_waits_until_pypi_lists_the_release(dist: str) -> None:
    pages = _pypi(FILES, OURS)
    answers = [{}, pages]

    def find(url: str) -> dict[str, Any]:
        return answers[0].get(url, {})

    with (
        mock.patch("sys.argv", ["verify_pypi_release.py", "pkg-a", dist]),
        mock.patch.object(verify_pypi_release, "get_json", side_effect=find),
        mock.patch.object(
            verify_pypi_release.time, "sleep", side_effect=lambda _: answers.pop(0)
        ),
    ):
        assert main() == 0
