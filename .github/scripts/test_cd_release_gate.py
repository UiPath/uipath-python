#!/usr/bin/env python3
"""Tests for the conditions in cd.yml that let uipath release after uipath-evals."""

import re
from pathlib import Path

import pytest
import yaml

JOBS = yaml.safe_load((Path(__file__).parents[1] / "workflows" / "cd.yml").read_text())[
    "jobs"
]


def _runs(condition: str, packages: list[str], results: dict[str, str]) -> bool:
    """Evaluate a job or step condition the way GitHub does."""
    expression = condition.strip().removeprefix("${{").removesuffix("}}")
    expression = expression.replace(
        "fromJson(needs.detect-publishable-packages.outputs.packages)", "packages"
    )
    expression = re.sub(r"needs\.([\w-]+)\.result", r"results['\1']", expression)
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"!(?!=)", " not ", expression)
    names = {
        "always": lambda: True,
        "contains": lambda items, item: item in items,
        "packages": packages,
        "results": results,
    }
    return bool(eval(" ".join(expression.split()), {"__builtins__": {}}, names))


@pytest.mark.parametrize(
    ("packages", "publish", "verifies", "compares_files"),
    [
        (["uipath", "uipath-evals"], "success", True, True),
        (["uipath", "uipath-evals"], "failure", False, None),
        (["uipath", "uipath-evals"], "cancelled", False, None),
        # The build failed, so the publish job never ran.
        (["uipath", "uipath-evals"], "skipped", False, None),
        # The version is already on PyPI, whoever put it there.
        (["uipath"], "skipped", True, False),
        (["uipath-evals"], "success", False, None),
    ],
)
def test_uipath_evals_is_verified(
    packages: list[str], publish: str, verifies: bool, compares_files: bool | None
) -> None:
    job = JOBS["wait-for-uipath-evals"]
    results = {"publish-uipath-evals": publish}
    assert _runs(job["if"], packages, results) is verifies
    if not verifies:
        return
    checks = {
        "dist" in step["run"].split()[-1]: _runs(
            step.get("if", "always()"), packages, results
        )
        for step in job["steps"]
        if "verify_pypi_release.py uipath-evals" in step.get("run", "")
    }
    assert checks == {True: compares_files, False: not compares_files}


@pytest.mark.parametrize(
    ("verified", "builds"),
    [("success", True), ("failure", False), ("skipped", False), ("cancelled", False)],
)
def test_uipath_is_built_only_after_uipath_evals_is_verified(
    verified: str, builds: bool
) -> None:
    results = {"wait-for-uipath-evals": verified}
    assert _runs(JOBS["build-uipath"]["if"], ["uipath"], results) is builds
