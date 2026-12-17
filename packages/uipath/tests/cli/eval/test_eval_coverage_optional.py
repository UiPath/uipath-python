"""Tests for the optional ``coverage`` dependency used by ``--report-coverage``."""

import sys
import uuid
from typing import Any

import pytest

from uipath.core.events import EventBus
from uipath.core.tracing import UiPathTraceManager
from uipath.eval.runtime import UiPathEvalContext, UiPathEvalRuntime
from uipath.eval.runtime.runtime import COVERAGE_MISSING_MESSAGE, _create_coverage


class _StubFactory:
    """Minimal factory stand-in; the runtime only stores it in ``__init__``."""

    async def get_storage(self) -> Any:  # pragma: no cover - not exercised
        return None


def _make_context(report_coverage: bool) -> UiPathEvalContext:
    context = UiPathEvalContext()
    context.execution_id = str(uuid.uuid4())
    context.evaluation_set = None  # type: ignore[assignment]
    context.runtime_schema = None  # type: ignore[assignment]
    context.evaluators = []
    context.report_coverage = report_coverage
    return context


def _make_runtime(report_coverage: bool) -> UiPathEvalRuntime:
    return UiPathEvalRuntime(
        _make_context(report_coverage),
        _StubFactory(),  # type: ignore[arg-type]
        UiPathTraceManager(),
        EventBus(),
    )


def test_create_coverage_raises_helpful_error_when_package_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A ``None`` entry in sys.modules makes ``import coverage`` raise ImportError.
    monkeypatch.setitem(sys.modules, "coverage", None)

    with pytest.raises(ImportError) as exc_info:
        _create_coverage()

    assert str(exc_info.value) == COVERAGE_MISSING_MESSAGE
    assert "uipath[eval]" in str(exc_info.value)
    assert "--report-coverage" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ImportError)


def test_create_coverage_returns_instance_when_installed() -> None:
    coverage = pytest.importorskip("coverage")

    assert isinstance(_create_coverage(), coverage.Coverage)


def test_runtime_does_not_import_coverage_unless_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Even with ``coverage`` unavailable, a runtime without coverage reporting
    # must construct fine: robots that never pass --report-coverage do not
    # need the package installed.
    monkeypatch.setitem(sys.modules, "coverage", None)

    runtime = _make_runtime(report_coverage=False)

    assert runtime.coverage is None


def test_runtime_fails_fast_when_coverage_requested_but_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "coverage", None)

    with pytest.raises(ImportError, match="uipath\\[eval\\]"):
        _make_runtime(report_coverage=True)


def test_runtime_creates_coverage_when_requested_and_installed() -> None:
    coverage = pytest.importorskip("coverage")

    runtime = _make_runtime(report_coverage=True)

    assert isinstance(runtime.coverage, coverage.Coverage)
