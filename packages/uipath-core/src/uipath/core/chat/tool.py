"""Tool call events."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .error import UiPathConversationErrorEvent


class UiPathConversationToolCallResult(BaseModel):
    """Represents the result of a tool call execution."""

    timestamp: str | None = None
    output: Any | None = None
    is_error: bool | None = Field(None, alias="isError")
    cancelled: bool | None = None

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationLocalExecution(BaseModel):
    """Details for running a process tool locally on the user's UiPath Assistant.

    Set on a client-side tool call start when the agent asks the client to try
    the process on the user's local robot before falling back to a server job.
    """

    release_key: str = Field(..., alias="releaseKey")
    process_name: str = Field(..., alias="processName")
    folder_key: str | None = Field(None, alias="folderKey")
    folder_path: str | None = Field(None, alias="folderPath")

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCallStartEvent(BaseModel):
    """Signals the start of a tool call."""

    tool_name: str = Field(..., alias="toolName")
    timestamp: str | None = None
    input: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = Field(None, alias="metaData")
    require_confirmation: bool | None = Field(None, alias="requireConfirmation")
    input_schema: Any | None = Field(None, alias="inputSchema")
    is_client_side_tool: bool | None = Field(None, alias="isClientSideTool")
    output_schema: Any | None = Field(None, alias="outputSchema")
    # Present when the client should first try the process on the local robot.
    local_execution: UiPathConversationLocalExecution | None = Field(
        None, alias="localExecution"
    )

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCallEndEvent(BaseModel):
    """Signals the end of a tool call."""

    timestamp: str | None = None
    output: Any = None
    is_error: bool | None = Field(None, alias="isError")
    cancelled: bool | None = None
    metadata: dict[str, Any] | None = Field(None, alias="metaData")
    # Set by the client when a local execution attempt could not start (e.g. the
    # local robot is unavailable), so the agent runs the tool on the server instead.
    local_execution_unavailable: bool | None = Field(
        None, alias="localExecutionUnavailable"
    )

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationExecutingToolCallEvent(BaseModel):
    """Signals the client that the tool is about to be executed.

    Emitted in all scenarios. For client-side tools, the client should begin
    executing its handler upon receiving this event.
    """

    timestamp: str | None = None
    input: dict[str, Any] | None = None

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCallConfirmationEvent(BaseModel):
    """Signals a tool call confirmation (approve/reject) from the client."""

    approved: bool
    input: Any | None = None

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCallConfirmationData(BaseModel):
    """Represents the core data of a tool call confirmation."""

    approved: bool
    input: Any | None = None

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCallConfirmation(
    UiPathConversationToolCallConfirmationData
):
    """Represents the stored confirmation state on a tool call."""

    confirmed_at: str | None = Field(None, alias="confirmedAt")

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCallEvent(BaseModel):
    """Encapsulates the data related to a tool call event."""

    tool_call_id: str = Field(..., alias="toolCallId")
    start: UiPathConversationToolCallStartEvent | None = Field(
        None, alias="startToolCall"
    )
    end: UiPathConversationToolCallEndEvent | None = Field(None, alias="endToolCall")
    confirm: UiPathConversationToolCallConfirmationEvent | None = Field(
        None, alias="confirmToolCall"
    )
    executing: UiPathConversationExecutingToolCallEvent | None = Field(
        None, alias="executingToolCall"
    )
    meta_event: dict[str, Any] | None = Field(None, alias="metaEvent")
    error: UiPathConversationErrorEvent | None = Field(None, alias="toolCallError")

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCallData(BaseModel):
    """Represents the core data of a call to an external tool or function within a message."""

    name: str
    input: dict[str, Any] | None = None
    result: UiPathConversationToolCallResult | None = None
    require_confirmation: bool | None = Field(None, alias="requireConfirmation")
    input_schema: Any | None = Field(None, alias="inputSchema")
    confirmation: UiPathConversationToolCallConfirmationData | None = None

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


class UiPathConversationToolCall(UiPathConversationToolCallData):
    """Represents a call to an external tool or function within a message."""

    tool_call_id: str = Field(..., alias="toolCallId")
    timestamp: str | None = None
    created_at: str = Field(..., alias="createdAt")
    updated_at: str = Field(..., alias="updatedAt")
    confirmation: UiPathConversationToolCallConfirmation | None = None

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)
