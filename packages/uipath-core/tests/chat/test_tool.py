"""Tests for local robot execution fields on tool call events."""

from __future__ import annotations

from uipath.core.chat import (
    UiPathConversationLocalExecution,
    UiPathConversationToolCallEndEvent,
    UiPathConversationToolCallStartEvent,
)


def test_start_event_parses_local_execution_by_alias() -> None:
    event = UiPathConversationToolCallStartEvent.model_validate(
        {
            "toolName": "Invoice_Process",
            "isClientSideTool": True,
            "localExecution": {
                "releaseKey": "rel-1",
                "processName": "Invoice Process",
                "folderKey": "folder-1",
                "folderPath": "Shared/Finance",
            },
        }
    )

    assert event.is_client_side_tool is True
    assert event.local_execution == UiPathConversationLocalExecution(
        release_key="rel-1",
        process_name="Invoice Process",
        folder_key="folder-1",
        folder_path="Shared/Finance",
    )


def test_start_event_dumps_local_execution_by_alias() -> None:
    event = UiPathConversationToolCallStartEvent(
        tool_name="Invoice_Process",
        is_client_side_tool=True,
        local_execution=UiPathConversationLocalExecution(
            release_key="rel-1", process_name="Invoice Process"
        ),
    )

    dumped = event.model_dump(by_alias=True, exclude_none=True)

    assert dumped == {
        "toolName": "Invoice_Process",
        "isClientSideTool": True,
        "localExecution": {"releaseKey": "rel-1", "processName": "Invoice Process"},
    }
    assert UiPathConversationToolCallStartEvent.model_validate(dumped) == event


def test_start_event_local_execution_round_trips_by_name() -> None:
    event = UiPathConversationToolCallStartEvent.model_validate(
        {
            "tool_name": "Invoice_Process",
            "local_execution": {
                "release_key": "rel-1",
                "process_name": "Invoice Process",
                "folder_path": "Shared",
            },
        }
    )

    dumped = event.model_dump(by_alias=False, exclude_none=True)

    assert dumped["local_execution"] == {
        "release_key": "rel-1",
        "process_name": "Invoice Process",
        "folder_path": "Shared",
    }
    assert UiPathConversationToolCallStartEvent.model_validate(dumped) == event


def test_start_event_local_execution_defaults_to_none() -> None:
    event = UiPathConversationToolCallStartEvent.model_validate({"toolName": "t"})

    assert event.local_execution is None


def test_end_event_parses_local_execution_unavailable_by_alias() -> None:
    event = UiPathConversationToolCallEndEvent.model_validate(
        {
            "output": {"code": "LocalRobotUnavailable", "reason": "not installed"},
            "isError": True,
            "localExecutionUnavailable": True,
        }
    )

    assert event.local_execution_unavailable is True
    assert event.is_error is True
    assert (
        event.model_dump(by_alias=True, exclude_none=True)["localExecutionUnavailable"]
        is True
    )
    assert (
        event.model_dump(by_alias=False, exclude_none=True)[
            "local_execution_unavailable"
        ]
        is True
    )


def test_end_event_local_execution_unavailable_by_name_and_default() -> None:
    assert (
        UiPathConversationToolCallEndEvent.model_validate(
            {"local_execution_unavailable": True}
        ).local_execution_unavailable
        is True
    )
    assert (
        UiPathConversationToolCallEndEvent.model_validate(
            {}
        ).local_execution_unavailable
        is None
    )
