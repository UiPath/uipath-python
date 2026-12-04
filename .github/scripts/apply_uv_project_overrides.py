"""Apply cross-test wheels to a standalone project in the CI checkout.

UV_OVERRIDE is a uv pip setting. Project commands read override-dependencies
from the project's pyproject.toml, including inside the testcase launcher.
"""

import os
import re
import sys
import tomllib
from pathlib import Path

import tomlkit


def canonical_name(requirement: str) -> str:
    name_match = re.match(r"\s*([a-zA-Z0-9_.-]+)", requirement)
    if not name_match:
        raise ValueError("cannot determine the package name of a project override")
    return re.sub(r"[-_.]+", "-", name_match.group(1)).lower()


def apply_overrides(manifest: Path, requests: list[str]) -> None:
    # uv ignores member overrides if a parent declares a workspace.
    for directory in manifest.parents[1:]:
        parent_manifest = directory / "pyproject.toml"
        if parent_manifest.is_file() and "workspace" in (
            tomllib.loads(parent_manifest.read_text(encoding="utf-8"))
            .get("tool", {})
            .get("uv", {})
        ):
            raise ValueError(f"use the uv workspace-root manifest: {parent_manifest}")

    if not requests:
        raise ValueError("the CI wheel override list is empty")

    document = tomlkit.parse(manifest.read_text(encoding="utf-8"))
    if "tool" not in document:
        document["tool"] = tomlkit.table()
    if "uv" not in document["tool"]:
        document["tool"]["uv"] = tomlkit.table()

    settings = document["tool"]["uv"]
    requested_names = {canonical_name(requirement) for requirement in requests}
    pinned = settings.get("override-dependencies", [])
    if any(
        isinstance(existing, str) and canonical_name(existing) in requested_names
        for existing in pinned
    ):
        raise ValueError("a local CI wheel conflicts with an existing project override")

    if "override-dependencies" not in settings:
        settings["override-dependencies"] = tomlkit.array().multiline(True)
    settings["override-dependencies"].extend(requests)
    manifest.write_text(tomlkit.dumps(document), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("pass the integration project pyproject.toml path")
    requests = Path(os.environ["UV_OVERRIDE"]).read_text(encoding="utf-8").splitlines()
    apply_overrides(Path(sys.argv[1]).resolve(), requests)
