"""UiPath ReAct Agent Constructs.

This module includes UiPath ReAct Agent Loop constructs such as prompts, tools
"""

from .conversational_prompts import (
    PromptUserSettings,
    get_chat_system_prompt,
    get_conversational_output_hint_section,
    get_forced_answer_prompt,
    get_generate_output_prompt,
    get_subagent_forced_answer_prompt,
    strip_conversational_output_hint_section,
)
from .conversational_voice_prompts import get_voice_system_prompt
from .prompts import AGENT_SYSTEM_PROMPT_TEMPLATE
from .tools import (
    END_EXECUTION_TOOL,
    RAISE_ERROR_TOOL,
    SET_CONVERSATIONAL_OUTPUT_TOOL,
    EndExecutionToolSchemaModel,
    FlowControlToolConfig,
    RaiseErrorToolSchemaModel,
    SetConversationalOutputToolSchemaModel,
)

__all__ = [
    "AGENT_SYSTEM_PROMPT_TEMPLATE",
    "FlowControlToolConfig",
    "END_EXECUTION_TOOL",
    "RAISE_ERROR_TOOL",
    "SET_CONVERSATIONAL_OUTPUT_TOOL",
    "EndExecutionToolSchemaModel",
    "RaiseErrorToolSchemaModel",
    "SetConversationalOutputToolSchemaModel",
    "PromptUserSettings",
    "get_chat_system_prompt",
    "get_conversational_output_hint_section",
    "get_forced_answer_prompt",
    "get_generate_output_prompt",
    "get_subagent_forced_answer_prompt",
    "get_voice_system_prompt",
    "strip_conversational_output_hint_section",
]
