#!/usr/bin/env python3
"""Fails when known scores that are already on the base branch change or disappear."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator

KNOWN_SCORES = "packages/uipath-evals/tests/known_scores"

Scores = dict[str, list[list[object]]]


def changed_rows(before: Scores, after: Scores) -> list[str]:
    """Rows of ``before`` that ``after`` no longer has. New rows are fine."""
    kept = {rule: {json.dumps(row) for row in rows} for rule, rows in after.items()}
    return [
        f"{rule}: {json.dumps(row)}"
        for rule, rows in before.items()
        for row in rows
        if json.dumps(row) not in kept.get(rule, set())
    ]


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout


def _base_files(base: str) -> Iterator[tuple[str, Scores]]:
    for path in _git("ls-tree", "--name-only", base, f"{KNOWN_SCORES}/").split():
        yield path, json.loads(_git("show", f"{base}:{path}"))


def main() -> int:
    base = _git(
        "merge-base", os.getenv("BASE_SHA") or "origin/main", os.getenv("HEAD_SHA") or "HEAD"
    ).strip()
    failed = False
    for path, before in _base_files(base):
        after: Scores = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as file:
                after = json.load(file)
        for row in changed_rows(before, after):
            print(f"{path} changed {row}", file=sys.stderr)
            failed = True
    if failed:
        print(
            "Released SDKs pin these scores. Raise the minor version of uipath-evals "
            "and add a new file instead.",
            file=sys.stderr,
        )
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
