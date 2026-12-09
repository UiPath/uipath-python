import importlib.metadata
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest

from uipath.platform.common import _user_agent
from uipath.platform.common._user_agent import user_agent_value

PREFIX = "UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.DocumentsService.extract"

Install = Callable[..., None]


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Iterator[Install]:
    """Replace the installed distributions with the given (name, version) pairs."""

    def install(*packages: tuple[str | None, str | None]) -> None:
        distributions = [SimpleNamespace(name=n, version=v) for n, v in packages]
        monkeypatch.setattr(importlib.metadata, "distributions", lambda: distributions)
        _user_agent._uipath_package_versions.cache_clear()

    monkeypatch.setattr(importlib.metadata, "version", lambda _: "2.15.17")
    yield install
    _user_agent._uipath_package_versions.cache_clear()


def test_lists_every_other_uipath_package_after_the_uipath_version(
    install: Install,
) -> None:
    install(
        ("uipath", "2.15.17"),
        ("uipath-platform", "0.3.29"),
        ("httpx", "0.28.1"),
        ("uipath_langchain", "0.9.1"),
        ("uipath-core", "0.5.6"),
    )

    assert user_agent_value("DocumentsService.extract") == (
        f"{PREFIX}/2.15.17 uipath-core/0.5.6 uipath-langchain/0.9.1 uipath-platform/0.3.29"
    )


def test_adds_nothing_without_other_uipath_packages(install: Install) -> None:
    install(("uipath", "2.15.17"), ("uipathx", "1.0.0"), ("httpx", "0.28.1"))

    assert user_agent_value("DocumentsService.extract") == f"{PREFIX}/2.15.17"


def test_keeps_the_first_install_of_a_package(install: Install) -> None:
    install(("uipath-platform", "0.3.29"), ("uipath_platform", "0.3.20"))

    assert user_agent_value("DocumentsService.extract") == (
        f"{PREFIX}/2.15.17 uipath-platform/0.3.29"
    )


def test_leaves_out_packages_that_would_break_the_header(install: Install) -> None:
    install(
        ("uipath-core", "0.5.6\r\nX-Injected: 1"),
        ("uipath-bad name", "1.0.0"),
        ("uipath-empty", ""),
        (None, None),
        ("uipath-platform", "0.3.29"),
    )

    assert user_agent_value("DocumentsService.extract") == (
        f"{PREFIX}/2.15.17 uipath-platform/0.3.29"
    )


def test_reads_the_installed_packages_once(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def distributions() -> list[SimpleNamespace]:
        nonlocal calls
        calls += 1
        return [SimpleNamespace(name="uipath-platform", version="0.3.29")]

    install()
    monkeypatch.setattr(importlib.metadata, "distributions", distributions)

    user_agent_value("DocumentsService.extract")
    user_agent_value("DocumentsService.classify")

    assert calls == 1


def test_lists_the_installed_uipath_packages() -> None:
    _user_agent._uipath_package_versions.cache_clear()
    try:
        tokens = _user_agent._uipath_package_versions().split(" ")
    finally:
        _user_agent._uipath_package_versions.cache_clear()

    for package in ("uipath-core", "uipath-platform"):
        assert f"{package}/{importlib.metadata.version(package)}" in tokens
