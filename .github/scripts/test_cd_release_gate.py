#!/usr/bin/env python3
"""Tests for the conditions in cd.yml that let uipath release after uipath-evals."""

import ast
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

JOBS = yaml.safe_load((Path(__file__).parents[1] / "workflows" / "cd.yml").read_text())[
    "jobs"
]


def _value(node: ast.expr, names: dict[str, Any]) -> Any:
    match node:
        case ast.Constant():
            return node.value
        case ast.Name():
            return names[node.id]
        case ast.Subscript():
            return _value(node.value, names)[_value(node.slice, names)]
        case ast.UnaryOp(op=ast.Not()):
            return not _value(node.operand, names)
        case ast.BoolOp():
            combine = all if isinstance(node.op, ast.And) else any
            return combine(_value(value, names) for value in node.values)
        case ast.Compare(ops=[ast.Eq()]):
            return _value(node.left, names) == _value(node.comparators[0], names)
        case ast.Call(func=ast.Name(id="always")):
            return True
        case ast.Call(func=ast.Name(id="contains"), args=[items, item]):
            return _value(item, names) in _value(items, names)
    raise ValueError(f"Not covered by this test: {ast.unparse(node)}")


def _runs(condition: str, packages: list[str], results: dict[str, str]) -> bool:
    """Evaluate a job or step condition the way GitHub does."""
    expression = condition.replace(
        "fromJson(needs.detect-publishable-packages.outputs.packages)", "packages"
    )
    expression = re.sub(r"needs\.([\w-]+)\.result", r"results['\1']", expression)
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"!(?!=)", " not ", expression)
    tree = ast.parse(" ".join(expression.split()), mode="eval")
    return bool(_value(tree.body, {"packages": packages, "results": results}))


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


@pytest.mark.parametrize("result", ["failure", "skipped", "cancelled"])
@pytest.mark.parametrize("unverified", ["uipath-evals", "uipath-platform"])
def test_uipath_is_built_only_after_its_packages_are_on_pypi(
    unverified: str, result: str
) -> None:
    condition = JOBS["build-uipath"]["if"]
    results = {
        "wait-for-uipath-evals": "success",
        "wait-for-uipath-platform": "success",
    }
    assert _runs(condition, ["uipath"], results)
    assert not _runs(condition, [], results)
    results[f"wait-for-{unverified}"] = result
    assert not _runs(condition, ["uipath"], results)
