"""Tests for resolve_execution_type, the debug-vs-deployed value of a run."""

import pytest

from uipath.platform.common import (
    ExecutionSourceContext,
    ExecutionType,
    UiPathConfig,
    resolve_execution_type,
)


@pytest.fixture(autouse=True)
def _no_debug_signal(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Start every test from a run that nothing marks as debug."""
    monkeypatch.delenv("UIPATH_IS_DEBUG", raising=False)
    monkeypatch.chdir(tmp_path)
    UiPathConfig.reset()
    yield
    UiPathConfig.reset()


def _write_is_debug(tmp_path, value: bool) -> None:
    flag = "true" if value else "false"
    (tmp_path / "uipath.json").write_text(
        f'{{"runtime": {{"internalArguments": {{"isDebug": {flag}}}}}}}'
    )
    UiPathConfig.reset()


def test_runtime_when_no_signal() -> None:
    assert resolve_execution_type() == ExecutionType.RUNTIME


@pytest.mark.parametrize("value", ["true", "True", "TRUE"])
def test_debug_when_is_debug_env_is_true(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("UIPATH_IS_DEBUG", value)

    assert resolve_execution_type() == ExecutionType.DEBUG


@pytest.mark.parametrize("value", ["false", "", "1"])
def test_runtime_when_is_debug_env_is_not_true(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("UIPATH_IS_DEBUG", value)

    assert resolve_execution_type() == ExecutionType.RUNTIME


def test_debug_when_orchestrator_marks_job_as_debug(tmp_path) -> None:
    # Maestro solution debug: a deployed process run with `uipath run` under a debug job.
    _write_is_debug(tmp_path, True)

    with ExecutionSourceContext("runtime"):
        assert resolve_execution_type() == ExecutionType.DEBUG


def test_runtime_when_orchestrator_is_debug_is_false(tmp_path) -> None:
    _write_is_debug(tmp_path, False)

    assert resolve_execution_type() == ExecutionType.RUNTIME


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("playground", ExecutionType.DEBUG),
        ("eval", ExecutionType.DEBUG),
        ("runtime", ExecutionType.RUNTIME),
    ],
)
def test_follows_cli_execution_source(source: str, expected: ExecutionType) -> None:
    with ExecutionSourceContext(source):
        assert resolve_execution_type() == expected
