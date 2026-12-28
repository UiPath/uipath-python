"""Tests for check_known_scores.py."""

import json
import subprocess
from pathlib import Path

import pytest
from check_known_scores import KNOWN_SCORES, changed_rows, main

BEFORE = {"json_similarity": [["a", "a", 1.0], ["a", "b", 0.0]]}


def test_new_rows_and_rules_are_fine() -> None:
    after = {"json_similarity": [["c", "c", 1.0], *BEFORE["json_similarity"]], "lines": []}
    assert changed_rows(BEFORE, after) == []


@pytest.mark.parametrize(
    "after",
    [
        {"json_similarity": [["a", "a", 1.0], ["a", "b", 0.5]]},
        {"json_similarity": [["a", "a", 1], ["a", "b", 0.0]]},
        {"json_similarity": [["a", "a", 1.0]]},
        {},
    ],
)
def test_a_changed_or_missing_row_is_found(after: dict[str, list[list[object]]]) -> None:
    assert len(changed_rows(BEFORE, after)) in (1, 2)


def test_only_files_of_the_base_branch_are_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> None:
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
        subprocess.run(["git", *identity, *args], check=True, capture_output=True)

    def commit(name: str, scores: dict[str, list[list[object]]]) -> None:
        path = Path(KNOWN_SCORES) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(scores))
        git("add", ".")
        git("commit", "-m", name)

    git("init", "-b", "main")
    commit("0.1.json", BEFORE)
    git("tag", "base")
    monkeypatch.setenv("BASE_SHA", "base")
    monkeypatch.setenv("HEAD_SHA", "HEAD")

    commit("0.2.json", {"json_similarity": [["a", "b", 0.5]]})
    assert main() == 0
    commit("0.1.json", {"json_similarity": [["a", "b", 0.5]]})
    assert main() == 1
