"""These tests use the local uipath-evals, a released uipath installs one from the pinned range."""

import tomllib
from importlib.metadata import version
from pathlib import Path

from packaging.requirements import Requirement


def test_the_tests_run_on_a_version_that_a_release_can_install() -> None:
    pyproject = Path(__file__).parents[2] / "pyproject.toml"
    dependencies = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"][
        "dependencies"
    ]
    pin = next(
        requirement
        for requirement in map(Requirement, dependencies)
        if requirement.name == "uipath-evals"
    )
    assert version("uipath-evals") in pin.specifier, (
        "Move the uipath-evals pin in packages/uipath/pyproject.toml in this PR."
    )
