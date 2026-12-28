import os
from unittest.mock import patch

import pytest

from uipath._cli._utils import _uv_helpers
from uipath._cli._utils._uv_helpers import uv_lock_for_package


def _write_pyproject(directory: str) -> None:
    with open(os.path.join(directory, "pyproject.toml"), "w") as f:
        f.write('[project]\nname = "demo"\nversion = "0.0.1"\n')


def _uv_lock_that_writes(content: str):
    def fake(directory: str) -> bool:
        with open(os.path.join(directory, "uv.lock"), "w") as f:
            f.write(content)
        return True

    return fake


class TestUvLockForPackage:
    def test_generated_lock_lives_outside_the_project_and_is_removed_after(
        self, tmp_path
    ) -> None:
        project = str(tmp_path)
        _write_pyproject(project)

        with patch.object(
            _uv_helpers, "run_uv_lock", side_effect=_uv_lock_that_writes("# lock")
        ):
            with uv_lock_for_package(project) as generated:
                assert generated is not None
                assert os.path.dirname(generated) != project
                with open(generated) as f:
                    assert f.read() == "# lock"
                assert not os.path.exists(os.path.join(project, "uv.lock"))

        assert not os.path.exists(generated)
        assert sorted(os.listdir(project)) == ["pyproject.toml"]

    def test_existing_lock_is_refreshed_in_place_and_nothing_is_yielded(
        self, tmp_path
    ) -> None:
        project = str(tmp_path)
        _write_pyproject(project)
        with open(os.path.join(project, "uv.lock"), "w") as f:
            f.write("# stale")

        with patch.object(
            _uv_helpers, "run_uv_lock", side_effect=_uv_lock_that_writes("# fresh")
        ) as run_uv_lock:
            with uv_lock_for_package(project) as generated:
                assert generated is None

        run_uv_lock.assert_called_once_with(project)
        with open(os.path.join(project, "uv.lock")) as f:
            assert f.read() == "# fresh"

    def test_interrupted_lock_leaves_no_file_in_the_project(self, tmp_path) -> None:
        project = str(tmp_path)
        _write_pyproject(project)

        def write_then_die(directory: str) -> bool:
            with open(os.path.join(directory, "uv.lock"), "w") as f:
                f.write("# partial")
            raise KeyboardInterrupt

        with patch.object(_uv_helpers, "run_uv_lock", side_effect=write_then_die):
            with pytest.raises(KeyboardInterrupt):
                with uv_lock_for_package(project):
                    pass  # pragma: no cover - never reached

        assert sorted(os.listdir(project)) == ["pyproject.toml"]

    def test_failed_lock_yields_none(self, tmp_path) -> None:
        project = str(tmp_path)
        _write_pyproject(project)

        with patch.object(_uv_helpers, "run_uv_lock", return_value=False):
            with uv_lock_for_package(project) as generated:
                assert generated is None

        assert sorted(os.listdir(project)) == ["pyproject.toml"]

    def test_no_pyproject_yields_none_without_calling_uv(self, tmp_path) -> None:
        with patch.object(_uv_helpers, "run_uv_lock") as run_uv_lock:
            with uv_lock_for_package(str(tmp_path)) as generated:
                assert generated is None
        run_uv_lock.assert_not_called()

    def test_missing_uv_warns_and_yields_none(self, tmp_path, capsys) -> None:
        project = str(tmp_path)
        _write_pyproject(project)

        with (
            patch.object(_uv_helpers, "is_uv_available", return_value=False),
            patch.object(_uv_helpers, "run_uv_lock") as run_uv_lock,
        ):
            with uv_lock_for_package(project) as generated:
                assert generated is None

        run_uv_lock.assert_not_called()
        assert "without uv.lock" in capsys.readouterr().out
