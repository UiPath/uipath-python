"""Tests for the --overrides flag on the debug command."""

import json
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from click.testing import CliRunner

from uipath._cli import cli
from uipath._cli.middlewares import MiddlewareResult
from uipath.runtime import UiPathRuntimeFactorySettings


def _invoke_debug(
    runner: CliRunner, temp_dir: str, *extra: str, agent_type: str | None = None
) -> tuple[Any, Mock]:
    mock_runtime = Mock()
    mock_runtime.dispose = AsyncMock()
    mock_runtime.get_schema = AsyncMock(return_value=Mock(metadata=None))
    mock_factory = Mock()
    mock_factory.new_runtime = AsyncMock(return_value=mock_runtime)
    mock_factory.get_settings = AsyncMock(
        return_value=UiPathRuntimeFactorySettings(agent_type=agent_type)
        if agent_type
        else None
    )
    mock_factory.dispose = AsyncMock()

    with runner.isolated_filesystem(temp_dir=temp_dir):
        with open("uipath.json", "w") as f:
            json.dump({"functions": {"main": "main.py:main"}}, f)
        with open("main.py", "w") as f:
            f.write("async def main(input): return {}")

        with (
            patch(
                "uipath._cli.cli_debug.Middlewares.next",
                return_value=MiddlewareResult(
                    should_continue=True,
                    info_message=None,
                    error_message=None,
                    should_include_stacktrace=False,
                ),
            ),
            patch(
                "uipath._cli.cli_debug.UiPathRuntimeFactoryRegistry.get",
                return_value=mock_factory,
            ),
            patch(
                "uipath._cli.cli_debug.resolve_governance",
                AsyncMock(return_value=None),
            ),
            patch("uipath._cli.cli_debug.get_debug_bridge"),
            patch(
                "uipath._cli.cli_debug.UiPathDebugRuntime",
                return_value=Mock(dispose=AsyncMock()),
            ),
            patch("uipath._cli.cli_debug.UiPathMockRuntime") as mock_cls,
        ):
            mock_cls.return_value = Mock(
                execute=AsyncMock(return_value=Mock(status="SUCCESSFUL", output={})),
                dispose=AsyncMock(),
            )
            result = runner.invoke(cli, ["debug", "main", "{}", *extra])
    return result, mock_factory


@pytest.mark.parametrize(
    "overrides,expected",
    [
        (
            {"model": "gpt-4o", "temperature": 0.3},
            {"settings": {"model": "gpt-4o", "temperature": 0.3}},
        ),
        ({"temperature": 0}, {"settings": {"temperature": 0.0}}),
        ({"model": "same-as-agent", "temperature": "same-as-agent"}, {}),
        (
            {"model": "gpt-4o", "temperature": "same-as-agent"},
            {"settings": {"model": "gpt-4o"}},
        ),
        (
            {"agentMemory": {"enabled": True, "resultCount": "5", "threshold": "0.7"}},
            {
                "agent_memory_settings": {
                    "enabled": True,
                    "searchMode": "same-as-agent",
                    "resultCount": 5,
                    "threshold": 0.7,
                }
            },
        ),
        (
            {"agentMemory": {"enabled": False, "resultCount": 5}},
            {"agent_memory_settings": {"enabled": False}},
        ),
        (
            {"agentMemory": {"enabled": True}},
            {
                "agent_memory_settings": {
                    "enabled": True,
                    "searchMode": "same-as-agent",
                    "resultCount": "same-as-agent",
                    "threshold": "same-as-agent",
                }
            },
        ),
        (
            {
                "model": "gpt-4o",
                "agentMemory": {
                    "enabled": True,
                    "searchMode": "semantic",
                    "resultCount": 7,
                    "threshold": 0.5,
                },
            },
            {
                "settings": {"model": "gpt-4o"},
                "agent_memory_settings": {
                    "enabled": True,
                    "searchMode": "semantic",
                    "resultCount": 7,
                    "threshold": 0.5,
                },
            },
        ),
    ],
)
def test_overrides_reach_new_runtime(
    runner: CliRunner,
    temp_dir: str,
    overrides: dict[str, Any],
    expected: dict[str, Any],
):
    result, factory = _invoke_debug(
        runner, temp_dir, "--overrides", json.dumps(overrides)
    )

    assert result.exit_code == 0, result.output
    factory.new_runtime.assert_awaited_once()
    assert factory.new_runtime.call_args.kwargs == expected


def test_no_overrides_passes_no_extra_kwargs(runner: CliRunner, temp_dir: str):
    result, factory = _invoke_debug(runner, temp_dir)

    assert result.exit_code == 0, result.output
    assert factory.new_runtime.call_args.kwargs == {}


@pytest.mark.parametrize(
    "overrides",
    [
        "",
        "{ not json }",
        '{"modelName": "gpt-4o"}',
        '{"agentMemory": {"enabled": true, "topK": 3}}',
        '{"agentMemory": {"searchMode": "semantic"}}',
        '{"agentMemory": {"enabled": true, "resultCount": "many"}}',
        '{"agentMemory": {"enabled": true, "threshold": "high"}}',
    ],
)
def test_invalid_overrides_exit_with_error(
    runner: CliRunner, temp_dir: str, overrides: str
):
    result, factory = _invoke_debug(runner, temp_dir, "--overrides", overrides)

    assert result.exit_code == 1
    assert "Invalid --overrides" in result.output
    factory.new_runtime.assert_not_called()


@pytest.mark.parametrize(
    "overrides",
    [
        {"model": "gpt-4o"},
        {"temperature": 0},
        {"agentMemory": {"enabled": True}},
    ],
)
def test_coded_agent_refuses_overrides_it_would_ignore(
    runner: CliRunner, temp_dir: str, overrides: dict[str, Any]
):
    result, factory = _invoke_debug(
        runner,
        temp_dir,
        "--overrides",
        json.dumps(overrides),
        agent_type="uipath_coded",
    )

    assert result.exit_code == 1
    assert "low-code agents only" in result.output
    factory.new_runtime.assert_not_called()


@pytest.mark.parametrize(
    "agent_type,overrides",
    [
        ("uipath_coded", {"model": "same-as-agent", "agentMemory": {"enabled": False}}),
        ("uipath_lowcode", {"model": "gpt-4o", "agentMemory": {"enabled": True}}),
    ],
)
def test_overrides_accepted_when_the_agent_type_can_honor_them(
    runner: CliRunner, temp_dir: str, agent_type: str, overrides: dict[str, Any]
):
    result, factory = _invoke_debug(
        runner, temp_dir, "--overrides", json.dumps(overrides), agent_type=agent_type
    )

    assert result.exit_code == 0, result.output
    factory.new_runtime.assert_awaited_once()
