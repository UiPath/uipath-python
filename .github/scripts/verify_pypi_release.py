#!/usr/bin/env python3
"""Wait for a package version on PyPI and check that this repository published it.

Usage: python verify_pypi_release.py <package-directory-name> [<dist-directory>]

PyPI records the workflow that uploaded each file. With a dist directory, the files
on PyPI must also be the ones built in this run.
"""

import hashlib
import json
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MAX_WAIT = 300  # seconds
POLL_INTERVAL = 15

PUBLISHER = {
    "kind": "GitHub",
    "repository": "UiPath/uipath-python",
    "workflow": "cd.yml",
    "environment": "pypi",
}


def get_json(url: str) -> dict[str, Any]:
    """Return the JSON at a PyPI URL, or an empty dict when it is not available."""
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        print(f"  {url}: {e}", file=sys.stderr)
        return {}


def published_by_us(name: str, version: str, filename: str) -> bool:
    """Check that every publisher PyPI recorded for a file is our release workflow."""
    url = f"https://pypi.org/integrity/{name}/{version}/{filename}/provenance"
    bundles = get_json(url).get("attestation_bundles", [])
    return bool(bundles) and all(
        {key: bundle["publisher"].get(key) for key in PUBLISHER} == PUBLISHER
        for bundle in bundles
    )


def built_files(dist: Path) -> dict[str, str]:
    """Return the SHA-256 of each distribution in a directory by file name."""
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for pattern in ("*.whl", "*.tar.gz")
        for path in dist.glob(pattern)
    }


def find_problem(name: str, version: str, built: dict[str, str] | None) -> str | None:
    """Say why the release can't be trusted yet, or return None when it can."""
    release = get_json(f"https://pypi.org/pypi/{name}/{version}/json")
    files = {f["filename"]: f["digests"]["sha256"] for f in release.get("urls", [])}
    if not files:
        return "it is not on PyPI"
    if built is not None and files != built:
        return "the files on PyPI are not the ones built in this run"
    foreign = [f for f in files if not published_by_us(name, version, f)]
    if foreign:
        return f"PyPI does not say that our release workflow published {foreign}"
    return None


def main() -> int:
    """Main entry point."""
    if len(sys.argv) not in (2, 3):
        print(f"Usage: {sys.argv[0]} <package-directory> [<dist>]", file=sys.stderr)
        return 1

    pyproject = Path("packages") / sys.argv[1] / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text())["project"]
    name, version = project["name"], project["version"]
    built = built_files(Path(sys.argv[2])) if len(sys.argv) == 3 else None

    elapsed = 0
    while problem := find_problem(name, version, built):
        if elapsed >= MAX_WAIT:
            print(f"ERROR: {name}=={version}: {problem}", file=sys.stderr)
            return 1
        print(f"Waiting for {name}=={version}: {problem} ({elapsed}s/{MAX_WAIT}s)")
        time.sleep(POLL_INTERVAL)
        elapsed += POLL_INTERVAL

    print(f"{name}=={version} is on PyPI, published by {PUBLISHER['repository']}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
