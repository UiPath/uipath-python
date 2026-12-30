#!/usr/bin/env python3
"""Tests for how publish-dev.yml uploads uipath-evals with trusted publishing."""

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).parents[1] / "workflows"
DEV = yaml.safe_load((WORKFLOWS / "publish-dev.yml").read_text())
JOBS = DEV["jobs"]
PUBLISH_ACTION = "pypa/gh-action-pypi-publish@"


def _step(job: dict[str, Any], text: str) -> dict[str, Any]:
    [step] = [s for s in job["steps"] if text in s.get("uses", s.get("run", ""))]
    return step


def test_only_the_publish_job_can_ask_for_an_id_token() -> None:
    assert "id-token" not in DEV["permissions"]
    assert [
        name for name, job in JOBS.items() if "id-token" in job.get("permissions", {})
    ] == ["publish-uipath-evals"]


def test_the_publish_job_waits_for_a_reviewer_of_the_environment() -> None:
    assert JOBS["publish-uipath-evals"]["environment"] == "testpypi"


def test_the_publish_job_runs_no_code_from_the_pull_request() -> None:
    job = JOBS["publish-uipath-evals"]
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    assert [step["uses"].split("@")[0] for step in job["steps"]] == [
        "actions/download-artifact",
        "pypa/gh-action-pypi-publish",
    ]


def test_uipath_evals_is_not_published_with_a_token() -> None:
    publish = _step(JOBS["publish-dev"], "uv publish")
    assert publish["if"] == "matrix.package != 'uipath-evals'"
    assert "EVALS" not in publish["env"]["UV_PUBLISH_TOKEN"]


def test_the_publish_job_uploads_what_the_build_job_built() -> None:
    built = _step(JOBS["publish-dev"], "actions/upload-artifact@")
    assert built["if"] == "matrix.package == 'uipath-evals'"
    for name in ("publish-uipath-evals", "try-uipath-evals"):
        downloaded = _step(JOBS[name], "actions/download-artifact@")
        assert downloaded["with"]["name"] == built["with"]["name"]


def test_it_goes_to_testpypi_with_the_action_of_the_release() -> None:
    cd = yaml.safe_load((WORKFLOWS / "cd.yml").read_text())["jobs"]
    dev_publish = _step(JOBS["publish-uipath-evals"], PUBLISH_ACTION)
    release = _step(cd["publish-uipath-evals"], PUBLISH_ACTION)
    assert dev_publish["uses"] == release["uses"]
    assert dev_publish["with"]["repository-url"] == "https://test.pypi.org/legacy/"
