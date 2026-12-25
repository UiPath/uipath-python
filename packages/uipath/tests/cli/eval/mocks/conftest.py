from unittest.mock import AsyncMock

import pytest

from uipath.platform.chat import _model_capabilities


@pytest.fixture(autouse=True)
def no_model_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep model discovery off the wire. Its result is cached for the whole test run, so a test would pass or fail by what ran before it."""
    monkeypatch.setattr(_model_capabilities, "_model_details", {})
    monkeypatch.setattr(
        _model_capabilities, "_fetch_model_details", AsyncMock(return_value={})
    )
