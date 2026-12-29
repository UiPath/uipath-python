import json
import logging
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from uipath.agent.models.agent import (
    AdvancedAgentSettings,
    AdvancedSubagent,
    AgentA2aResourceConfig,
    AgentBooleanOperator,
    AgentBooleanRule,
    AgentBuiltInValidatorGuardrail,
    AgentBusinessRuleToolResourceConfig,
    AgentClientSideToolResourceConfig,
    AgentContextResourceConfig,
    AgentContextRetrievalMode,
    AgentContextSettings,
    AgentContextType,
    AgentConversationalAgentToolResourceConfig,
    AgentConversationalAgentToolSettings,
    AgentCustomGuardrail,
    AgentDefinition,
    AgentEscalationChannel,
    AgentEscalationRecipient,
    AgentEscalationRecipientType,
    AgentEscalationResourceConfig,
    AgentGuardrailActionType,
    AgentGuardrailBlockAction,
    AgentGuardrailEscalateAction,
    AgentGuardrailFailAndRetryAction,
    AgentGuardrailLogAction,
    AgentGuardrailSeverityLevel,
    AgentGuardrailUnknownAction,
    AgentGuardrailUserConfirmationAction,
    AgentIntegrationToolResourceConfig,
    AgentInternalBatchTransformToolProperties,
    AgentInternalCreateFileToolProperties,
    AgentInternalDeepRagToolProperties,
    AgentInternalHttpRequestToolProperties,
    AgentInternalToolResourceConfig,
    AgentInternalToolType,
    AgentIxpExtractionResourceConfig,
    AgentIxpVsEscalationResourceConfig,
    AgentMcpResourceConfig,
    AgentMessageRole,
    AgentNumberOperator,
    AgentNumberRule,
    AgentProcessToolResourceConfig,
    AgentQuickFormChannelProperties,
    AgentResourceType,
    AgentSettings,
    AgentToolArgumentPropertiesVariant,
    AgentToolType,
    AgentUnknownGuardrail,
    AgentUnknownResourceConfig,
    AgentUnknownToolResourceConfig,
    AgentVariant,
    AgentWordOperator,
    AgentWordRule,
    ArgumentEmailRecipient,
    ArgumentGroupNameRecipient,
    AssetRecipient,
    BatchTransformFileExtension,
    BatchTransformWebSearchGrounding,
    CachedToolsConfig,
    CitationMode,
    CustomAssigneesRecipient,
    DeepRagFileExtension,
    RoundRobinRecipient,
    StandardRecipient,
    TaskTitleType,
    TextBuilderTaskTitle,
    TextToken,
    TextTokenType,
    ToolOutputRecipient,
    WorkloadRecipient,
)
from uipath.platform.guardrails import (
    EnumListParameterValue,
    MapEnumParameterValue,
)


class TestAgentBuilderConfig:
    def test_agent_with_all_tool_types_loads(self):
        """Test that AgentDefinition can load a complete agent package with all tool types"""

        json_data = {
            "version": "1.0.0",
            "id": "e0f589ff-469a-44b3-8c5f-085826d8fa55",
            "name": "Agent with All Tools",
            "metadata": {"isConversational": False, "storageVersion": "22.0.0"},
            "messages": [
                {
                    "role": "System",
                    "content": "You are an agentic assistant.",
                    "contentTokens": [
                        {
                            "type": "simpleText",
                            "rawString": "You are an agentic assistant.",
                        }
                    ],
                },
                {
                    "role": "User",
                    "content": "Use the provided tools. Execute {{task}} the number of {{times}}.",
                    "contentTokens": [
                        {
                            "type": "simpleText",
                            "rawString": "Use the provided tools. Execute ",
                        },
                        {
                            "type": "variable",
                            "rawString": "input.task",
                        },
                        {
                            "type": "simpleText",
                            "rawString": " the number of ",
                        },
                        {
                            "type": "variable",
                            "rawString": "input.times",
                        },
                        {
                            "type": "simpleText",
                            "rawString": ".",
                        },
                    ],
                },
            ],
            "inputSchema": {
                "type": "object",
                "required": ["task"],
                "properties": {"task": {"type": "string"}, "times": {"type": "number"}},
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "task_summary": {
                        "type": "string",
                        "description": "describe the actions you have taken in a concise step by step summary",
                    }
                },
                "title": "Outputs",
                "required": ["task_summary"],
            },
            "settings": {
                "model": "gpt-5-2025-08-07",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
                "byomProperties": {
                    "connectionId": "test-byom-connection-id",
                    "connectorKey": "uipath-openai-openai",
                },
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "type": "ProcessOrchestration",
                    "$guardrailType": "custom",
                    "id": "001",
                    "rules": [{"$ruleType": "always", "applyTo": "inputAndOutput"}],
                    "selector": {"scopes": ["Tool"]},
                    "inputSchema": {
                        "type": "object",
                        "properties": {"in_arg": {"type": "string", "title": "in_arg"}},
                        "required": [],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "out_arg": {"type": "string", "title": "out_arg"}
                        },
                        "required": [],
                    },
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "processName": "Basic.Agentic.Process.with.In.and.Out.Arguments",
                        "folderPath": "TestFolder/Complete Solution 30 Sept",
                    },
                    "name": "Maestro Workflow",
                    "description": "agentic process to be invoked by the agent",
                },
                {
                    "$resourceType": "escalation",
                    "id": "be506447-2cf1-47e6-a124-2930e6f0f3d8",
                    "channels": [
                        {
                            "name": "Channel",
                            "description": "Channel description",
                            "type": "ActionCenter",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "AgentName": {"type": "string"},
                                    "Statement": {"type": "string"},
                                },
                                "required": ["AgentName", "Statement"],
                            },
                            "outputSchema": {
                                "type": "object",
                                "properties": {"Reason": {"type": "string"}},
                            },
                            "outcomeMapping": {
                                "Approve": "continue",
                                "Reject": "continue",
                            },
                            "properties": {
                                "appName": "AgentQuestionApp",
                                "appVersion": 1,
                                "folderName": "TestFolder/Complete Solution 30 Sept",
                                "resourceKey": "b2ecb40b-dcce-4f71-96ae-8fa895905ae2",
                                "isActionableMessageEnabled": True,
                                "actionableMessageMetaData": {
                                    "fieldSet": {
                                        "type": "fieldSet",
                                        "id": "3705cfbb-d1fb-4567-b1dd-036107c5c084",
                                        "fields": [
                                            {
                                                "id": "AgentName",
                                                "name": "AgentName",
                                                "type": "Fact",
                                                "placeHolderText": "",
                                            },
                                            {
                                                "id": "Statement",
                                                "name": "Statement",
                                                "type": "Fact",
                                                "placeHolderText": "",
                                            },
                                            {
                                                "id": "Reason",
                                                "name": "Reason",
                                                "type": "Input.Text",
                                                "placeHolderText": "",
                                            },
                                        ],
                                    },
                                    "actionSet": {
                                        "type": "actionSet",
                                        "id": "9ecd2de3-7ac3-47a6-836c-af1eaf67f9ca",
                                        "actions": [
                                            {
                                                "id": "Approve",
                                                "name": "Approve",
                                                "title": "Approve",
                                                "type": "Action.Http",
                                                "isPrimary": True,
                                            },
                                            {
                                                "id": "Reject",
                                                "name": "Reject",
                                                "title": "Reject",
                                                "type": "Action.Http",
                                                "isPrimary": True,
                                            },
                                        ],
                                    },
                                },
                            },
                            "recipients": [
                                {
                                    "value": "a26a9809-69ee-427a-9f05-ba00623fef80",
                                    "type": "UserId",
                                }
                            ],
                            "taskTitle": "Test Task",
                            "priority": "Medium",
                            "labels": ["new", "stuff"],
                        }
                    ],
                    "isAgentMemoryEnabled": True,
                    "escalationType": 0,
                    "name": "Human in the Loop App",
                    "description": "an app for the agent to ask questions for the human",
                },
                {
                    "$resourceType": "context",
                    "folderPath": "TestFolder",
                    "indexName": "MCP Documentation Index",
                    "settings": {
                        "threshold": 0,
                        "resultCount": 3,
                        "retrievalMode": "Semantic",
                        "query": {
                            "description": "The query for the Semantic strategy.",
                            "variant": "Dynamic",
                        },
                        "folderPathPrefix": {},
                        "fileExtension": {"value": "All"},
                    },
                    "name": "MCP Documentation Index",
                    "description": "",
                },
                {
                    "$resourceType": "tool",
                    "id": "13b3928e-fad8-4bc1-ac06-31718143ded1",
                    "referenceKey": "b54f2c33-40ee-4dda-b662-b6f787bc1ede",
                    "name": "Basic RPA Process",
                    "type": "process",
                    "description": "RPA process to execute a given task",
                    "location": "external",
                    "isEnabled": True,
                    "inputSchema": {
                        "type": "object",
                        "properties": {"task": {"type": "string"}},
                        "required": ["task"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {"output": {"type": "string"}},
                    },
                    "settings": {},
                    "argumentProperties": {
                        "task": {
                            "variant": "argument",
                            "argumentPath": "$['task']",
                            "isSensitive": False,
                        }
                    },
                    "properties": {
                        "processName": "Basic RPA Process",
                        "folderPath": "TestFolder/Complete Solution 30 Sept",
                    },
                },
                {
                    "$resourceType": "tool",
                    "type": "Api",
                    "inputSchema": {"type": "object", "properties": {}},
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "success": {"type": "boolean"},
                            "summary": {"type": "string"},
                        },
                        "title": "Outputs",
                        "required": ["success", "summary"],
                    },
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "processName": "Basic Http and Log API Wf",
                        "folderPath": "TestFolder/Complete Solution 30 Sept",
                    },
                    "name": "Basic Http and Log API Wf",
                    "description": "api workflow to be invoked by agent",
                },
                {
                    "$resourceType": "mcp",
                    "folderPath": "TestFolder/Complete Solution 30 Sept",
                    "slug": "time-mcp",
                    "availableTools": [
                        {
                            "name": "get_current_time",
                            "description": "Get current time in a specific timezones",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "timezone": {
                                        "type": "string",
                                        "description": "IANA timezone name (e.g., 'America/New_York', 'Europe/London'). Use 'UTC' as local timezone if no timezone provided by the user.",
                                    }
                                },
                                "required": ["timezone"],
                            },
                            "argumentProperties": {
                                "timezone": {
                                    "variant": "textBuilder",
                                    "tokens": [
                                        {
                                            "type": "simpleText",
                                            "rawString": "Europe/London",
                                        },
                                    ],
                                    "isSensitive": False,
                                },
                            },
                        },
                        {
                            "name": "convert_time",
                            "description": "Convert time between timezones",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "source_timezone": {
                                        "type": "string",
                                        "description": "Source IANA timezone name (e.g., 'America/New_York', 'Europe/London'). Use 'UTC' as local timezone if no source timezone provided by the user.",
                                    },
                                    "time": {
                                        "type": "string",
                                        "description": "Time to convert in 24-hour format (HH:MM)",
                                    },
                                    "target_timezone": {
                                        "type": "string",
                                        "description": "Target IANA timezone name (e.g., 'Asia/Tokyo', 'America/San_Francisco'). Use 'UTC' as local timezone if no target timezone provided by the user.",
                                    },
                                },
                                "required": [
                                    "source_timezone",
                                    "time",
                                    "target_timezone",
                                ],
                            },
                        },
                    ],
                    "name": "time_mcp",
                    "description": "mcp server to get the current time",
                },
                {
                    "$resourceType": "tool",
                    "type": "Agent",
                    "inputSchema": {"type": "object", "properties": {}},
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": "Output content",
                            }
                        },
                    },
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "processName": "Current Date Agent",
                        "folderPath": "TestFolder/Complete Solution 30 Sept",
                    },
                    "name": "Current Date Agent",
                    "description": "subagent to be invoked by agent",
                },
                {
                    "$resourceType": "tool",
                    "type": "Integration",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "To": {"type": "string", "title": "To"},
                            "Subject": {"type": "string", "title": "Subject"},
                        },
                        "required": ["To"],
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolPath": "/SendEmail",
                        "objectName": "SendEmail",
                        "toolDisplayName": "Send Email",
                        "toolDescription": "Sends an email message",
                        "method": "POST",
                        "bodyStructure": {
                            "contentType": "multipart",
                            "jsonBodySection": "body",
                        },
                        "connection": {
                            "id": "cccccccc-0000-0000-0000-000000000004",
                            "name": "Gmail Connection",
                            "elementInstanceId": 0,
                            "apiBaseUri": "",
                            "state": "enabled",
                            "isDefault": False,
                            "connector": {
                                "key": "uipath-google-gmail",
                                "name": "Gmail",
                                "enabled": True,
                            },
                            "folder": {"key": "bbbbbbbb-0000-0000-0000-000000000004"},
                            "solutionProperties": {
                                "resourceKey": "cccccccc-0000-0000-0000-000000000004"
                            },
                        },
                        "parameters": [
                            {
                                "name": "To",
                                "displayName": "To",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "fieldVariant": "dynamic",
                                "sortOrder": 1,
                                "required": True,
                            },
                        ],
                    },
                    "name": "Send Email",
                    "description": "Send an email via Gmail",
                    "isEnabled": True,
                },
            ],
            "features": [],
        }

        # Test that the model loads without errors
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Basic assertions
        assert isinstance(config, AgentDefinition), (
            "AgentDefinition should be a low code agent."
        )
        assert config.id == "e0f589ff-469a-44b3-8c5f-085826d8fa55"
        assert config.name == "Agent with All Tools"
        assert config.version == "1.0.0"
        assert len(config.messages) == 2
        assert len(config.resources) == 8  # All tool types + escalation + context + mcp
        assert config.settings.engine == "basic-v1"
        assert config.settings.max_tokens == 16384
        assert config.settings.byom_properties is not None
        assert (
            config.settings.byom_properties.connection_id == "test-byom-connection-id"
        )
        assert config.settings.byom_properties.connector_key == "uipath-openai-openai"

        # Validate resource types
        resource_types = [resource.resource_type for resource in config.resources]
        assert resource_types.count(AgentResourceType.ESCALATION) == 1
        assert resource_types.count(AgentResourceType.TOOL) == 5
        assert resource_types.count(AgentResourceType.CONTEXT) == 1
        assert resource_types.count(AgentResourceType.MCP) == 1

        # Validate tool types (ProcessOrchestration, Process, Api, Agent, Integration)
        tool_resources = [
            r for r in config.resources if r.resource_type == AgentResourceType.TOOL
        ]
        assert len(tool_resources) == 5

        tool_names = [t.name for t in tool_resources]
        assert "Maestro Workflow" in tool_names  # ProcessOrchestration
        assert "Basic RPA Process" in tool_names  # Process
        assert "Basic Http and Log API Wf" in tool_names  # Api
        assert "Current Date Agent" in tool_names  # Agent
        assert "Send Email" in tool_names  # Integration

        # Validate MCP resource
        mcp_resources = [
            r for r in config.resources if r.resource_type == AgentResourceType.MCP
        ]
        assert len(mcp_resources) == 1
        mcp_resource = mcp_resources[0]
        assert isinstance(mcp_resource, AgentMcpResourceConfig)
        assert mcp_resource.name == "time_mcp"
        assert mcp_resource.slug == "time-mcp"
        assert len(mcp_resource.available_tools) == 2
        assert mcp_resource.available_tools[0].name == "get_current_time"
        assert mcp_resource.available_tools[1].name == "convert_time"
        # Validate that outputSchema is None when not provided in JSON
        assert mcp_resource.available_tools[0].output_schema is None
        assert mcp_resource.available_tools[1].output_schema is None

        # Validate escalation resource with detailed properties
        escalation_resource = next(
            r
            for r in config.resources
            if r.resource_type == AgentResourceType.ESCALATION
        )
        assert isinstance(escalation_resource, AgentEscalationResourceConfig)
        assert escalation_resource.name == "Human in the Loop App"
        assert escalation_resource.is_agent_memory_enabled is True
        assert len(escalation_resource.channels) == 1
        channel = escalation_resource.channels[0]
        assert channel.name == "Channel"
        assert channel.task_title == "Test Task"
        assert channel.priority == "Medium"
        assert channel.labels == ["new", "stuff"]

        # Validate context resource
        context_resources = [
            r for r in config.resources if r.resource_type == AgentResourceType.CONTEXT
        ]
        assert len(context_resources) == 1
        assert context_resources[0].name == "MCP Documentation Index"

        # Validate Integration tool resource
        integration_tools = [
            r
            for r in config.resources
            if isinstance(r, AgentIntegrationToolResourceConfig)
        ]
        assert len(integration_tools) == 1
        integration_tool = integration_tools[0]
        assert integration_tool.type == AgentToolType.INTEGRATION
        assert integration_tool.name == "Send Email"
        assert integration_tool.properties.tool_path == "/SendEmail"
        assert integration_tool.properties.method == "POST"
        assert integration_tool.properties.connection.connector is not None
        assert (
            integration_tool.properties.connection.connector["key"]
            == "uipath-google-gmail"
        )
        assert integration_tool.properties.body_structure is not None
        assert integration_tool.properties.body_structure["contentType"] == "multipart"
        assert len(integration_tool.properties.parameters) == 1
        assert integration_tool.properties.parameters[0].name == "To"

    def test_agent_config_loads_guardrails(self):
        """Test that AgentConfig can load and parse both Custom and Built-in guardrails from real JSON"""

        json_data = {
            "id": "55f89eb5-e4dc-4129-8c3d-da80f6c7f921",
            "name": "NumberTranslator",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {
                "type": "object",
                "required": ["number"],
                "properties": {"number": {"type": "string", "description": "number"}},
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "Output content"}
                },
            },
            "metadata": {"storageVersion": "23.0.0", "isConversational": False},
            "resources": [
                {
                    "$resourceType": "tool",
                    "name": "StringToNumber",
                    "description": "Converts word to number",
                    "type": "agent",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"word": {"type": "string"}},
                        "required": ["word"],
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "processName": "StringToNumber",
                        "folderPath": "solution_folder",
                    },
                }
            ],
            "guardrails": [
                {
                    "$guardrailType": "builtInValidator",
                    "id": "2f36abe1-2ae1-457b-b565-ccf7a1b6d088",
                    "name": "PII detection guardrail",
                    "description": "This validator is designed to detect personally identifiable information using Azure Cognitive Services",
                    "validatorType": "pii_detection",
                    "validatorParameters": [
                        {
                            "$parameterType": "enum-list",
                            "id": "entities",
                            "value": ["Email", "Address"],
                        },
                        {
                            "$parameterType": "map-enum",
                            "id": "entityThresholds",
                            "value": {"Email": 1, "Address": 0.7},
                        },
                    ],
                    "action": {
                        "$actionType": "escalate",
                        "app": {
                            "id": "cf4cb73d-7310-49b1-9a9e-e7653dad7f4e",
                            "version": "0",
                            "name": "-Guardrail Form",
                            "folderId": "d0195402-505d-54c1-0b94-5faa5bf69ad1",
                            "folderName": "solution_folder",
                        },
                        "recipient": {
                            "type": 1,
                            "value": "5f872639-fc71-4a50-b17d-f68eb357b436",
                            "displayName": "User Name",
                        },
                    },
                    "enabledForEvals": True,
                    "selector": {"scopes": ["Tool"], "matchNames": ["StringToNumber"]},
                },
                {
                    "$guardrailType": "custom",
                    "id": "7b2a9218-c3d2-4f19-a800-8d6fe77a64e2",
                    "name": "ExcludeHELLO",
                    "description": 'the input shouldn\'t be "hello"',
                    "rules": [
                        {
                            "$ruleType": "word",
                            "fieldSelector": {
                                "$selectorType": "specific",
                                "fields": [{"path": "word", "source": "input"}],
                            },
                            "operator": "doesNotContain",
                            "value": "hello",
                        }
                    ],
                    "action": {"$actionType": "block", "reason": 'Input is "hello"'},
                    "enabledForEvals": True,
                    "selector": {"scopes": ["Tool"], "matchNames": ["StringToNumber"]},
                },
            ],
            "messages": [
                {
                    "role": "system",
                    "content": "You are a English to Romanian translator",
                },
                {
                    "role": "user",
                    "content": "Use the tool StringToNumber to convert the string {{number}} into a number type, then write the obtained number in romanian. ",
                },
            ],
        }

        # Parse with TypeAdapter
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate the main agent properties
        assert isinstance(config, AgentDefinition), "Agent should be a AgentDefinition"

        # Validate tool resource type discrimination
        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentProcessToolResourceConfig), (
            "Tool should be parsed as AgentProcessToolResourceConfig based on type='Agent'"
        )
        assert tool_resource.resource_type == AgentResourceType.TOOL
        assert tool_resource.type == AgentToolType.AGENT  # The discriminator field

        # Validate agent-level guardrails
        assert config.guardrails is not None
        assert len(config.guardrails) == 2

        # Test built-in validator at agent level
        agent_builtin_guardrail = config.guardrails[0]
        assert isinstance(agent_builtin_guardrail, AgentBuiltInValidatorGuardrail), (
            "Agent guardrail should be AgentBuiltInValidatorGuardrail"
        )

        # Check base guardrail properties
        assert agent_builtin_guardrail.id == "2f36abe1-2ae1-457b-b565-ccf7a1b6d088"
        assert agent_builtin_guardrail.name == "PII detection guardrail"
        assert (
            agent_builtin_guardrail.description
            == "This validator is designed to detect personally identifiable information using Azure Cognitive Services"
        )
        assert agent_builtin_guardrail.enabled_for_evals is True
        assert agent_builtin_guardrail.selector is not None
        assert agent_builtin_guardrail.selector.scopes == ["Tool"]
        assert agent_builtin_guardrail.selector.match_names == ["StringToNumber"]

        # Check built-in validator specific properties
        assert agent_builtin_guardrail.guardrail_type == "builtInValidator"
        assert agent_builtin_guardrail.validator_type == "pii_detection"
        assert len(agent_builtin_guardrail.validator_parameters) == 2

        # Check validator parameters
        enum_param = agent_builtin_guardrail.validator_parameters[0]
        assert isinstance(enum_param, EnumListParameterValue), (
            "Should be EnumListParameterValue based on $parameterType='enum-list'"
        )
        assert enum_param.parameter_type == "enum-list"
        assert enum_param.id == "entities"
        assert enum_param.value == ["Email", "Address"]

        map_param = agent_builtin_guardrail.validator_parameters[1]
        assert isinstance(map_param, MapEnumParameterValue), (
            "Should be MapEnumParameterValue based on $parameterType='map-enum'"
        )
        assert map_param.parameter_type == "map-enum"
        assert map_param.id == "entityThresholds"
        assert map_param.value == {"Email": 1, "Address": 0.7}

        # Check action
        escalate_action = agent_builtin_guardrail.action
        assert isinstance(escalate_action, AgentGuardrailEscalateAction), (
            "Should be EscalateAction based on $actionType='escalate'"
        )
        assert escalate_action.action_type == "escalate"
        assert escalate_action.app.id == "cf4cb73d-7310-49b1-9a9e-e7653dad7f4e"
        assert escalate_action.app.name == "-Guardrail Form"
        assert escalate_action.app.folder_name == "solution_folder"
        assert escalate_action.recipient.type == AgentEscalationRecipientType.USER_ID
        assert escalate_action.recipient.value == "5f872639-fc71-4a50-b17d-f68eb357b436"
        assert escalate_action.recipient.display_name == "User Name"

        # Test custom guardrail at agent level
        agent_custom_guardrail = config.guardrails[1]
        assert isinstance(agent_custom_guardrail, AgentCustomGuardrail), (
            "Agent custom guardrail should be AgentCustomGuardrail"
        )

        # Check base guardrail properties
        assert agent_custom_guardrail.id == "7b2a9218-c3d2-4f19-a800-8d6fe77a64e2"
        assert agent_custom_guardrail.name == "ExcludeHELLO"
        assert agent_custom_guardrail.description == 'the input shouldn\'t be "hello"'
        assert agent_custom_guardrail.enabled_for_evals is True
        assert agent_custom_guardrail.selector.scopes == ["Tool"]
        assert agent_custom_guardrail.selector.match_names == ["StringToNumber"]

        # Check custom guardrail specific properties
        assert agent_custom_guardrail.guardrail_type == "custom"
        assert len(agent_custom_guardrail.rules) == 1

        # Check rule
        rule = agent_custom_guardrail.rules[0]
        assert isinstance(rule, AgentWordRule), (
            "Rule should be WordRule based on $ruleType='word'"
        )
        assert rule.rule_type == "word"
        assert rule.operator == "doesNotContain"  # Updated to use the correct operator
        assert rule.value == "hello"

        # Check field selector
        assert rule.field_selector.selector_type == "specific"
        assert len(rule.field_selector.fields) == 1
        assert rule.field_selector.fields[0].path == "word"
        assert rule.field_selector.fields[0].source == "input"

        # Check action
        block_action = agent_custom_guardrail.action
        assert isinstance(block_action, AgentGuardrailBlockAction), (
            "Should be BlockAction based on $actionType='block'"
        )
        assert block_action.action_type == "block"
        assert block_action.reason == 'Input is "hello"'

    def test_agent_with_gmail_send_email_integration(self):
        """Test agent with Gmail Send Email integration tool"""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000001",
            "name": "Agent with Send Email Tool",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "type": "Integration",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "SaveAsDraft": {
                                "type": "boolean",
                                "title": "Save as draft",
                                "description": "Send an email message. By default, the email will be saved as draft.",
                            },
                            "CC": {
                                "type": "string",
                                "title": "CC",
                                "description": "The secondary recipients of the email, separated by comma (,)",
                            },
                            "Importance": {
                                "type": "string",
                                "title": "Importance",
                                "description": "The importance of the mail",
                                "enum": ["normal"],
                                "oneOf": [
                                    {"const": "normal", "title": "Normal"},
                                    {"const": "high", "title": "High"},
                                    {"const": "low", "title": "Low"},
                                ],
                            },
                            "ReplyTo": {
                                "type": "string",
                                "title": "Reply to",
                                "description": "The email addresses to use when replying, separated by comma (,)",
                            },
                            "BCC": {
                                "type": "string",
                                "title": "BCC",
                                "description": "The hidden recipients of the email, separated by comma (,)",
                            },
                            "To": {
                                "type": "string",
                                "title": "To",
                                "description": "The primary recipients of the email, separated by comma (,)",
                            },
                            "Body": {
                                "type": "string",
                                "title": "Body",
                                "description": "The body of the email",
                            },
                            "Subject": {
                                "type": "string",
                                "title": "Subject",
                                "description": "The subject of the email",
                            },
                        },
                        "additionalProperties": False,
                        "required": ["To"],
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolPath": "/SendEmail",
                        "objectName": "SendEmail",
                        "toolDisplayName": "Send Email",
                        "toolDescription": "Sends an email message",
                        "method": "POST",
                        "bodyStructure": {
                            "contentType": "multipart",
                            "jsonBodySection": "body",
                        },
                        "connection": {
                            "id": "cccccccc-0000-0000-0000-000000000001",
                            "name": "Gmail Connection",
                            "elementInstanceId": 0,
                            "apiBaseUri": "",
                            "state": "enabled",
                            "isDefault": False,
                            "connector": {
                                "key": "uipath-google-gmail",
                                "name": "Gmail",
                                "enabled": True,
                            },
                            "folder": {"key": "bbbbbbbb-0000-0000-0000-000000000001"},
                            "solutionProperties": {
                                "resourceKey": "cccccccc-0000-0000-0000-000000000001"
                            },
                        },
                        "parameters": [
                            {
                                "name": "body",
                                "displayName": "Body",
                                "type": "string",
                                "fieldLocation": "multipart",
                                "value": "{{prompt}}",
                                "description": "The message body\n",
                                "position": "primary",
                                "sortOrder": 1,
                                "required": True,
                                "fieldVariant": "dynamic",
                                "dynamic": True,
                                "isCascading": False,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "SaveAsDraft",
                                "displayName": "Save as draft",
                                "type": "boolean",
                                "fieldLocation": "query",
                                "value": False,
                                "description": "",
                                "position": "primary",
                                "sortOrder": 2,
                                "required": False,
                                "fieldVariant": "static",
                                "dynamic": True,
                                "isCascading": False,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "To",
                                "displayName": "To",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "description": "The primary recipients of the email, separated by comma (,)",
                                "position": "primary",
                                "sortOrder": 3,
                                "required": True,
                                "fieldVariant": "dynamic",
                                "isCascading": False,
                                "dynamic": True,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "Subject",
                                "displayName": "Subject",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "description": "The subject of the email",
                                "position": "primary",
                                "sortOrder": 4,
                                "required": False,
                                "fieldVariant": "dynamic",
                                "isCascading": False,
                                "dynamic": True,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "Body",
                                "displayName": "Body",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "description": "The body of the email",
                                "componentType": "RichTextEditorHTML",
                                "position": "primary",
                                "sortOrder": 5,
                                "required": False,
                                "fieldVariant": "dynamic",
                                "isCascading": False,
                                "dynamic": True,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "file",
                                "displayName": "Attachment",
                                "type": "file",
                                "fieldLocation": "multipart",
                                "value": "{{prompt}}",
                                "description": "The attachment to be sent with the email",
                                "position": "primary",
                                "sortOrder": 6,
                                "required": False,
                                "fieldVariant": "dynamic",
                                "dynamic": True,
                                "isCascading": False,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "Importance",
                                "displayName": "Importance",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "normal",
                                "description": "",
                                "position": "secondary",
                                "sortOrder": 7,
                                "required": False,
                                "fieldVariant": "static",
                                "isCascading": False,
                                "dynamic": True,
                                "enumValues": [
                                    {"name": "Normal", "value": "normal"},
                                    {"name": "High", "value": "high"},
                                    {"name": "Low", "value": "low"},
                                ],
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "ReplyTo",
                                "displayName": "Reply to",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "description": "The email addresses to use when replying, separated by comma (,)",
                                "position": "secondary",
                                "sortOrder": 8,
                                "required": False,
                                "fieldVariant": "dynamic",
                                "isCascading": False,
                                "dynamic": True,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "CC",
                                "displayName": "CC",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "description": "The secondary recipients of the email, separated by comma (,)",
                                "position": "secondary",
                                "sortOrder": 9,
                                "required": False,
                                "fieldVariant": "dynamic",
                                "isCascading": False,
                                "dynamic": True,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                            {
                                "name": "BCC",
                                "displayName": "BCC",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "description": "The hidden recipients of the email, separated by comma (,)",
                                "position": "secondary",
                                "sortOrder": 10,
                                "required": False,
                                "fieldVariant": "dynamic",
                                "isCascading": False,
                                "dynamic": True,
                                "enumValues": None,
                                "loadReferenceOptionsByDefault": None,
                                "dynamicBehavior": [],
                                "reference": None,
                            },
                        ],
                    },
                    "name": "Send Email",
                    "description": "Sends an email message",
                    "isEnabled": True,
                }
            ],
            "features": [],
        }

        # Test deserialization
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate agent
        assert config.id == "aaaaaaaa-0000-0000-0000-000000000001"
        assert config.name == "Agent with Send Email Tool"
        assert len(config.resources) == 1

        # Validate integration tool
        tool = config.resources[0]
        assert isinstance(tool, AgentIntegrationToolResourceConfig)
        assert tool.type == AgentToolType.INTEGRATION
        assert tool.name == "Send Email"
        assert tool.description == "Sends an email message"

        # Validate tool properties
        assert tool.properties.tool_path == "/SendEmail"
        assert tool.properties.object_name == "SendEmail"
        assert tool.properties.tool_display_name == "Send Email"
        assert tool.properties.method == "POST"

        # Validate connection
        assert tool.properties.connection is not None
        assert tool.properties.connection.connector is not None
        assert tool.properties.connection.connector["key"] == "uipath-google-gmail"

        # Validate body structure
        assert tool.properties.body_structure is not None
        assert tool.properties.body_structure["contentType"] == "multipart"

        # Validate parameters
        assert len(tool.properties.parameters) == 10
        assert tool.properties.parameters[0].name == "body"
        assert tool.properties.parameters[0].field_location == "multipart"
        assert tool.properties.parameters[0].required is True

        # Validate additional email parameters
        param_names = [p.name for p in tool.properties.parameters]
        assert "Subject" in param_names
        assert "Body" in param_names
        assert "CC" in param_names
        assert "BCC" in param_names
        assert "ReplyTo" in param_names
        assert "Importance" in param_names

        # Validate input_schema properties
        assert tool.input_schema is not None
        assert tool.input_schema["type"] == "object"
        assert "properties" in tool.input_schema
        assert "required" in tool.input_schema
        assert tool.input_schema["required"] == ["To"]
        assert tool.input_schema["additionalProperties"] is False

        # Validate input_schema property fields
        schema_props = tool.input_schema["properties"]
        assert "SaveAsDraft" in schema_props
        assert schema_props["SaveAsDraft"]["type"] == "boolean"
        assert schema_props["SaveAsDraft"]["title"] == "Save as draft"

        assert "To" in schema_props
        assert schema_props["To"]["type"] == "string"
        assert schema_props["To"]["title"] == "To"
        assert "separated by comma" in schema_props["To"]["description"]

        assert "Subject" in schema_props
        assert schema_props["Subject"]["type"] == "string"

        assert "Body" in schema_props
        assert schema_props["Body"]["type"] == "string"
        assert schema_props["Body"]["description"] == "The body of the email"

        assert "CC" in schema_props
        assert schema_props["CC"]["type"] == "string"

        assert "BCC" in schema_props
        assert schema_props["BCC"]["type"] == "string"

        assert "ReplyTo" in schema_props
        assert schema_props["ReplyTo"]["type"] == "string"
        assert schema_props["ReplyTo"]["title"] == "Reply to"

        assert "Importance" in schema_props
        assert schema_props["Importance"]["type"] == "string"
        assert "enum" in schema_props["Importance"]
        assert schema_props["Importance"]["enum"] == ["normal"]
        assert "oneOf" in schema_props["Importance"]
        assert len(schema_props["Importance"]["oneOf"]) == 3

    def test_agent_with_jira_create_issue_integration(self):
        """Test agent with Jira Create Issue (Task) integration tool"""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000002",
            "name": "Jira CreateIssue Agent",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "type": "Integration",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "projectKey": {"type": "string", "title": "Project Key"},
                            "summary": {"type": "string", "title": "Summary"},
                            "description": {"type": "string", "title": "Description"},
                        },
                        "required": ["projectKey", "summary"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "key": {"type": "string"},
                        },
                    },
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolPath": "/CreateIssue",
                        "objectName": "CreateIssue",
                        "toolDisplayName": "Create Issue",
                        "toolDescription": "Creates a new Jira issue",
                        "method": "POST",
                        "bodyStructure": {
                            "contentType": "json",
                            "jsonBodySection": "body",
                        },
                        "connection": {
                            "id": "cccccccc-0000-0000-0000-000000000002",
                            "name": "Jira Connection",
                            "elementInstanceId": 0,
                            "apiBaseUri": "",
                            "state": "enabled",
                            "isDefault": False,
                            "connector": {
                                "key": "uipath-atlassian-jira",
                                "name": "Jira",
                                "enabled": True,
                            },
                            "folder": {"key": "bbbbbbbb-0000-0000-0000-000000000002"},
                            "solutionProperties": {
                                "resourceKey": "cccccccc-0000-0000-0000-000000000002"
                            },
                        },
                        "parameters": [
                            {
                                "name": "projectKey",
                                "displayName": "Project Key",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "fieldVariant": "dynamic",
                                "sortOrder": 1,
                                "required": True,
                            },
                            {
                                "name": "summary",
                                "displayName": "Summary",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "fieldVariant": "dynamic",
                                "sortOrder": 2,
                                "required": True,
                            },
                            {
                                "name": "issueType",
                                "displayName": "Issue Type",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "Task",
                                "fieldVariant": "static",
                                "sortOrder": 3,
                                "required": True,
                            },
                        ],
                    },
                    "name": "Create Issue",
                    "description": "Creates a new Jira issue",
                    "isEnabled": True,
                }
            ],
            "features": [],
        }

        # Test deserialization
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate agent
        assert config.name == "Jira CreateIssue Agent"
        assert len(config.resources) == 1

        # Validate integration tool
        tool = config.resources[0]
        assert isinstance(tool, AgentIntegrationToolResourceConfig)
        assert tool.type == AgentToolType.INTEGRATION
        assert tool.name == "Create Issue"

        # Validate tool properties
        assert tool.properties.tool_path == "/CreateIssue"
        assert tool.properties.method == "POST"
        assert tool.properties.connection is not None
        assert tool.properties.connection.connector is not None
        assert tool.properties.connection.connector["key"] == "uipath-atlassian-jira"

        # Validate body structure
        assert tool.properties.body_structure is not None
        assert tool.properties.body_structure["contentType"] == "json"

        # Validate parameters
        assert len(tool.properties.parameters) == 3
        # Check for static parameter
        static_param = next(
            p for p in tool.properties.parameters if p.field_variant == "static"
        )
        assert static_param.name == "issueType"
        assert static_param.value == "Task"

        # Validate input_schema properties
        assert tool.input_schema is not None
        assert tool.input_schema["type"] == "object"
        assert "properties" in tool.input_schema
        assert "required" in tool.input_schema
        assert tool.input_schema["required"] == ["projectKey", "summary"]

        # Validate input_schema property fields
        schema_props = tool.input_schema["properties"]
        assert "projectKey" in schema_props
        assert schema_props["projectKey"]["type"] == "string"
        assert schema_props["projectKey"]["title"] == "Project Key"

        assert "summary" in schema_props
        assert schema_props["summary"]["type"] == "string"
        assert schema_props["summary"]["title"] == "Summary"

        assert "description" in schema_props
        assert schema_props["description"]["type"] == "string"
        assert schema_props["description"]["title"] == "Description"

    def test_agent_with_jira_search_issues_integration(self):
        """Test agent with Jira Search Issues integration tool"""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000003",
            "name": "Jira SearchIssues Agent",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "type": "Integration",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "jql": {
                                "type": "string",
                                "title": "JQL Query",
                                "description": "Jira Query Language query string",
                            }
                        },
                        "required": ["jql"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "issues": {"type": "array"},
                            "total": {"type": "integer"},
                        },
                    },
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolPath": "/SearchIssues",
                        "objectName": "SearchIssues",
                        "toolDisplayName": "Search Issues",
                        "toolDescription": "Search issues in Jira",
                        "method": "GET",
                        "bodyStructure": {
                            "contentType": "json",
                            "jsonBodySection": "body",
                        },
                        "connection": {
                            "id": "cccccccc-0000-0000-0000-000000000003",
                            "name": "Jira Connection",
                            "elementInstanceId": 0,
                            "apiBaseUri": "",
                            "state": "enabled",
                            "isDefault": False,
                            "connector": {
                                "key": "uipath-atlassian-jira",
                                "name": "Jira",
                                "enabled": True,
                            },
                            "folder": {"key": "bbbbbbbb-0000-0000-0000-000000000003"},
                            "solutionProperties": {
                                "resourceKey": "cccccccc-0000-0000-0000-000000000003"
                            },
                        },
                        "parameters": [
                            {
                                "name": "jql",
                                "displayName": "JQL Query",
                                "type": "string",
                                "fieldLocation": "query",
                                "value": "{{prompt}}",
                                "fieldVariant": "dynamic",
                                "sortOrder": 1,
                                "required": True,
                            }
                        ],
                    },
                    "name": "Search Issues",
                    "description": "Search issues in Jira",
                    "isEnabled": True,
                }
            ],
            "features": [],
        }

        # Test deserialization
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate agent
        assert config.name == "Jira SearchIssues Agent"
        assert len(config.resources) == 1

        # Validate integration tool
        tool = config.resources[0]
        assert isinstance(tool, AgentIntegrationToolResourceConfig)
        assert tool.type == AgentToolType.INTEGRATION
        assert tool.name == "Search Issues"

        # Validate tool properties
        assert tool.properties.tool_path == "/SearchIssues"
        assert tool.properties.method == "GET"
        assert tool.properties.connection is not None
        assert tool.properties.connection.connector is not None
        assert tool.properties.connection.connector["key"] == "uipath-atlassian-jira"

        # Validate parameters - query parameter
        assert len(tool.properties.parameters) == 1
        param = tool.properties.parameters[0]
        assert param.name == "jql"
        assert param.field_location == "query"  # GET method uses query parameters
        assert param.required is True

        # Validate input_schema properties
        assert tool.input_schema is not None
        assert tool.input_schema["type"] == "object"
        assert "properties" in tool.input_schema
        assert "required" in tool.input_schema
        assert tool.input_schema["required"] == ["jql"]

        # Validate input_schema property fields
        schema_props = tool.input_schema["properties"]
        assert "jql" in schema_props
        assert schema_props["jql"]["type"] == "string"
        assert schema_props["jql"]["title"] == "JQL Query"
        assert schema_props["jql"]["description"] == "Jira Query Language query string"

    def test_agent_with_unknown_guardrail_type(self):
        """Test that AgentDefinition handles unknown guardrail types gracefully"""

        json_data = {
            "id": "test-unknown-guardrail",
            "name": "Agent with Unknown Guardrail",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "guardrails": [
                {
                    "$guardrailType": "futureGuardrailType",
                    "id": "future-guardrail-id",
                    "name": "Future Guardrail",
                    "description": "A guardrail type that doesn't exist yet",
                    "someNewField": "someValue",
                    "action": {"$actionType": "block", "reason": "Test reason"},
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.guardrails is not None
        assert len(config.guardrails) == 1

        unknown_guardrail = config.guardrails[0]
        assert isinstance(unknown_guardrail, AgentUnknownGuardrail)
        assert unknown_guardrail.guardrail_type == "unknown"
        assert unknown_guardrail.raw["$guardrailType"] == "futureGuardrailType"
        assert unknown_guardrail.raw["name"] == "Future Guardrail"
        assert unknown_guardrail.raw["someNewField"] == "someValue"

    def test_agent_with_unknown_action_type(self):
        """Test that AgentDefinition handles unknown action types gracefully"""

        json_data = {
            "id": "test-unknown-action",
            "name": "Agent with Unknown Action",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "guardrails": [
                {
                    "$guardrailType": "custom",
                    "id": "custom-guardrail-with-unknown-action",
                    "name": "Custom Guardrail",
                    "description": "Custom guardrail with unknown action",
                    "rules": [{"$ruleType": "always", "applyTo": "inputAndOutput"}],
                    "action": {
                        "$actionType": "futureActionType",
                        "someParameter": "someValue",
                        "anotherParameter": 123,
                    },
                    "enabledForEvals": True,
                    "selector": {"scopes": ["Agent"]},
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.guardrails is not None
        assert len(config.guardrails) == 1

        custom_guardrail = config.guardrails[0]
        assert isinstance(custom_guardrail, AgentCustomGuardrail)
        assert custom_guardrail.guardrail_type == "custom"

        action = custom_guardrail.action
        assert isinstance(action, AgentGuardrailUnknownAction)
        assert action.action_type == AgentGuardrailActionType.UNKNOWN
        assert action.details is not None
        assert action.details["$actionType"] == "futureActionType"
        assert action.details["someParameter"] == "someValue"
        assert action.details["anotherParameter"] == 123

    @staticmethod
    def _definition_with_guardrail_action(action: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "test-action",
            "name": "Agent with a guardrail",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "guardrails": [
                {
                    "$guardrailType": "custom",
                    "id": "g",
                    "name": "Custom Guardrail",
                    "description": "",
                    "rules": [{"$ruleType": "always", "applyTo": "input"}],
                    "action": action,
                    "enabledForEvals": True,
                    "selector": {"scopes": ["Tool"], "matchNames": ["Send Email"]},
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

    @pytest.mark.parametrize(
        "action, expected",
        [
            ({"$actionType": "failAndRetry", "maxFailedAttempts": 5}, 5),
            ({"$actionType": "FailAndRetry", "maxFailedAttempts": 2}, 2),
            ({"$actionType": "failandretry"}, 3),
        ],
    )
    def test_fail_and_retry_guardrail_action(
        self, action: dict[str, Any], expected: int
    ):
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            self._definition_with_guardrail_action(action)
        )

        assert config.guardrails is not None
        guardrail = config.guardrails[0]
        assert isinstance(guardrail, AgentCustomGuardrail)
        assert isinstance(guardrail.action, AgentGuardrailFailAndRetryAction)
        assert guardrail.action.model_dump(by_alias=True, mode="json") == {
            "$actionType": "failAndRetry",
            "maxFailedAttempts": expected,
        }

    @pytest.mark.parametrize("attempts", [1, 11])
    def test_fail_and_retry_refuses_attempts_out_of_range(self, attempts: int):
        with pytest.raises(ValidationError, match="maxFailedAttempts"):
            TypeAdapter(AgentDefinition).validate_python(
                self._definition_with_guardrail_action(
                    {"$actionType": "failAndRetry", "maxFailedAttempts": attempts}
                )
            )

    @pytest.mark.parametrize("action_type", ["userConfirmation", "UserConfirmation"])
    def test_user_confirmation_guardrail_action(self, action_type: str):
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            self._definition_with_guardrail_action({"$actionType": action_type})
        )

        assert config.guardrails is not None
        guardrail = config.guardrails[0]
        assert isinstance(guardrail, AgentCustomGuardrail)
        assert isinstance(guardrail.action, AgentGuardrailUserConfirmationAction)
        assert guardrail.action.model_dump(by_alias=True, mode="json") == {
            "$actionType": "userConfirmation"
        }

    def test_agent_with_unknown_context_retrieval_mode(self):
        """Test that AgentDefinition handles unknown context retrieval modes gracefully"""

        json_data = {
            "id": "test-unknown-retrieval-mode",
            "name": "Agent with Unknown Retrieval Mode",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "context",
                    "folderPath": "TestFolder",
                    "indexName": "Test Index",
                    "settings": {
                        "threshold": 0.5,
                        "resultCount": 5,
                        "retrievalMode": "FutureRetrievalMode",
                        "query": {"description": "Test query", "variant": "Dynamic"},
                    },
                    "name": "Test Context",
                    "description": "Context with unknown retrieval mode",
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert len(config.resources) == 1

        context_resource = config.resources[0]
        assert isinstance(context_resource, AgentContextResourceConfig)
        assert context_resource.resource_type == AgentResourceType.CONTEXT
        assert context_resource.settings is not None
        assert (
            context_resource.settings.retrieval_mode
            == AgentContextRetrievalMode.UNKNOWN
        )

    def test_context_settings_variant_case_insensitive(self):
        """Test that context query setting variant handles different casings."""

        json_data = {
            "id": "test-variant-case",
            "name": "Agent with mixed-case variants",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "context",
                    "folderPath": "TestFolder",
                    "indexName": "Test Index",
                    "settings": {
                        "threshold": 0.5,
                        "resultCount": 5,
                        "retrievalMode": "semantic",
                        "query": {
                            "value": "{{searchQuery}}",
                            "variant": "Argument",
                        },
                        "folderPathPrefix": {
                            "variant": "Static",
                            "value": "/docs",
                        },
                    },
                    "name": "Test Context",
                    "description": "Context with mixed-case variants",
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        context_resource = config.resources[0]
        assert isinstance(context_resource, AgentContextResourceConfig)
        assert context_resource.settings is not None
        assert (
            context_resource.settings.query.variant
            == AgentToolArgumentPropertiesVariant.ARGUMENT
        )
        assert context_resource.settings.folder_path_prefix is not None
        assert (
            context_resource.settings.folder_path_prefix.variant
            == AgentToolArgumentPropertiesVariant.STATIC
        )

    def test_agent_with_unknown_resource_type(self):
        """Test that AgentDefinition handles unknown resource types gracefully"""

        json_data = {
            "id": "test-unknown-resource",
            "name": "Agent with Unknown Resource",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "futureResourceType",
                    "name": "Future Resource",
                    "description": "A resource type that doesn't exist yet",
                    "someNewField": "someValue",
                    "anotherField": {"nested": "data"},
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert len(config.resources) == 1

        unknown_resource = config.resources[0]
        assert isinstance(unknown_resource, AgentUnknownResourceConfig)
        assert unknown_resource.resource_type == AgentResourceType.UNKNOWN
        assert unknown_resource.name == "Future Resource"
        assert unknown_resource.description == "A resource type that doesn't exist yet"

    def test_agent_with_create_file_tool(self):
        json_data = {
            "id": "test-create-file",
            "name": "Agent with Create File",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "tool",
                    "type": "internal",
                    "referenceKey": None,
                    "name": "Create File",
                    "isEnabled": True,
                    "description": "Create a file and attach it to the job.",
                    "properties": {"toolType": "create-file"},
                    "inputSchema": {
                        "type": "object",
                        "properties": {"file_name": {"type": "string"}},
                        "required": ["file_name"],
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "settings": {},
                    "argumentProperties": {},
                    "guardrail": {"policies": []},
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentInternalToolResourceConfig)
        assert isinstance(
            tool_resource.properties, AgentInternalCreateFileToolProperties
        )
        assert tool_resource.properties.tool_type == AgentInternalToolType.CREATE_FILE

    def test_agent_with_unknown_tool_type(self):
        """Test that AgentDefinition handles unknown tool types gracefully"""

        json_data = {
            "id": "test-unknown-tool",
            "name": "Agent with Unknown Tool",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "tool",
                    "type": "FutureToolType",
                    "name": "Future Tool",
                    "description": "A tool type that doesn't exist yet",
                    "inputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "someNewToolField": "someValue",
                }
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert len(config.resources) == 1

        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentUnknownToolResourceConfig)
        assert tool_resource.resource_type == AgentResourceType.TOOL
        assert tool_resource.type == AgentToolType.UNKNOWN
        assert tool_resource.name == "Future Tool"
        assert tool_resource.description == "A tool type that doesn't exist yet"

    def test_agent_with_mixed_known_and_unknown_types(self):
        """Test that AgentDefinition handles a mix of known and unknown types"""

        json_data = {
            "id": "test-mixed-types",
            "name": "Agent with Mixed Types",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "tool",
                    "type": "Agent",
                    "name": "Valid Agent Tool",
                    "description": "A valid agent tool",
                    "inputSchema": {"type": "object", "properties": {}},
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "settings": {},
                    "properties": {
                        "processName": "TestAgent",
                        "folderPath": "TestFolder",
                    },
                },
                {
                    "$resourceType": "tool",
                    "type": "UnknownToolType",
                    "name": "Unknown Tool",
                    "description": "An unknown tool type",
                    "inputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                },
                {
                    "$resourceType": "context",
                    "folderPath": "TestFolder",
                    "indexName": "Test Index",
                    "settings": {
                        "threshold": 0,
                        "resultCount": 3,
                        "retrievalMode": "Semantic",
                    },
                    "name": "Valid Context",
                    "description": "A valid context resource",
                },
                {
                    "$resourceType": "unknownResourceType",
                    "name": "Unknown Resource",
                    "description": "An unknown resource type",
                },
            ],
            "guardrails": [
                {
                    "$guardrailType": "custom",
                    "id": "valid-custom",
                    "name": "Valid Custom Guardrail",
                    "description": "A valid custom guardrail",
                    "rules": [{"$ruleType": "always", "applyTo": "inputAndOutput"}],
                    "action": {"$actionType": "block", "reason": "Test reason"},
                    "enabledForEvals": True,
                    "selector": {"scopes": ["Agent"]},
                },
                {
                    "$guardrailType": "unknownGuardrailType",
                    "id": "unknown-guardrail",
                    "name": "Unknown Guardrail",
                    "description": "An unknown guardrail type",
                },
                {
                    "$guardrailType": "builtInValidator",
                    "id": "valid-builtin",
                    "name": "Valid Built-in Guardrail",
                    "description": "A valid built-in guardrail",
                    "validatorType": "pii_detection",
                    "validatorParameters": [],
                    "action": {
                        "$actionType": "unknownActionType",
                        "someParameter": "value",
                    },
                    "enabledForEvals": True,
                    "selector": {"scopes": ["Agent"]},
                },
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate resources
        assert len(config.resources) == 4

        # First resource should be a valid agent tool
        assert isinstance(config.resources[0], AgentProcessToolResourceConfig)
        assert config.resources[0].type == AgentToolType.AGENT

        # Second resource should be unknown tool
        assert isinstance(config.resources[1], AgentUnknownToolResourceConfig)
        assert config.resources[1].type == AgentToolType.UNKNOWN

        # Third resource should be valid context
        assert isinstance(config.resources[2], AgentContextResourceConfig)
        assert config.resources[2].resource_type == AgentResourceType.CONTEXT

        # Fourth resource should be unknown resource
        assert isinstance(config.resources[3], AgentUnknownResourceConfig)
        assert config.resources[3].resource_type == AgentResourceType.UNKNOWN

        # Validate guardrails
        assert config.guardrails is not None
        assert len(config.guardrails) == 3

        # First guardrail should be valid custom
        assert isinstance(config.guardrails[0], AgentCustomGuardrail)
        assert config.guardrails[0].guardrail_type == "custom"
        assert isinstance(config.guardrails[0].action, AgentGuardrailBlockAction)

        # Second guardrail should be unknown
        assert isinstance(config.guardrails[1], AgentUnknownGuardrail)
        assert config.guardrails[1].guardrail_type == "unknown"

        # Third guardrail should be valid built-in with unknown action
        assert isinstance(config.guardrails[2], AgentBuiltInValidatorGuardrail)
        assert config.guardrails[2].guardrail_type == "builtInValidator"
        assert isinstance(config.guardrails[2].action, AgentGuardrailUnknownAction)
        assert (
            config.guardrails[2].action.action_type == AgentGuardrailActionType.UNKNOWN
        )

    def test_mcp_resource_with_output_schema(self):
        """Test that AgentDefinition can load MCP resources with outputSchema in tools"""

        json_data = {
            "version": "1.0.0",
            "id": "test-mcp-output-schema",
            "name": "Agent with MCP Output Schema",
            "metadata": {"isConversational": False, "storageVersion": "36.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."}
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "mcp",
                    "folderPath": "solution_folder",
                    "slug": "tavily-mcp",
                    "availableTools": [
                        {
                            "name": "tavily-search",
                            "description": "Search the web using Tavily API",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "query": {
                                        "type": "string",
                                        "description": "Search query",
                                    }
                                },
                                "required": ["query"],
                            },
                            "outputSchema": {
                                "type": "object",
                                "properties": {
                                    "results": {
                                        "type": "array",
                                        "description": "Search results",
                                    }
                                },
                                "required": ["results"],
                            },
                        },
                        {
                            "name": "tavily-extract",
                            "description": "Extract content from URLs",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "urls": {
                                        "type": "array",
                                        "description": "URLs to extract",
                                    }
                                },
                                "required": ["urls"],
                            },
                            "outputSchema": {
                                "type": "object",
                                "properties": {"content": {"type": "string"}},
                            },
                        },
                    ],
                    "name": "tavily",
                    "description": "Tavily search and extraction tools",
                    "isEnabled": True,
                }
            ],
            "features": [],
            "guardrails": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate MCP resource with outputSchema
        mcp_resources = [
            r for r in config.resources if r.resource_type == AgentResourceType.MCP
        ]
        assert len(mcp_resources) == 1
        mcp_resource = mcp_resources[0]
        assert isinstance(mcp_resource, AgentMcpResourceConfig)
        assert mcp_resource.name == "tavily"
        assert mcp_resource.slug == "tavily-mcp"
        assert mcp_resource.description == "Tavily search and extraction tools"
        assert mcp_resource.is_enabled is True
        assert len(mcp_resource.available_tools) == 2

        # Validate first tool with outputSchema
        tool1 = mcp_resource.available_tools[0]
        assert tool1.name == "tavily-search"
        assert tool1.description == "Search the web using Tavily API"
        assert tool1.input_schema is not None
        assert tool1.output_schema is not None
        assert "results" in tool1.output_schema["properties"]
        assert tool1.output_schema["required"] == ["results"]

        # Validate second tool with outputSchema
        tool2 = mcp_resource.available_tools[1]
        assert tool2.name == "tavily-extract"
        assert tool2.output_schema is not None
        assert "content" in tool2.output_schema["properties"]

    def test_cached_tools_config_refresh_schema_default(self):
        """CachedToolsConfig defaults refresh_schema_before_call to True."""

        config = CachedToolsConfig()
        assert config.type == "cached"
        assert config.refresh_schema_before_call is True

    def test_cached_tools_config_refresh_schema_alias_roundtrip(self):
        """refresh_schema_before_call parses from and serializes to refreshSchemaBeforeCall."""

        config = TypeAdapter(CachedToolsConfig).validate_python(
            {"type": "cached", "refreshSchemaBeforeCall": False}
        )
        assert config.refresh_schema_before_call is False
        assert config.model_dump(by_alias=True)["refreshSchemaBeforeCall"] is False

    def test_mcp_resource_with_cached_tools_configuration(self):
        """AgentMcpResourceConfig parses a cached toolsConfiguration with the refresh flag."""

        json_data = {
            "$resourceType": "mcp",
            "folderPath": "solution_folder",
            "slug": "tavily-mcp",
            "name": "tavily",
            "description": "Tavily search tools",
            "isEnabled": True,
            "availableTools": [
                {
                    "name": "tavily-search",
                    "description": "Search the web",
                    "inputSchema": {"type": "object", "properties": {}},
                }
            ],
            "toolsConfiguration": {
                "discoveryMode": {
                    "type": "cached",
                    "refreshSchemaBeforeCall": False,
                }
            },
        }

        mcp_resource = TypeAdapter(AgentMcpResourceConfig).validate_python(json_data)
        assert mcp_resource.tools_configuration is not None
        discovery_mode = mcp_resource.tools_configuration.discovery_mode
        assert isinstance(discovery_mode, CachedToolsConfig)
        assert discovery_mode.refresh_schema_before_call is False

    @pytest.mark.parametrize(
        "recipient_type_int,value,expected_type",
        [
            (1, "user-123", AgentEscalationRecipientType.USER_ID),
            (2, "group-456", AgentEscalationRecipientType.GROUP_ID),
            (3, "user@example.com", AgentEscalationRecipientType.USER_EMAIL),
            (5, "Test Group", AgentEscalationRecipientType.GROUP_NAME),
        ],
    )
    def test_escalation_standard_recipient_type_normalization(
        self, recipient_type_int, value, expected_type
    ):
        """Test that escalation recipient types are normalized from integers to enum strings."""

        json_data = {
            "id": "test-recipient-normalization",
            "name": "Agent with Integer Recipient Types",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "escalation",
                    "escalationType": 0,
                    "channels": [
                        {
                            "name": "Test Channel",
                            "description": "Test escalation channel",
                            "type": "ActionCenter",
                            "inputSchema": {"type": "object", "properties": {}},
                            "outputSchema": {"type": "object", "properties": {}},
                            "properties": {
                                "appName": "TestApp",
                                "appVersion": 1,
                                "folderName": "TestFolder",
                                "resourceKey": "test-key",
                            },
                            "recipients": [
                                {"type": recipient_type_int, "value": value},
                            ],
                        }
                    ],
                    "name": "Test Escalation",
                    "description": "Test escalation with integer recipient types",
                }
            ],
            "messages": [{"role": "system", "content": "Test"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        escalation = config.resources[0]
        assert isinstance(escalation, AgentEscalationResourceConfig)
        assert len(escalation.channels) == 1

        channel = escalation.channels[0]
        assert len(channel.recipients) == 1

        assert isinstance(channel.recipients[0], StandardRecipient)

        # Verify integer types were normalized to enum strings
        assert channel.recipients[0].type == expected_type
        assert channel.recipients[0].value == value

    @pytest.mark.parametrize(
        "recipient_type_int,asset_name,folder_path,expected_type",
        [
            (4, "email_asset", "Shared", AgentEscalationRecipientType.ASSET_USER_EMAIL),
            (6, "group_asset", "Shared", AgentEscalationRecipientType.ASSET_GROUP_NAME),
        ],
    )
    def test_escalation_asset_recipient_type_normalization_from_int(
        self, recipient_type_int, asset_name, folder_path, expected_type
    ):
        """Test that escalation asset recipient types are normalized from integers to enum strings."""

        json_data = {
            "id": "test-asset-recipient",
            "name": "Agent with Asset Recipient",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "escalation",
                    "escalationType": 0,
                    "channels": [
                        {
                            "name": "Test Channel",
                            "description": "Test escalation channel",
                            "type": "ActionCenter",
                            "inputSchema": {"type": "object", "properties": {}},
                            "outputSchema": {"type": "object", "properties": {}},
                            "properties": {
                                "appName": "TestApp",
                                "appVersion": 1,
                                "folderName": "TestFolder",
                                "resourceKey": "test-key",
                            },
                            "recipients": [
                                {
                                    "type": recipient_type_int,
                                    "assetName": asset_name,
                                    "folderPath": folder_path,
                                }
                            ],
                        }
                    ],
                    "name": "Test Escalation",
                    "description": "Test escalation with asset recipient",
                }
            ],
            "messages": [{"role": "system", "content": "Test"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        escalation = config.resources[0]
        assert isinstance(escalation, AgentEscalationResourceConfig)

        channel = escalation.channels[0]

        recipient = channel.recipients[0]
        assert isinstance(recipient, AssetRecipient)

        # Verify integer types were normalized to enum strings
        assert recipient.type == expected_type
        assert recipient.asset_name == asset_name
        assert recipient.folder_path == folder_path

    @pytest.mark.parametrize(
        "recipient_type_int,value,expected_type",
        [
            (1, "user-123", AgentEscalationRecipientType.USER_ID),
            (2, "group-456", AgentEscalationRecipientType.GROUP_ID),
            (3, "user@example.com", AgentEscalationRecipientType.USER_EMAIL),
            (5, "Test Group", AgentEscalationRecipientType.GROUP_NAME),
        ],
    )
    def test_standard_recipient_discrimination(
        self, recipient_type_int, value, expected_type
    ):
        """Test that StandardRecipient is correctly discriminated."""

        json_data = {
            "id": "test-standard-recipient",
            "name": "Agent with Standard Recipients",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "escalation",
                    "escalationType": 0,
                    "channels": [
                        {
                            "name": "Test Channel",
                            "description": "Test",
                            "type": "ActionCenter",
                            "inputSchema": {"type": "object", "properties": {}},
                            "outputSchema": {"type": "object", "properties": {}},
                            "properties": {
                                "appName": "TestApp",
                                "appVersion": 1,
                                "folderName": "TestFolder",
                                "resourceKey": "test-key",
                            },
                            "recipients": [
                                {
                                    "type": recipient_type_int,
                                    "value": value,
                                }
                            ],
                        }
                    ],
                    "name": "Test Escalation",
                    "description": "Test",
                }
            ],
            "messages": [{"role": "system", "content": "Test"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        escalation = config.resources[0]
        assert isinstance(escalation, AgentEscalationResourceConfig)

        channel = escalation.channels[0]

        # All should be StandardRecipient instances
        assert isinstance(channel.recipients[0], StandardRecipient)
        assert channel.recipients[0].type == expected_type
        assert channel.recipients[0].value == value

    @pytest.mark.parametrize(
        "recipient_type_int,asset_name,folder_path,expected_type",
        [
            (4, "email_asset", "Shared", AgentEscalationRecipientType.ASSET_USER_EMAIL),
            (6, "group_asset", "Shared", AgentEscalationRecipientType.ASSET_GROUP_NAME),
        ],
    )
    def test_asset_recipient_discrimination(
        self, recipient_type_int, asset_name, folder_path, expected_type
    ):
        """Test that AssetRecipient is correctly discriminated."""

        json_data = {
            "id": "test-asset-recipient-discrimination",
            "name": "Agent with Asset Recipient",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "escalation",
                    "escalationType": 0,
                    "channels": [
                        {
                            "name": "Test Channel",
                            "description": "Test",
                            "type": "ActionCenter",
                            "inputSchema": {"type": "object", "properties": {}},
                            "outputSchema": {"type": "object", "properties": {}},
                            "properties": {
                                "appName": "TestApp",
                                "appVersion": 1,
                                "folderName": "TestFolder",
                                "resourceKey": "test-key",
                            },
                            "recipients": [
                                {
                                    "type": recipient_type_int,
                                    "assetName": asset_name,
                                    "folderPath": folder_path,
                                }
                            ],
                        }
                    ],
                    "name": "Test Escalation",
                    "description": "Test",
                }
            ],
            "messages": [{"role": "system", "content": "Test"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        escalation = config.resources[0]
        assert isinstance(escalation, AgentEscalationResourceConfig)

        channel = escalation.channels[0]

        recipient = channel.recipients[0]
        assert isinstance(recipient, AssetRecipient)

        # Should be AssetRecipient instance
        assert recipient.type == expected_type
        assert recipient.asset_name == asset_name
        assert recipient.folder_path == folder_path

    @pytest.mark.parametrize(
        "recipient_data,expected_type,recipient_class",
        [
            (
                {"type": 1, "value": "user-123"},
                AgentEscalationRecipientType.USER_ID,
                StandardRecipient,
            ),
            (
                {"type": 2, "value": "group-456"},
                AgentEscalationRecipientType.GROUP_ID,
                StandardRecipient,
            ),
            (
                {"type": 3, "value": "user@example.com"},
                AgentEscalationRecipientType.USER_EMAIL,
                StandardRecipient,
            ),
            (
                {"type": 4, "assetName": "EmailAsset", "folderPath": "Shared"},
                AgentEscalationRecipientType.ASSET_USER_EMAIL,
                AssetRecipient,
            ),
            (
                {"type": 5, "value": "User Test Group"},
                AgentEscalationRecipientType.GROUP_NAME,
                StandardRecipient,
            ),
            (
                {"type": 6, "assetName": "GroupAsset", "folderPath": "Shared"},
                AgentEscalationRecipientType.ASSET_GROUP_NAME,
                AssetRecipient,
            ),
        ],
    )
    def test_direct_recipient_instantiation(
        self, recipient_data, expected_type, recipient_class
    ):
        """Test direct recipient instantiation with integer types.

        Regression test for BeforeValidator on AgentEscalationRecipient working
        with direct instantiation, not just through AgentDefinition normalization.
        """
        recipient: StandardRecipient | AssetRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(recipient_data)

        assert isinstance(recipient, recipient_class)
        assert recipient.type == expected_type

    def test_agent_with_ixp_extraction_tool(self):
        """Test agent with IXP extraction tool resource"""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000005",
            "name": "Agent with IXP Extraction Tool",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "id": "43931770-a441-48f7-894d-0792bf45f6b9",
                    "name": "document_extraction",
                    "description": "Extract data from input files",
                    "location": "external",
                    "type": "ixp",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "attachment": {
                                "description": "file to extract the data from",
                                "$ref": "#/definitions/job-attachment",
                            }
                        },
                        "required": ["attachment"],
                        "definitions": {
                            "job-attachment": {
                                "type": "object",
                                "required": ["ID"],
                                "x-uipath-resource-kind": "JobAttachment",
                                "properties": {
                                    "ID": {
                                        "type": "string",
                                        "description": "Orchestrator attachment key",
                                    },
                                    "FullName": {
                                        "type": "string",
                                        "description": "File name",
                                    },
                                    "MimeType": {
                                        "type": "string",
                                        "description": 'The MIME type of the content, such as "application/json" or "image/png"',
                                    },
                                    "Metadata": {
                                        "type": "object",
                                        "description": "Dictionary<string, string> of metadata",
                                        "additionalProperties": {"type": "string"},
                                    },
                                },
                            }
                        },
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "settings": {},
                    "properties": {
                        "projectName": "extraction-project",
                        "versionTag": "latest",
                    },
                    "guardrail": {"policies": []},
                    "isEnabled": True,
                    "argumentProperties": {},
                }
            ],
            "features": [],
        }

        # Test deserialization
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate agent
        assert config.id == "aaaaaaaa-0000-0000-0000-000000000005"
        assert config.name == "Agent with IXP Extraction Tool"
        assert len(config.resources) == 1

        # Validate IXP extraction tool
        tool = config.resources[0]
        assert isinstance(tool, AgentIxpExtractionResourceConfig)
        assert tool.resource_type == AgentResourceType.TOOL
        assert tool.type == AgentToolType.IXP
        assert tool.name == "document_extraction"
        assert tool.description == "Extract data from input files"

        # Validate tool properties
        assert tool.properties.project_name == "extraction-project"
        assert tool.properties.version_tag == "latest"

        # Validate input schema with definitions
        assert tool.input_schema is not None
        assert tool.input_schema["type"] == "object"
        assert "properties" in tool.input_schema
        assert "attachment" in tool.input_schema["properties"]
        assert tool.input_schema["required"] == ["attachment"]
        assert "definitions" in tool.input_schema
        assert "job-attachment" in tool.input_schema["definitions"]

        # Validate job-attachment definition
        job_attachment_def = tool.input_schema["definitions"]["job-attachment"]
        assert job_attachment_def["type"] == "object"
        assert job_attachment_def["required"] == ["ID"]
        assert job_attachment_def["x-uipath-resource-kind"] == "JobAttachment"
        assert "ID" in job_attachment_def["properties"]
        assert "FullName" in job_attachment_def["properties"]
        assert "MimeType" in job_attachment_def["properties"]
        assert "Metadata" in job_attachment_def["properties"]

        # Validate output schema
        assert tool.output_schema is not None
        assert tool.output_schema["type"] == "object"
        assert tool.output_schema["properties"] == {}

        # Validate settings
        assert tool.settings is not None

    def test_agent_with_ixp_vs_escalation(self):
        """Test agent with IXP VS escalation resource"""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000006",
            "name": "Agent with IXP VS Escalation",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "escalation",
                    "id": "b445425d-302c-4f37-9236-c6d44ef25dea",
                    "name": "IxpEscalation",
                    "description": "IXP VS escalation channel",
                    "channels": [
                        {
                            "id": "640f5f8f-dc9c-4a2f-8c3b-493f93545adb",
                            "name": "Channel",
                            "description": "Channel description",
                            "inputSchema": {"type": "object", "properties": {}},
                            "inputSchemaDotnetTypeMapping": None,
                            "outputSchema": {"type": "object", "properties": {}},
                            "outputSchemaDotnetTypeMapping": None,
                            "outcomeMapping": None,
                            "recipients": [],
                            "type": "actionCenter",
                            "properties": {
                                "appName": None,
                                "appVersion": 1,
                                "folderName": None,
                                "resourceKey": None,
                                "isActionableMessageEnabled": False,
                                "actionableMessageMetaData": None,
                            },
                        }
                    ],
                    "isAgentMemoryEnabled": False,
                    "governanceProperties": {"isEscalatedAtRuntime": False},
                    "escalationType": 1,
                    "vsEscalationProperties": {
                        "ixpToolId": "some_tool_id",
                        "storageBucketName": "some_storage_bucket_name",
                        "storageBucketFolderPath": "solution_folder",
                    },
                    "properties": {},
                }
            ],
            "features": [],
        }

        # Test deserialization
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate agent
        assert config.id == "aaaaaaaa-0000-0000-0000-000000000006"
        assert config.name == "Agent with IXP VS Escalation"
        assert len(config.resources) == 1

        # Validate IXP VS escalation resource
        escalation = config.resources[0]
        assert isinstance(escalation, AgentIxpVsEscalationResourceConfig)
        assert escalation.resource_type == AgentResourceType.ESCALATION
        assert escalation.escalation_type == 1
        assert escalation.name == "IxpEscalation"
        assert escalation.description == "IXP VS escalation channel"
        assert escalation.is_agent_memory_enabled is False

        # Validate VS escalation properties
        assert escalation.vs_escalation_properties.ixp_tool_id == "some_tool_id"
        assert (
            escalation.vs_escalation_properties.storage_bucket_name
            == "some_storage_bucket_name"
        )
        assert (
            escalation.vs_escalation_properties.storage_bucket_folder_path
            == "solution_folder"
        )

        # Validate channels
        assert len(escalation.channels) == 1
        channel = escalation.channels[0]
        assert channel.name == "Channel"
        assert channel.description == "Channel description"
        assert channel.type == "actionCenter"
        assert len(channel.recipients) == 0

        # Validate channel properties
        assert isinstance(channel, AgentEscalationChannel)
        assert channel.properties.app_name is None
        assert channel.properties.app_version == 1
        assert channel.properties.folder_name is None
        assert channel.properties.resource_key is None

    def test_quick_form_channel_properties_derive_schema_id_from_body(self):
        """schema_id reads the schemaId nested inside the schema body."""

        props = AgentQuickFormChannelProperties.model_validate(
            {
                "schema": {
                    "schemaId": "e74ebb74-80ba-47b9-a370-532a1ba4c41e",
                    "fields": [],
                    "outcomes": [],
                },
            }
        )
        assert props.schema_id == "e74ebb74-80ba-47b9-a370-532a1ba4c41e"

    def test_quick_form_channel_properties_schema_id_none_when_absent(self):
        """schema_id is None when the schema body carries no schemaId."""

        props = AgentQuickFormChannelProperties.model_validate(
            {"schema": {"fields": [], "outcomes": []}}
        )
        assert props.schema_id is None

    def test_quick_form_channel_properties_require_schema(self):
        with pytest.raises(ValidationError):
            AgentQuickFormChannelProperties.model_validate(
                {"isActionableMessageEnabled": False}
            )

    def test_quick_form_channel_requires_schema(self):
        """A quick-form channel without a schema fails to parse."""
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationResourceConfig).validate_python(
                {
                    "$resourceType": "escalation",
                    "name": "Escalation",
                    "description": "",
                    "channels": [
                        {
                            "name": "c",
                            "description": "",
                            "inputSchema": {"type": "object", "properties": {}},
                            "type": "actionCenterQuickForm",
                            "recipients": [],
                            "properties": {"isActionableMessageEnabled": False},
                        }
                    ],
                    "isAgentMemoryEnabled": False,
                }
            )

    def test_unknown_escalation_channel_type_is_rejected(self):
        """An unrecognized channel type fails to parse; the runtime cannot handle it."""
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationResourceConfig).validate_python(
                {
                    "$resourceType": "escalation",
                    "name": "Escalation",
                    "description": "",
                    "channels": [
                        {
                            "name": "c",
                            "description": "",
                            "inputSchema": {"type": "object", "properties": {}},
                            "type": "someFutureChannel",
                            "recipients": [],
                            "properties": {},
                        }
                    ],
                    "isAgentMemoryEnabled": False,
                }
            )

    def test_task_title_text_builder_type(self):
        """Test TextBuilderTaskTitle with tokens."""
        from uipath.agent.models.agent import (
            TaskTitleType,
            TextBuilderTaskTitle,
            TextTokenType,
        )

        task_title = TextBuilderTaskTitle(
            type=TaskTitleType.TEXT_BUILDER,
            tokens=[
                TextToken(type=TextTokenType.SIMPLE_TEXT, raw_string="Approve "),
                TextToken(type=TextTokenType.VARIABLE, raw_string="requestType"),
            ],
        )

        assert task_title.type == TaskTitleType.TEXT_BUILDER
        assert len(task_title.tokens) == 2
        assert task_title.tokens[0].type == TextTokenType.SIMPLE_TEXT

    def test_task_title_dynamic_type(self):
        """Test DynamicTaskTitle with argument path."""
        from uipath.agent.models.agent import DynamicTaskTitle, TaskTitleType

        task_title = DynamicTaskTitle(
            type=TaskTitleType.DYNAMIC, argument_path="input.title"
        )

        assert task_title.type == TaskTitleType.DYNAMIC
        assert task_title.argument_path == "input.title"

    def test_escalation_channel_uses_task_title_v2_when_present(self):
        """Test that taskTitleV2 with TEXT_BUILDER is used when present."""

        channel_data = {
            "name": "test_channel",
            "type": "actionCenter",
            "description": "Test channel",
            "inputSchema": {"type": "object"},
            "outputSchema": {"type": "object"},
            "properties": {
                "appName": "TestApp",
                "appVersion": 1,
                "resourceKey": "test-key",
            },
            "recipients": [],
            "taskTitleV2": {
                "type": "textBuilder",
                "tokens": [{"type": "simpleText", "rawString": "Test Task"}],
            },
        }

        channel = AgentEscalationChannel(**channel_data)  # type: ignore[arg-type]

        assert isinstance(channel.task_title, dict) or hasattr(
            channel.task_title, "tokens"
        )

    def test_escalation_channel_uses_legacy_task_title(self):
        """Test that legacy taskTitle string is preserved."""

        channel_data = {
            "name": "test_channel",
            "type": "actionCenter",
            "description": "Test channel",
            "inputSchema": {"type": "object"},
            "outputSchema": {"type": "object"},
            "properties": {
                "appName": "TestApp",
                "appVersion": 1,
                "resourceKey": "test-key",
            },
            "recipients": [],
            "taskTitle": "Legacy Task Title",
        }

        channel = AgentEscalationChannel(**channel_data)  # type: ignore[arg-type]

        assert channel.task_title == "Legacy Task Title"

    def test_escalation_channel_defaults_to_escalation_task(self):
        """Test that taskTitle defaults to 'Escalation Task' when not provided."""

        channel_data = {
            "name": "test_channel",
            "type": "actionCenter",
            "description": "Test channel",
            "inputSchema": {"type": "object"},
            "outputSchema": {"type": "object"},
            "properties": {
                "appName": "TestApp",
                "appVersion": 1,
                "resourceKey": "test-key",
            },
            "recipients": [],
        }

        channel = AgentEscalationChannel(**channel_data)  # type: ignore[arg-type]

        assert channel.task_title == "Escalation Task"

    def test_case_insensitive_enums(self):
        """Test that enums with alternative casings are deserialized correctly."""

        json_data = {
            "version": "1.0.0",
            "id": "e0f589ff-469a-44b3-8c5f-085826d8fa55",
            "name": "Packaged Agent",
            "metadata": {"isConversational": False, "storageVersion": "22.0.0"},
            "messages": [
                {
                    "role": "System",
                    "content": "You are an agentic assistant.",
                    "contentTokens": [
                        {
                            "type": "SimpleText",
                            "rawString": "You are an agentic assistant.",
                        }
                    ],
                },
                {
                    "role": "User",
                    "content": "Use the provided tools. Execute {{task}} the number of {{times}}.",
                    "contentTokens": [
                        {
                            "type": "SimpleText",
                            "rawString": "Use the provided tools. Execute ",
                        },
                        {
                            "type": "Variable",
                            "rawString": "input.task",
                        },
                        {
                            "type": "SimpleText",
                            "rawString": " the number of ",
                        },
                        {
                            "type": "Variable",
                            "rawString": "input.times",
                        },
                        {
                            "type": "SimpleText",
                            "rawString": ".",
                        },
                    ],
                },
            ],
            "inputSchema": {
                "type": "object",
                "required": ["task"],
                "properties": {"task": {"type": "string"}, "times": {"type": "number"}},
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "task_summary": {
                        "type": "string",
                        "description": "describe the actions you have taken in a concise step by step summary",
                    }
                },
                "title": "Outputs",
                "required": ["task_summary"],
            },
            "settings": {
                "model": "gpt-5-2025-08-07",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
                "byomProperties": {
                    "connectionId": "test-byom-connection-id",
                    "connectorKey": "uipath-openai-openai",
                },
            },
            "resources": [
                {
                    "$resourceType": "Escalation",
                    "id": "be506447-2cf1-47e6-a124-2930e6f0f3d8",
                    "channels": [
                        {
                            "name": "Channel",
                            "description": "Channel description",
                            "type": "ActionCenter",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "AgentName": {"type": "string"},
                                    "Statement": {"type": "string"},
                                },
                                "required": ["AgentName", "Statement"],
                            },
                            "outputSchema": {
                                "type": "object",
                                "properties": {"Reason": {"type": "string"}},
                            },
                            "outcomeMapping": {
                                "Approve": "continue",
                                "Reject": "continue",
                            },
                            "properties": {
                                "appName": "AgentQuestionApp",
                                "appVersion": 1,
                                "folderName": "TestFolder/Complete Solution 30 Sept",
                                "resourceKey": "b2ecb40b-dcce-4f71-96ae-8fa895905ae2",
                                "isActionableMessageEnabled": True,
                                "actionableMessageMetaData": {
                                    "fieldSet": {
                                        "type": "fieldSet",
                                        "id": "3705cfbb-d1fb-4567-b1dd-036107c5c084",
                                        "fields": [
                                            {
                                                "id": "AgentName",
                                                "name": "AgentName",
                                                "type": "Fact",
                                                "placeHolderText": "",
                                            },
                                            {
                                                "id": "Statement",
                                                "name": "Statement",
                                                "type": "Fact",
                                                "placeHolderText": "",
                                            },
                                            {
                                                "id": "Reason",
                                                "name": "Reason",
                                                "type": "Input.Text",
                                                "placeHolderText": "",
                                            },
                                        ],
                                    },
                                    "actionSet": {
                                        "type": "actionSet",
                                        "id": "9ecd2de3-7ac3-47a6-836c-af1eaf67f9ca",
                                        "actions": [
                                            {
                                                "id": "Approve",
                                                "name": "Approve",
                                                "title": "Approve",
                                                "type": "Action.Http",
                                                "isPrimary": True,
                                            },
                                            {
                                                "id": "Reject",
                                                "name": "Reject",
                                                "title": "Reject",
                                                "type": "Action.Http",
                                                "isPrimary": True,
                                            },
                                        ],
                                    },
                                },
                            },
                            "recipients": [
                                {
                                    "value": "a26a9809-69ee-427a-9f05-ba00623fef80",
                                    "type": "userid",
                                }
                            ],
                            "taskTitle": "Test Task",
                            "taskTitleV2": {
                                "type": "TextBuilder",
                                "tokens": [
                                    {
                                        "type": "SimpleText",
                                        "rawString": "Test Task",
                                    }
                                ],
                            },
                            "priority": "Medium",
                            "labels": ["new", "stuff"],
                        }
                    ],
                    "isAgentMemoryEnabled": True,
                    "escalationType": 0,
                    "name": "Human in the Loop App",
                    "description": "an app for the agent to ask questions for the human",
                },
                {
                    "$resourceType": "Context",
                    "folderPath": "TestFolder",
                    "indexName": "MCP Documentation Index",
                    "settings": {
                        "threshold": 0,
                        "resultCount": 3,
                        "retrievalMode": "semantic",
                        "query": {
                            "description": "The query for the Semantic strategy.",
                            "variant": "dynamic",
                        },
                        "folderPathPrefix": {},
                        "fileExtension": {"value": "All"},
                    },
                    "name": "MCP Documentation Index",
                    "description": "",
                },
                {
                    "$resourceType": "Tool",
                    "type": "Api",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "To": {"type": "string", "title": "To"},
                            "Subject": {"type": "string", "title": "Subject"},
                        },
                        "required": ["To"],
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "argumentProperties": {
                        "To": {
                            "variant": "Static",
                            "isSensitive": False,
                            "value": "test@example.com",
                        },
                        "Subject": {
                            "variant": "TextBuilder",
                            "isSensitive": False,
                            "tokens": [{"type": "SimpleText", "rawString": "Hello"}],
                        },
                    },
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolPath": "/SendEmail",
                        "objectName": "SendEmail",
                        "toolDisplayName": "Send Email",
                        "toolDescription": "Sends an email message",
                        "method": "POST",
                        "bodyStructure": {
                            "contentType": "multipart",
                            "jsonBodySection": "body",
                        },
                        "connection": {
                            "id": "cccccccc-0000-0000-0000-000000000004",
                            "name": "Gmail Connection",
                            "elementInstanceId": 0,
                            "apiBaseUri": "",
                            "state": "enabled",
                            "isDefault": False,
                            "connector": {
                                "key": "uipath-google-gmail",
                                "name": "Gmail",
                                "enabled": True,
                            },
                            "folder": {"key": "bbbbbbbb-0000-0000-0000-000000000004"},
                            "solutionProperties": {
                                "resourceKey": "cccccccc-0000-0000-0000-000000000004"
                            },
                        },
                        "parameters": [
                            {
                                "name": "To",
                                "displayName": "To",
                                "type": "string",
                                "fieldLocation": "body",
                                "value": "{{prompt}}",
                                "fieldVariant": "Dynamic",
                                "sortOrder": 1,
                                "required": True,
                            },
                        ],
                    },
                    "name": "Send Email",
                    "description": "Send an email via Gmail",
                    "isEnabled": True,
                },
                {
                    "$resourceType": "Tool",
                    "type": "Internal",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolType": "Deep-Rag",
                        "settings": {
                            "contextType": "dataService",
                            "query": {"value": "test query", "variant": "static"},
                            "citationMode": {"value": "inline"},
                            "fileExtension": {"value": "PDF"},
                        },
                    },
                    "argumentProperties": {},
                    "name": "Deep RAG Tool",
                    "description": "Test deep rag tool",
                    "isEnabled": True,
                },
                {
                    "$resourceType": "Tool",
                    "type": "Internal",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolType": "batch-transform",
                        "settings": {
                            "contextType": "dataService",
                            "query": {"value": "batch query", "variant": "static"},
                            "fileExtension": {"value": "CSV"},
                            "outputColumns": [
                                {
                                    "name": "output1",
                                    "description": "Test output",
                                    "required": True,
                                }
                            ],
                            "webSearchGrounding": {"value": "enabled"},
                        },
                    },
                    "argumentProperties": {},
                    "name": "Batch Transform Tool",
                    "description": "Test batch transform tool",
                    "isEnabled": True,
                },
                {
                    "$resourceType": "Tool",
                    "type": "Internal",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                    },
                    "outputSchema": {"type": "object", "properties": {}},
                    "arguments": {},
                    "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                    "properties": {
                        "toolType": "Http-Request",
                    },
                    "argumentProperties": {},
                    "name": "HTTP Request Tool",
                    "description": "Test http request tool",
                    "isEnabled": True,
                },
            ],
            "guardrails": [
                {
                    "$guardrailType": "custom",
                    "id": "test-guardrail-1",
                    "name": "Test Custom Guardrail",
                    "description": "Test guardrail with various operators",
                    "selector": {"$selectorType": "universal"},
                    "rules": [
                        {
                            "$ruleType": "word",
                            "fieldSelector": {"$selectorType": "all"},
                            "operator": "DoesNotContain",
                            "value": "forbidden",
                        },
                        {
                            "$ruleType": "number",
                            "fieldSelector": {"$selectorType": "all"},
                            "operator": "GreaterThan",
                            "value": 10,
                        },
                        {
                            "$ruleType": "boolean",
                            "fieldSelector": {"$selectorType": "all"},
                            "operator": "Equals",
                            "value": True,
                        },
                    ],
                    "action": {
                        "$actionType": "Block",
                        "reason": "Guardrail triggered",
                    },
                },
                {
                    "$guardrailType": "custom",
                    "id": "test-guardrail-2",
                    "name": "Log Guardrail",
                    "description": "Test log action with severity",
                    "selector": {"$selectorType": "universal"},
                    "rules": [
                        {
                            "$ruleType": "word",
                            "fieldSelector": {"$selectorType": "all"},
                            "operator": "contains",
                            "value": "test",
                        }
                    ],
                    "action": {
                        "$actionType": "log",
                        "message": "Test log message",
                        "severityLevel": "Warning",
                    },
                },
            ],
            "features": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.messages[0].role == AgentMessageRole.SYSTEM
        assert config.messages[1].role == AgentMessageRole.USER

        escalation = config.resources[0]
        assert isinstance(escalation, AgentEscalationResourceConfig)
        assert escalation.resource_type == AgentResourceType.ESCALATION
        channel = escalation.channels[0]
        assert channel.recipients[0].type == AgentEscalationRecipientType.USER_ID
        assert isinstance(channel.task_title, TextBuilderTaskTitle)
        assert channel.task_title.type == TaskTitleType.TEXT_BUILDER
        assert channel.task_title.tokens[0].type == TextTokenType.SIMPLE_TEXT

        context = config.resources[1]
        assert isinstance(context, AgentContextResourceConfig)
        assert context.resource_type == AgentResourceType.CONTEXT
        assert context.settings is not None
        assert context.settings.retrieval_mode == AgentContextRetrievalMode.SEMANTIC
        assert context.settings.query is not None
        assert (
            context.settings.query.variant == AgentToolArgumentPropertiesVariant.DYNAMIC
        )

        api_tool = config.resources[2]
        assert isinstance(api_tool, AgentProcessToolResourceConfig)
        assert api_tool.type == AgentToolType.API
        assert (
            api_tool.argument_properties["To"].variant
            == AgentToolArgumentPropertiesVariant.STATIC
        )
        assert (
            api_tool.argument_properties["Subject"].variant
            == AgentToolArgumentPropertiesVariant.TEXT_BUILDER
        )

        deep_rag_tool = config.resources[3]
        assert isinstance(deep_rag_tool, AgentInternalToolResourceConfig)
        assert isinstance(deep_rag_tool.properties, AgentInternalDeepRagToolProperties)
        assert deep_rag_tool.properties.tool_type == AgentInternalToolType.DEEP_RAG
        assert (
            deep_rag_tool.properties.settings.citation_mode.value == CitationMode.INLINE
        )
        assert (
            deep_rag_tool.properties.settings.file_extension.value
            == DeepRagFileExtension.PDF
        )

        batch_tool = config.resources[4]
        assert isinstance(batch_tool, AgentInternalToolResourceConfig)
        assert isinstance(
            batch_tool.properties, AgentInternalBatchTransformToolProperties
        )
        assert (
            batch_tool.properties.settings.file_extension.value
            == BatchTransformFileExtension.CSV
        )

        assert (
            batch_tool.properties.settings.web_search_grounding.value
            == BatchTransformWebSearchGrounding.ENABLED
        )

        http_request_tool = config.resources[5]
        assert isinstance(http_request_tool, AgentInternalToolResourceConfig)
        assert isinstance(
            http_request_tool.properties, AgentInternalHttpRequestToolProperties
        )
        assert (
            http_request_tool.properties.tool_type == AgentInternalToolType.HTTP_REQUEST
        )

        assert config.guardrails is not None
        custom_guardrail = config.guardrails[0]
        assert isinstance(custom_guardrail, AgentCustomGuardrail)

        word_rule = custom_guardrail.rules[0]
        assert isinstance(word_rule, AgentWordRule)
        assert word_rule.operator == AgentWordOperator.DOES_NOT_CONTAIN

        number_rule = custom_guardrail.rules[1]
        assert isinstance(number_rule, AgentNumberRule)
        assert number_rule.operator == AgentNumberOperator.GREATER_THAN

        boolean_rule = custom_guardrail.rules[2]
        assert isinstance(boolean_rule, AgentBooleanRule)
        assert boolean_rule.operator == AgentBooleanOperator.EQUALS

        assert custom_guardrail.action.action_type == AgentGuardrailActionType.BLOCK

        log_guardrail = config.guardrails[1]
        assert isinstance(log_guardrail, AgentCustomGuardrail)
        log_action = log_guardrail.action
        assert isinstance(log_action, AgentGuardrailLogAction)
        assert log_action.severity_level == AgentGuardrailSeverityLevel.WARNING


class TestAgentDefinitionIsConversational:
    """Tests for AgentDefinition.is_conversational property."""

    def test_is_conversational_true_when_metadata_set(self):
        """Returns True when metadata.is_conversational is True."""
        json_data = {
            "id": "test-conversational",
            "name": "Conversational Agent",
            "version": "1.0.0",
            "metadata": {"isConversational": True, "storageVersion": "1.0.0"},
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0.7,
                "engine": "conversational-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [
                {"role": "system", "content": "You are a conversational agent."}
            ],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.is_conversational is True

    def test_is_conversational_false_when_metadata_set_false(self):
        """Returns False when metadata.is_conversational is False."""
        json_data = {
            "id": "test-non-conversational",
            "name": "Non-Conversational Agent",
            "version": "1.0.0",
            "metadata": {"isConversational": False, "storageVersion": "1.0.0"},
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0.7,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [{"role": "system", "content": "You are an agent."}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.is_conversational is False

    def test_is_conversational_false_when_no_metadata(self):
        """Returns False when agent has no metadata."""
        json_data = {
            "id": "test-no-metadata",
            "name": "Agent Without Metadata",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0.7,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [{"role": "system", "content": "You are an agent."}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.metadata is None
        assert config.is_conversational is False

    def test_is_conversational_false_by_default(self):
        """Default agent definition returns False."""
        # Minimal agent definition without conversational settings
        json_data = {
            "id": "test-default",
            "name": "Default Agent",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [{"role": "system", "content": "Default system prompt."}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.is_conversational is False


class TestAgentDefinitionIsCaseManager:
    """Tests for AgentDefinition.is_case_manager property."""

    def test_is_case_manager_true_when_variant_is_case_manager(self):
        """Returns True when metadata.variant is "caseManager"."""
        json_data = {
            "id": "test-case-manager",
            "name": "Case Manager Agent",
            "version": "1.0.0",
            "metadata": {
                "isConversational": False,
                "variant": "caseManager",
                "storageVersion": "1.0.0",
            },
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [
                {"role": "system", "content": "You are a case manager agent."}
            ],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.is_case_manager is True

    def test_conversational_case_manager_variant_is_accepted(self):
        """An agent definition carrying the conversational variant parses."""
        json_data = {
            "id": "test-conversational-case-manager",
            "name": "Case Manager Conversational Agent",
            "version": "1.0.0",
            "metadata": {
                "isConversational": True,
                "variant": "conversationalCaseManager",
                "storageVersion": "1.0.0",
            },
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0,
                "engine": "conversational-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [
                {"role": "system", "content": "You answer questions about a case."}
            ],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.metadata is not None
        assert config.metadata.variant is AgentVariant.CONVERSATIONAL_CASE_MANAGER

    def test_is_case_manager_false_when_variant_is_none(self):
        """Returns False when metadata.variant is None."""
        json_data = {
            "id": "test-non-case-manager",
            "name": "Regular Agent",
            "version": "1.0.0",
            "metadata": {
                "isConversational": False,
                "variant": None,
                "storageVersion": "1.0.0",
            },
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [{"role": "system", "content": "You are an agent."}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.is_case_manager is False

    def test_is_case_manager_false_when_variant_not_in_metadata(self):
        """Returns False when variant is not present in metadata."""
        json_data = {
            "id": "test-no-variant-field",
            "name": "Agent Without Variant Field",
            "version": "1.0.0",
            "metadata": {"isConversational": False, "storageVersion": "1.0.0"},
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [{"role": "system", "content": "You are an agent."}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.is_case_manager is False

    def test_is_case_manager_false_when_no_metadata(self):
        """Returns False when agent has no metadata."""
        json_data = {
            "id": "test-no-metadata",
            "name": "Agent Without Metadata",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [],
            "messages": [{"role": "system", "content": "You are an agent."}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.is_case_manager is False


class TestAgentBuilderConfigResources:
    """Tests for AgentDefinition resource configuration parsing."""

    def _agent_dict_with_resources(self, resources: list[Any]) -> dict[str, Any]:
        """Helper method that returns an agent dict with default fields and provided resources."""
        return {
            "version": "1.0.0",
            "id": "test-agent-id",
            "name": "Test Agent",
            "metadata": {"isConversational": False, "storageVersion": "22.0.0"},
            "messages": [
                {
                    "role": "System",
                    "content": "You are a test agent.",
                }
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "settings": {
                "model": "gpt-4o",
                "maxTokens": 4096,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "resources": resources,
        }

    def test_escalation_with_static_group_name_recipient_type(self):
        """Test that escalation with StaticGroupName recipientType is parsed correctly."""
        resources = [
            {
                "$resourceType": "escalation",
                "id": "escalation-1",
                "channels": [
                    {
                        "name": "Test Channel",
                        "description": "Test channel description",
                        "type": "ActionCenter",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"field": {"type": "string"}},
                        },
                        "outputSchema": {"type": "object", "properties": {}},
                        "outcomeMapping": {"Approve": "continue"},
                        "properties": {
                            "appName": "TestApp",
                            "appVersion": 1,
                            "folderName": "TestFolder",
                            "resourceKey": "test-key",
                        },
                        "recipients": [
                            {
                                "value": "TestGroup",
                                "type": "staticgroupname",
                            }
                        ],
                        "taskTitle": "Test Task",
                        "priority": "Medium",
                    }
                ],
                "isAgentMemoryEnabled": False,
                "escalationType": 0,
                "name": "Test Escalation",
                "description": "Test escalation",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        escalation_resource = config.resources[0]
        assert isinstance(escalation_resource, AgentEscalationResourceConfig)
        recipient = escalation_resource.channels[0].recipients[0]
        assert isinstance(recipient, StandardRecipient)
        assert recipient.type == AgentEscalationRecipientType.GROUP_NAME
        assert recipient.value == "TestGroup"

    def test_escalation_with_lowercase_userid_recipient_type(self):
        """Test that escalation with lowercase userid recipientType is parsed correctly."""
        resources = [
            {
                "$resourceType": "escalation",
                "id": "escalation-2",
                "channels": [
                    {
                        "name": "Test Channel",
                        "description": "Test channel description",
                        "type": "ActionCenter",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"field": {"type": "string"}},
                        },
                        "outputSchema": {"type": "object", "properties": {}},
                        "outcomeMapping": {"Approve": "continue"},
                        "properties": {
                            "appName": "TestApp",
                            "appVersion": 1,
                            "folderName": "TestFolder",
                            "resourceKey": "test-key",
                        },
                        "recipients": [
                            {
                                "value": "user-123",
                                "type": "userid",
                            }
                        ],
                        "taskTitle": "Test Task",
                        "priority": "Medium",
                    }
                ],
                "isAgentMemoryEnabled": False,
                "escalationType": 0,
                "name": "Test Escalation",
                "description": "Test escalation",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        escalation_resource = config.resources[0]
        assert isinstance(escalation_resource, AgentEscalationResourceConfig)
        recipient = escalation_resource.channels[0].recipients[0]
        assert isinstance(recipient, StandardRecipient)
        assert recipient.type == AgentEscalationRecipientType.USER_ID
        assert recipient.value == "user-123"

    def test_process_tool_missing_output_schema(self):
        """Test that process tool without outputSchema is parsed correctly."""
        resources = [
            {
                "$resourceType": "tool",
                "type": "ProcessOrchestration",
                "id": "process-tool-1",
                "inputSchema": {
                    "type": "object",
                    "properties": {"input": {"type": "string"}},
                },
                "arguments": {},
                "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                "properties": {
                    "processName": "TestProcess",
                    "folderPath": "TestFolder",
                },
                "name": "Test Process",
                "description": "Test process tool",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentProcessToolResourceConfig)
        assert tool_resource.output_schema == {"type": "object", "properties": {}}

    def test_flow_tool_type_enum_value(self):
        """AgentToolType.FLOW exists with the wire value 'Flow' and is case-insensitive."""
        assert AgentToolType.FLOW.value == "Flow"
        assert AgentToolType("flow") is AgentToolType.FLOW
        assert AgentToolType("FLOW") is AgentToolType.FLOW

    def test_flow_tool_resource_deserialization(self):
        """A resource with type='Flow' is parsed as AgentProcessToolResourceConfig."""
        resources = [
            {
                "$resourceType": "tool",
                "type": "Flow",
                "id": "flow-tool-1",
                "inputSchema": {
                    "type": "object",
                    "properties": {"input": {"type": "string"}},
                },
                "outputSchema": {"type": "object", "properties": {}},
                "arguments": {},
                "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                "properties": {
                    "processName": "MyFlow",
                    "folderPath": "/Shared/Flows",
                },
                "name": "Flow Tool",
                "description": "Test Flow tool",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentProcessToolResourceConfig)
        assert tool_resource.type == AgentToolType.FLOW
        assert tool_resource.properties.process_name == "MyFlow"
        assert tool_resource.properties.folder_path == "/Shared/Flows"

    def test_flow_tool_resource_case_insensitive(self):
        """A resource with lowercase type='flow' also deserializes via CaseInsensitiveEnum."""
        resources = [
            {
                "$resourceType": "tool",
                "type": "flow",
                "id": "flow-tool-2",
                "inputSchema": {"type": "object", "properties": {}},
                "outputSchema": {"type": "object", "properties": {}},
                "arguments": {},
                "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                "properties": {
                    "processName": "MyFlow",
                    "folderPath": "/Shared/Flows",
                },
                "name": "Flow Tool",
                "description": "Test Flow tool",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentProcessToolResourceConfig)
        assert tool_resource.type == AgentToolType.FLOW

    def test_function_tool_type_enum_value(self):
        """AgentToolType.FUNCTION exists with the wire value 'Function' and is case-insensitive."""
        assert AgentToolType.FUNCTION.value == "Function"
        assert AgentToolType("function") is AgentToolType.FUNCTION
        assert AgentToolType("FUNCTION") is AgentToolType.FUNCTION

    def test_function_tool_resource_deserialization(self):
        """A resource with type='Function' is parsed as AgentProcessToolResourceConfig."""
        resources = [
            {
                "$resourceType": "tool",
                "type": "Function",
                "id": "function-tool-1",
                "inputSchema": {
                    "type": "object",
                    "properties": {"input": {"type": "string"}},
                },
                "outputSchema": {"type": "object", "properties": {}},
                "arguments": {},
                "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                "properties": {
                    "processName": "MyFunction",
                    "folderPath": "/Shared/Functions",
                },
                "name": "Function Tool",
                "description": "Test Function tool",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentProcessToolResourceConfig)
        assert tool_resource.type == AgentToolType.FUNCTION
        assert tool_resource.properties.process_name == "MyFunction"
        assert tool_resource.properties.folder_path == "/Shared/Functions"

    def test_function_tool_resource_case_insensitive(self):
        """A resource with lowercase type='function' also deserializes via CaseInsensitiveEnum."""
        resources = [
            {
                "$resourceType": "tool",
                "type": "function",
                "id": "function-tool-2",
                "inputSchema": {"type": "object", "properties": {}},
                "outputSchema": {"type": "object", "properties": {}},
                "arguments": {},
                "settings": {"timeout": 0, "maxAttempts": 0, "retryDelay": 0},
                "properties": {
                    "processName": "MyFunction",
                    "folderPath": "/Shared/Functions",
                },
                "name": "Function Tool",
                "description": "Test Function tool",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool_resource = config.resources[0]
        assert isinstance(tool_resource, AgentProcessToolResourceConfig)
        assert tool_resource.type == AgentToolType.FUNCTION

    def test_escalation_missing_escalation_type_defaults_to_zero(self):
        """Test that missing escalationType defaults to 0."""
        resources = [
            {
                "$resourceType": "escalation",
                "id": "escalation-3",
                "channels": [
                    {
                        "name": "Test Channel",
                        "description": "Test channel description",
                        "type": "ActionCenter",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"field": {"type": "string"}},
                        },
                        "outputSchema": {"type": "object", "properties": {}},
                        "outcomeMapping": {"Approve": "continue"},
                        "properties": {
                            "appName": "TestApp",
                            "appVersion": 1,
                            "folderName": "TestFolder",
                            "resourceKey": "test-key",
                        },
                        "recipients": [
                            {
                                "value": "user-123",
                                "type": "UserId",
                            }
                        ],
                        "taskTitle": "Test Task",
                        "priority": "Medium",
                    }
                ],
                "isAgentMemoryEnabled": False,
                "name": "Test Escalation",
                "description": "Test escalation",
            }
        ]

        json_data = self._agent_dict_with_resources(resources)
        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        escalation_resource = config.resources[0]
        assert isinstance(escalation_resource, AgentEscalationResourceConfig)
        assert escalation_resource.escalation_type == 0


class TestDataFabricContextConfig:
    """Tests for Data Fabric context resource configuration."""

    def test_datafabric_context_config_parses(self):
        """Test v48 format with contextType and entitySet."""
        config = {
            "$resourceType": "context",
            "name": "TestDataFabric",
            "description": "",
            "contextType": "datafabricentityset",
            "entitySet": [
                {
                    "id": "abc-123",
                    "name": "Customers",
                    "folderId": "folder-1",
                    "description": "Customer records",
                },
                {
                    "id": "def-456",
                    "referenceKey": "orders-ref",
                    "name": "Orders",
                    "folderId": "folder-2",
                    "description": None,
                },
            ],
        }

        parsed = AgentContextResourceConfig.model_validate(config)

        assert parsed.context_type == AgentContextType.DATA_FABRIC_ENTITY_SET
        assert parsed.folder_path is None
        assert parsed.index_name is None
        assert parsed.settings is None
        assert parsed.entity_set is not None
        assert len(parsed.entity_set) == 2
        assert parsed.entity_set[0].id == "abc-123"
        assert parsed.entity_set[0].name == "Customers"
        assert parsed.entity_set[0].folder_key == "folder-1"
        assert parsed.entity_set[0].description == "Customer records"
        assert parsed.entity_set[0].entity_key is None
        assert parsed.entity_set[1].entity_key == "orders-ref"
        assert parsed.entity_set[1].description is None

    def test_ontology_context_parses(self):
        """The ontology context (datafabricontology) holds an ontologySet array."""
        config = {
            "$resourceType": "context",
            "name": "Ontologies",
            "description": "",
            "contextType": "datafabricontology",
            "ontologySet": [
                {"name": "library", "folderId": "f1"},
                {"name": "finance", "folderId": "f2"},
            ],
        }

        parsed = AgentContextResourceConfig.model_validate(config)

        assert parsed.is_datafabric_ontology
        assert not parsed.is_datafabric
        assert parsed.ontology_set is not None
        assert len(parsed.ontology_set) == 2
        assert parsed.ontology_set[0].name == "library"
        assert parsed.ontology_set[0].folder_key == "f1"
        assert parsed.ontology_set[1].name == "finance"

    def test_ontology_item_keeps_the_agreed_operations(self):
        """The operations list survives a round trip, and an unknown kind is left out."""
        item = {
            "name": "cases",
            "folderId": "f1",
            "operations": [{"name": "holdCase", "kind": "WRITE"}],
        }
        config = {
            "$resourceType": "context",
            "name": "Cases",
            "description": "",
            "contextType": "datafabricontology",
            "ontologySet": [item],
        }

        parsed = AgentContextResourceConfig.model_validate(config)
        dumped = parsed.model_dump(by_alias=True)

        assert dumped["ontologySet"][0]["operations"] == item["operations"]

        item["operations"] = [
            {"name": "holdCase", "kind": "write"},
            {"name": "newer", "kind": "ACTION"},
        ]
        parsed = AgentContextResourceConfig.model_validate(config)

        assert parsed.ontology_set is not None
        operations = parsed.ontology_set[0].operations or []
        assert [(o.name, o.kind) for o in operations] == [("holdCase", "WRITE")]

        item["operations"] = [{"name": "newer", "kind": "ACTION"}]
        parsed = AgentContextResourceConfig.model_validate(config)

        assert parsed.ontology_set is not None
        assert parsed.ontology_set[0].operations == []

    def test_ontology_item_requires_folder_id(self):
        """folderId is required on each ontology item."""
        config = {
            "$resourceType": "context",
            "name": "Ontologies",
            "description": "",
            "contextType": "datafabricontology",
            "ontologySet": [{"name": "library"}],  # missing folderId
        }

        with pytest.raises(ValidationError):
            AgentContextResourceConfig.model_validate(config)

    def test_ontology_context_dumps_by_alias(self):
        """The ontology context round-trips back to aliased JSON keys."""
        parsed = AgentContextResourceConfig.model_validate(
            {
                "$resourceType": "context",
                "name": "Ontologies",
                "description": "",
                "contextType": "datafabricontology",
                "ontologySet": [{"name": "library", "folderId": "f1"}],
            }
        )
        dumped = parsed.model_dump(by_alias=True, exclude_none=True)

        assert dumped["contextType"] == "datafabricontology"
        assert dumped["ontologySet"][0]["name"] == "library"
        assert dumped["ontologySet"][0]["folderId"] == "f1"

    def test_entity_context_has_no_ontology_set(self):
        """A plain entity context has no ontologySet and is not an ontology context."""
        config = {
            "$resourceType": "context",
            "name": "TestDataFabric",
            "description": "",
            "contextType": "datafabricentityset",
            "entitySet": [{"id": "e1", "name": "Customers", "folderId": "f1"}],
        }

        parsed = AgentContextResourceConfig.model_validate(config)

        assert parsed.is_datafabric
        assert not parsed.is_datafabric_ontology
        assert parsed.ontology_set is None

    def test_ontology_context_survives_full_definition_normalization(self):
        """Regression: the datafabricontology context (with its ontologySet)
        survives the full AgentDefinition normalizer and sits beside the entity
        context, so the runtime can gather its ontologies to ground the DF query.
        """
        json_data = {
            "id": "test-ontology-def",
            "name": "Agent with ontology context",
            "version": "1.0.0",
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v1",
            },
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "resources": [
                {
                    "$resourceType": "context",
                    "contextType": "datafabricentityset",
                    "name": "Entities",
                    "description": "DF context",
                    "entitySet": [
                        {"id": "e1", "name": "LibraryLoan", "folderId": "f1"}
                    ],
                },
                {
                    "$resourceType": "context",
                    "contextType": "datafabricontology",
                    "name": "Ontologies",
                    "description": "",
                    "ontologySet": [{"name": "library", "folderId": "f1"}],
                },
            ],
            "messages": [{"role": "system", "content": "Test system message"}],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        ontology_ctxs = [
            r
            for r in config.resources
            if isinstance(r, AgentContextResourceConfig) and r.is_datafabric_ontology
        ]
        assert len(ontology_ctxs) == 1
        assert ontology_ctxs[0].ontology_set is not None
        assert ontology_ctxs[0].ontology_set[0].name == "library"
        assert ontology_ctxs[0].ontology_set[0].folder_key == "f1"

    def test_is_datafabric(self):
        """Test is_datafabric property with datafabricentityset contextType."""
        config = {
            "$resourceType": "context",
            "name": "Test",
            "description": "",
            "contextType": "datafabricentityset",
            "entitySet": [
                {"id": "abc-123", "name": "E", "folderId": "", "description": None}
            ],
        }
        parsed = AgentContextResourceConfig.model_validate(config)
        assert parsed.is_datafabric is True

    def test_is_datafabric_false_for_semantic(self):
        """Test is_datafabric is False for Semantic contexts."""
        config = {
            "$resourceType": "context",
            "name": "Test",
            "description": "",
            "folderPath": "Shared",
            "indexName": "my-index",
            "settings": {"retrievalMode": "Semantic", "resultCount": 5},
        }
        parsed = AgentContextResourceConfig.model_validate(config)
        assert parsed.is_datafabric is False

    def test_datafabric_entity_identifiers(self):
        """Test entity identifiers extracted from entitySet."""
        config = {
            "$resourceType": "context",
            "name": "Test",
            "description": "",
            "contextType": "datafabricentityset",
            "entitySet": [
                {"id": "id-1", "name": "E1", "folderId": "", "description": None},
                {"id": "id-2", "name": "E2", "folderId": "", "description": None},
            ],
        }
        parsed = AgentContextResourceConfig.model_validate(config)
        assert parsed.datafabric_entity_identifiers == ["id-1", "id-2"]

    def test_datafabric_entity_identifiers_empty(self):
        """Test empty entity identifiers when no entitySet provided."""
        config = {
            "$resourceType": "context",
            "name": "Test",
            "description": "",
            "contextType": "datafabricentityset",
        }
        parsed = AgentContextResourceConfig.model_validate(config)
        assert parsed.datafabric_entity_identifiers == []

    def test_a2a_resource(self):
        """Test that AgentDefinition can load A2A resources."""

        json_data = {
            "version": "1.0.0",
            "id": "test-a2a-resource",
            "name": "Agent with A2A Resource",
            "metadata": {"isConversational": False, "storageVersion": "36.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."}
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "a2a",
                    "id": "755e2f7d-5a3d-47f3-8e9d-7ff0bf226357",
                    "name": "Philosopher Agent",
                    "slug": "philosopher-agent",
                    "description": "A philosophical agent that answers questions with wisdom and philosopher quotes",
                    "folderPath": "shared",
                    "cachedAgentCard": {
                        "name": "Philosopher Agent",
                        "description": "Philosopher Agent assistant",
                        "url": "https://philosopher-agent.example.com/a2a/5045dca3",
                        "supportedInterfaces": [
                            {
                                "url": "https://philosopher-agent.example.com/a2a/5045dca3",
                                "protocolBinding": "jsonrpc",
                                "protocolVersion": "1.0",
                            }
                        ],
                        "capabilities": {
                            "streaming": True,
                            "pushNotifications": False,
                            "stateTransitionHistory": False,
                        },
                        "defaultInputModes": [
                            "application/json",
                            "text/plain",
                        ],
                        "defaultOutputModes": [
                            "application/json",
                            "text/plain",
                        ],
                        "skills": [
                            {
                                "id": "5045dca3-main",
                                "name": "Philosopher Agent Capabilities",
                                "description": "Philosopher Agent assistant",
                                "tags": ["assistant", "langgraph"],
                                "examples": [],
                                "inputModes": [
                                    "application/json",
                                    "text/plain",
                                ],
                                "outputModes": [
                                    "application/json",
                                    "text/plain",
                                ],
                                "metadata": {
                                    "inputSchema": {
                                        "required": ["messages"],
                                        "properties": ["messages"],
                                        "supportsA2A": True,
                                    }
                                },
                            }
                        ],
                        "version": "0.7.70",
                    },
                }
            ],
            "features": [],
            "guardrails": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        # Validate A2A resource
        a2a_resources = [
            r for r in config.resources if r.resource_type == AgentResourceType.A2A
        ]
        assert len(a2a_resources) == 1
        a2a_resource = a2a_resources[0]
        assert isinstance(a2a_resource, AgentA2aResourceConfig)
        assert a2a_resource.name == "Philosopher Agent"
        assert a2a_resource.slug == "philosopher-agent"
        assert (
            a2a_resource.description
            == "A philosophical agent that answers questions with wisdom and philosopher quotes"
        )
        assert a2a_resource.id == "755e2f7d-5a3d-47f3-8e9d-7ff0bf226357"
        assert a2a_resource.folder_path == "shared"

        # Validate cached agent card is a plain dict
        card = a2a_resource.cached_agent_card
        assert isinstance(card, dict)
        assert card["name"] == "Philosopher Agent"
        assert card["url"] == "https://philosopher-agent.example.com/a2a/5045dca3"
        assert card["version"] == "0.7.70"
        assert len(card["supportedInterfaces"]) == 1
        assert card["supportedInterfaces"][0]["protocolBinding"] == "jsonrpc"
        assert card["capabilities"]["streaming"] is True
        assert len(card["skills"]) == 1
        assert card["skills"][0]["name"] == "Philosopher Agent Capabilities"

    def test_a2a_resource_without_cached_card(self):
        """Test A2A resource with no cachedAgentCard."""

        json_data = {
            "version": "1.0.0",
            "id": "test-a2a-no-card",
            "name": "Agent with minimal A2A",
            "metadata": {"isConversational": False, "storageVersion": "36.0.0"},
            "messages": [{"role": "System", "content": "You are an assistant."}],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "a2a",
                    "id": "abc-123",
                    "name": "Minimal A2A Agent",
                    "slug": "minimal-a2a",
                    "description": "A minimal A2A agent",
                    "folderPath": "shared",
                }
            ],
            "features": [],
            "guardrails": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        a2a_resources = [
            r for r in config.resources if r.resource_type == AgentResourceType.A2A
        ]
        assert len(a2a_resources) == 1
        a2a_resource = a2a_resources[0]
        assert isinstance(a2a_resource, AgentA2aResourceConfig)
        assert a2a_resource.name == "Minimal A2A Agent"
        assert a2a_resource.slug == "minimal-a2a"
        assert a2a_resource.folder_path == "shared"
        assert a2a_resource.cached_agent_card is None

    def test_a2a_resource_case_insensitive(self):
        """Test that A2A resource type is parsed case-insensitively."""

        json_data = {
            "version": "1.0.0",
            "id": "test-a2a-case",
            "name": "Agent A2A case test",
            "metadata": {"isConversational": False, "storageVersion": "36.0.0"},
            "messages": [{"role": "System", "content": "You are an assistant."}],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "properties": {}},
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "A2A",
                    "id": "case-test-id",
                    "name": "Case Test Agent",
                    "slug": "case-test",
                    "description": "Testing case insensitive parsing",
                    "folderPath": "shared",
                }
            ],
            "features": [],
            "guardrails": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        a2a_resources = [
            r for r in config.resources if r.resource_type == AgentResourceType.A2A
        ]
        assert len(a2a_resources) == 1
        assert isinstance(a2a_resources[0], AgentA2aResourceConfig)


class TestArgumentRecipientDeserialization:
    def test_argument_email_recipient_by_type_int(self):
        payload = {"type": 7, "argumentName": "assigneeEmail"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, ArgumentEmailRecipient)
        assert recipient.argument_path == "assigneeEmail"
        assert recipient.type == AgentEscalationRecipientType.ARGUMENT_EMAIL

    def test_argument_group_name_recipient_by_type_int(self):
        payload = {"type": 8, "argumentName": "assigneeGroup"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, ArgumentGroupNameRecipient)
        assert recipient.argument_path == "assigneeGroup"
        assert recipient.type == AgentEscalationRecipientType.ARGUMENT_GROUP_NAME

    def test_argument_email_recipient_by_type_string(self):
        payload = {"type": "ArgumentEmail", "argumentName": "emailArg"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, ArgumentEmailRecipient)
        assert recipient.argument_path == "emailArg"

    def test_argument_group_name_recipient_by_type_string(self):
        payload = {"type": "ArgumentGroupName", "argumentName": "groupArg"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, ArgumentGroupNameRecipient)
        assert recipient.argument_path == "groupArg"

    def test_argument_email_recipient_missing_argument_name_raises(self):
        payload = {"type": 7}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_argument_group_name_recipient_missing_argument_name_raises(self):
        payload = {"type": 8}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_agent_with_client_side_tool(self):
        """Test agent with ClientSide tool resource."""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000010",
            "name": "Agent with ClientSide Tool",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "id": "cst-0001-0000-0000-000000000001",
                    "name": "browser_navigate",
                    "description": "Navigate to a URL in the browser",
                    "location": "external",
                    "type": "ClientSide",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "url": {
                                "type": "string",
                                "description": "The URL to navigate to",
                            }
                        },
                        "required": ["url"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "content": {"type": "string"},
                        },
                    },
                    "arguments": {"timeout": 30},
                    "properties": {},
                    "isEnabled": True,
                }
            ],
            "features": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        assert config.name == "Agent with ClientSide Tool"
        assert len(config.resources) == 1

        tool = config.resources[0]
        assert isinstance(tool, AgentClientSideToolResourceConfig)
        assert tool.resource_type == AgentResourceType.TOOL
        assert tool.type == AgentToolType.CLIENT_SIDE
        assert tool.name == "browser_navigate"
        assert tool.description == "Navigate to a URL in the browser"

        # Validate input schema
        assert tool.input_schema["type"] == "object"
        assert "url" in tool.input_schema["properties"]
        assert tool.input_schema["required"] == ["url"]

        # Validate outputSchema alias deserializes to output_schema
        assert tool.output_schema is not None
        assert tool.output_schema["type"] == "object"
        assert "title" in tool.output_schema["properties"]
        assert "content" in tool.output_schema["properties"]

        # Validate arguments
        assert tool.arguments == {"timeout": 30}

    def test_agent_with_client_side_tool_lowercase_type(self):
        """Test that _normalize_resources handles lowercase 'clientside' type."""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000011",
            "name": "Agent with clientside Tool",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "id": "cst-0002-0000-0000-000000000001",
                    "name": "clipboard_copy",
                    "description": "Copy text to clipboard",
                    "location": "external",
                    "type": "clientside",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                        },
                    },
                    "properties": {},
                    "isEnabled": True,
                }
            ],
            "features": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool = config.resources[0]
        assert isinstance(tool, AgentClientSideToolResourceConfig)
        assert tool.type == AgentToolType.CLIENT_SIDE
        assert tool.name == "clipboard_copy"

        # output_schema and arguments should default
        assert tool.output_schema is None
        assert tool.arguments == {}

    def test_agent_with_client_side_tool_output_schema_alias(self):
        """Test that the outputSchema alias correctly maps to output_schema."""

        json_data = {
            "version": "1.0.0",
            "id": "aaaaaaaa-0000-0000-0000-000000000012",
            "name": "Agent with ClientSide outputSchema alias",
            "metadata": {"isConversational": False, "storageVersion": "26.0.0"},
            "messages": [
                {"role": "System", "content": "You are an agentic assistant."},
            ],
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
            },
            "settings": {
                "model": "gpt-4o-2024-11-20",
                "maxTokens": 16384,
                "temperature": 0,
                "engine": "basic-v2",
            },
            "resources": [
                {
                    "$resourceType": "tool",
                    "id": "cst-0003-0000-0000-000000000001",
                    "name": "screen_capture",
                    "description": "Capture a screenshot",
                    "location": "external",
                    "type": "ClientSide",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "region": {"type": "string"},
                        },
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {
                            "imageBase64": {
                                "type": "string",
                                "description": "Base64-encoded image",
                            }
                        },
                        "required": ["imageBase64"],
                    },
                    "properties": {},
                    "isEnabled": True,
                }
            ],
            "features": [],
        }

        config: AgentDefinition = TypeAdapter(AgentDefinition).validate_python(
            json_data
        )

        tool = config.resources[0]
        assert isinstance(tool, AgentClientSideToolResourceConfig)

        # Access via Python attribute name (snake_case)
        assert tool.output_schema is not None
        assert tool.output_schema["type"] == "object"
        assert "imageBase64" in tool.output_schema["properties"]
        assert tool.output_schema["required"] == ["imageBase64"]


class TestCustomAssignmentRecipientDeserialization:
    def test_workload_recipient_by_type_int(self):
        payload = {"type": 9, "value": "group-1", "displayName": "Support Team"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, WorkloadRecipient)
        assert recipient.value == "group-1"
        assert recipient.display_name == "Support Team"
        assert recipient.type == AgentEscalationRecipientType.WORKLOAD

    def test_workload_recipient_by_type_string(self):
        payload = {
            "type": "Workload",
            "value": "group-1",
            "displayName": "Support Team",
        }
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, WorkloadRecipient)
        assert recipient.value == "group-1"
        assert recipient.display_name == "Support Team"

    def test_round_robin_recipient_by_type_int(self):
        payload = {"type": 10, "value": "group-1", "displayName": "Support Team"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, RoundRobinRecipient)
        assert recipient.value == "group-1"
        assert recipient.display_name == "Support Team"
        assert recipient.type == AgentEscalationRecipientType.ROUND_ROBIN

    def test_round_robin_recipient_by_type_string(self):
        payload = {
            "type": "RoundRobin",
            "value": "group-1",
            "displayName": "Support Team",
        }
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, RoundRobinRecipient)

    def test_custom_assignees_recipient_by_type_int(self):
        payload = {
            "type": 11,
            "value": "alice@example.com",
            "displayName": "Alice",
        }
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, CustomAssigneesRecipient)
        assert recipient.value == "alice@example.com"
        assert recipient.display_name == "Alice"
        assert recipient.type == AgentEscalationRecipientType.CUSTOM_ASSIGNEES

    def test_custom_assignees_recipient_by_type_string(self):
        payload = {"type": "CustomAssignees", "value": "alice@example.com"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, CustomAssigneesRecipient)
        assert recipient.value == "alice@example.com"
        assert recipient.display_name is None

    def test_custom_assignees_recipient_accepts_empty_value_sentinel(self):
        payload = {"type": 11, "value": ""}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, CustomAssigneesRecipient)
        assert recipient.value == ""

    def test_workload_recipient_missing_value_raises(self):
        payload = {"type": 9, "displayName": "Support Team"}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_workload_recipient_missing_display_name_raises(self):
        payload = {"type": 9, "value": "group-1"}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_round_robin_recipient_missing_value_raises(self):
        payload = {"type": 10, "displayName": "Support Team"}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_custom_assignees_recipient_missing_value_raises(self):
        payload = {"type": 11}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)


class TestToolOutputRecipientDeserialization:
    @pytest.mark.parametrize(
        "recipient_type",
        [1, 2, 9, 10, 11],
    )
    def test_tool_output_recipient_by_type_int_for_supported_types(
        self, recipient_type
    ):
        payload = {
            "type": recipient_type,
            "source": "toolOutput",
            "toolName": "API workflow A",
            "outputPath": "includeEmails",
        }
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, ToolOutputRecipient)
        assert recipient.tool_name == "API workflow A"
        assert recipient.output_path == "includeEmails"
        assert recipient.source == "toolOutput"

    def test_tool_output_recipient_for_custom_assignees_by_type_string(self):
        payload = {
            "type": "CustomAssignees",
            "source": "toolOutput",
            "toolName": "API workflow A",
            "outputPath": "includeEmails",
        }
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, ToolOutputRecipient)
        assert recipient.type == AgentEscalationRecipientType.CUSTOM_ASSIGNEES

    def test_tool_output_recipient_missing_tool_name_raises(self):
        payload = {"type": 11, "source": "toolOutput", "outputPath": "emails"}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_tool_output_recipient_missing_output_path_raises(self):
        payload = {"type": 11, "source": "toolOutput", "toolName": "A"}
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_tool_output_recipient_unknown_source_raises(self):
        payload = {
            "type": 11,
            "source": "magicBox",
            "toolName": "A",
            "outputPath": "emails",
        }
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    @pytest.mark.parametrize(
        "recipient_type",
        [3, 4, 5, 6, 7, 8],
    )
    def test_tool_output_recipient_not_allowed_for_static_asset_argument_types(
        self, recipient_type
    ):
        # Static/asset/argument types (3, 4, 5, 6, 7, 8) are not supported
        # for tool-output binding because they have their own design-time
        # resolution rules.
        payload = {
            "type": recipient_type,
            "source": "toolOutput",
            "toolName": "A",
            "outputPath": "emails",
        }
        with pytest.raises(ValidationError):
            TypeAdapter(AgentEscalationRecipient).validate_python(payload)

    def test_literal_recipient_without_source_still_parses_to_literal_class(self):
        # Backward compat: a payload without `source` still matches the literal class.
        payload = {"type": 11, "value": "alice@example.com", "displayName": "Alice"}
        recipient: AgentEscalationRecipient = TypeAdapter(
            AgentEscalationRecipient
        ).validate_python(payload)
        assert isinstance(recipient, CustomAssigneesRecipient)
        assert not isinstance(recipient, ToolOutputRecipient)


class TestAgentModelSettings:
    """settings.modelSettings is a native bag forwarded verbatim (no schema)."""

    def _agent_settings(self, **extra: Any) -> dict[str, Any]:
        return {
            "engine": "basic-v2",
            "model": "anthropic.claude-opus-4-6-v1",
            "maxTokens": 49047,
            "temperature": 0.63,
            **extra,
        }

    def test_absent_model_settings_is_none(self):
        settings = AgentSettings.model_validate(self._agent_settings())
        assert settings.model_settings is None

    def test_native_bag_survives_verbatim_by_alias(self):
        native = {
            "thinking": {"type": "enabled", "budget_tokens": 2048},
            "output_config": {"effort": "high"},
        }
        settings = AgentSettings.model_validate(
            self._agent_settings(modelSettings=native)
        )
        assert settings.model_dump(by_alias=True)["modelSettings"] == native


class TestAdvancedAgentSettings:
    """settings.advancedAgent carries the advanced harness's built-in tool choices."""

    def _agent_settings(self, **extra: Any) -> dict[str, Any]:
        return {
            "engine": "basic-v2",
            "model": "anthropic.claude-opus-4-6-v1",
            "maxTokens": 49047,
            "temperature": 0.63,
            "mode": "advanced",
            **extra,
        }

    def _built_in_tools(self, built_in_tools: Any) -> Any:
        settings = AgentSettings.model_validate(
            self._agent_settings(advancedAgent={"builtInTools": built_in_tools})
        )
        assert settings.advanced_agent is not None
        return settings.advanced_agent.built_in_tools

    def test_absent_advanced_agent_is_none(self):
        settings = AgentSettings.model_validate(self._agent_settings())
        assert settings.advanced_agent is None

    @pytest.mark.parametrize(
        "advanced_agent",
        [{}, {"builtInTools": None}, {"builtInTools": ["task", "ls"]}],
        ids=["absent", "null", "not-an-object"],
    )
    def test_built_in_tools_without_a_map_is_none(self, advanced_agent: Any):
        settings = AgentSettings.model_validate(
            self._agent_settings(advancedAgent=advanced_agent)
        )
        assert settings.advanced_agent is not None
        assert settings.advanced_agent.built_in_tools is None

    def test_empty_built_in_tools_is_kept_empty(self):
        assert self._built_in_tools({}) == {}

    def test_contract_round_trips_by_alias(self):
        advanced_agent = {
            "builtInTools": {
                "read_file": {"enabled": True, "config": {}},
                "delete": {"enabled": False, "config": {}},
                "eval": {"enabled": True, "config": {"timeoutSeconds": 5}},
                "move_file": {"enabled": True, "config": {}},
            },
        }
        settings = AgentSettings.model_validate(
            self._agent_settings(advancedAgent=advanced_agent)
        )
        assert settings.advanced_agent is not None
        tools = settings.advanced_agent.built_in_tools
        assert tools is not None
        assert tools["eval"].enabled is True
        assert tools["eval"].config == {"timeoutSeconds": 5}
        assert tools["delete"].enabled is False
        dumped = settings.model_dump(by_alias=True)["advancedAgent"]
        assert dumped == advanced_agent

    def test_tool_without_enabled_is_off(self):
        tools = self._built_in_tools({"write_file": {}})
        assert tools["write_file"].enabled is False
        assert tools["write_file"].config == {}

    def test_malformed_tool_entry_is_dropped_and_others_kept(
        self, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.WARNING):
            tools = self._built_in_tools(
                {
                    "task": True,
                    "grep": {"enabled": "maybe"},
                    "ls": {"enabled": True},
                }
            )
        assert set(tools) == {"ls"}
        assert "task" in caplog.text
        assert "grep" in caplog.text

    @pytest.mark.parametrize("advanced_agent", ["x", ["task"], 5])
    def test_malformed_advanced_agent_is_ignored(
        self, advanced_agent: Any, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.WARNING):
            settings = AgentSettings.model_validate(
                self._agent_settings(advancedAgent=advanced_agent)
            )
        assert settings.advanced_agent is None
        assert "advancedAgent" in caplog.text

    @pytest.mark.parametrize("config", [None, "fork", ["mode"]])
    def test_malformed_config_keeps_the_tool(
        self, config: Any, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.WARNING):
            tools = self._built_in_tools({"task": {"enabled": True, "config": config}})
        assert tools["task"].enabled is True
        assert tools["task"].config == {}
        assert "config" in caplog.text

    @pytest.mark.parametrize("enabled", ["yes", "true", 1])
    def test_a_non_boolean_enabled_drops_the_tool(self, enabled: Any):
        tools = self._built_in_tools({"task": {"enabled": enabled}})
        assert "task" not in tools

    def test_a_settings_object_is_kept(self):
        advanced_agent = AdvancedAgentSettings.model_validate(
            {"builtInTools": {"ls": {"enabled": True}}}
        )
        settings = AgentSettings.model_validate(
            self._agent_settings(advancedAgent=advanced_agent)
        )
        assert settings.advanced_agent is not None
        tools = settings.advanced_agent.built_in_tools
        assert tools is not None
        assert tools["ls"].enabled is True


class TestSearchDuringIngestion:
    """settings.searchDuringIngestion opts a context resource into mid-ingestion search."""

    def _context_settings(self, **extra: Any) -> dict[str, Any]:
        return {
            "threshold": 0,
            "resultCount": 3,
            "retrievalMode": "Semantic",
            "query": {"description": "The query.", "variant": "Dynamic"},
            **extra,
        }

    def test_defaults_to_false_when_absent(self):
        settings = AgentContextSettings.model_validate(self._context_settings())
        assert settings.search_during_ingestion is False

    @pytest.mark.parametrize(
        "key", ["searchDuringIngestion", "search_during_ingestion"]
    )
    def test_opt_in_parsed_from_alias_and_field_name(self, key: str):
        settings = AgentContextSettings.model_validate(
            self._context_settings(**{key: True})
        )
        assert settings.search_during_ingestion is True

    def test_round_trips_by_alias(self):
        settings = AgentContextSettings.model_validate(
            self._context_settings(searchDuringIngestion=True)
        )
        assert settings.model_dump(by_alias=True)["searchDuringIngestion"] is True

    def test_reaches_the_resource_config(self):
        resource = AgentContextResourceConfig.model_validate(
            {
                "$resourceType": "context",
                "folderPath": "TestFolder",
                "indexName": "Test Index",
                "name": "Test Context",
                "description": "Context that may be searched mid-ingestion",
                "settings": self._context_settings(searchDuringIngestion=True),
            }
        )
        assert resource.settings is not None
        assert resource.settings.search_during_ingestion is True


def _conversational_agent_json(*resources: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "id": "test-conversational-agent-tool",
        "name": "Agent with conversational agent tool",
        "metadata": {"isConversational": False, "storageVersion": "50.0.0"},
        "messages": [{"role": "System", "content": "You are an assistant."}],
        "inputSchema": {"type": "object", "properties": {}},
        "outputSchema": {"type": "object", "properties": {}},
        "settings": {
            "model": "gpt-4o-2024-11-20",
            "maxTokens": 16384,
            "temperature": 0,
            "engine": "basic-v2",
        },
        "resources": list(resources),
        "features": [],
        "guardrails": [],
    }


_AGENT_TOOL = {
    "$resourceType": "tool",
    "type": "agent",
    "id": "agent-1",
    "name": "Child Agent",
    "description": "A child agent",
    "inputSchema": {"type": "object", "properties": {}},
    "outputSchema": {"type": "object", "properties": {}},
    "settings": {},
    "properties": {"processName": "Child", "folderPath": "Shared"},
    "argumentProperties": {},
}

_REMOTE_A2A_RESOURCE = {
    "$resourceType": "a2a",
    "id": "remote-1",
    "name": "Remote Agent",
    "description": "A remote A2A agent",
    "folderPath": "shared",
    "slug": "remote-agent",
    "solutionProperties": {"resourceKey": "key-remote"},
}

_CONVERSATIONAL_AGENT_TOOL = {
    "$resourceType": "tool",
    "type": "conversationalAgent",
    "id": "conv-1",
    "name": "Conversational Agent",
    "description": "A conversational agent",
    "location": "solution",
    "inputSchema": {
        "type": "object",
        "properties": {
            "message": {"type": "string", "description": "The message to send."}
        },
        "required": ["message"],
    },
    "outputSchema": {"type": "object", "properties": {}},
    "settings": {},
    "properties": {
        "processName": "My Conversational Agent",
        "folderPath": "Shared/Agents",
        "cachedAgentCard": {"name": "Conversational Agent"},
        "requireConversationalConfirmation": True,
    },
}


_CONTRACT_FIXTURE = (
    '{"$resourceType":"tool","type":"conversationalAgent","id":"conv-1",'
    '"name":"Support agent","description":"Answers support questions",'
    '"location":"solution","isEnabled":true,"inputSchema":{"type":"object",'
    '"properties":{"message":{"type":"string","description":"The message to send '
    'to the agent."}},"required":["message"]},"outputSchema":{"type":"object",'
    '"properties":{}},"settings":{},"properties":{"processName":"SupportAgent",'
    '"folderPath":"Shared/Support","cachedAgentCard":null,'
    '"requireConversationalConfirmation":false},"canvasNodeId":"node-1"}'
)


class TestConversationalAgentTool:
    """Conversational agent resources (tool type 'conversationalAgent')."""

    def test_mixed_agent_json_parses_into_right_classes(self):
        config = AgentDefinition.model_validate(
            _conversational_agent_json(
                _AGENT_TOOL, _REMOTE_A2A_RESOURCE, _CONVERSATIONAL_AGENT_TOOL
            )
        )

        agent_tool, remote, conversational = config.resources
        assert type(agent_tool) is AgentProcessToolResourceConfig
        assert type(remote) is AgentA2aResourceConfig
        assert remote.slug == "remote-agent"
        assert type(conversational) is AgentConversationalAgentToolResourceConfig
        assert conversational.resource_type == AgentResourceType.TOOL
        assert conversational.type == AgentToolType.CONVERSATIONAL_AGENT
        assert conversational.name == "Conversational Agent"
        assert conversational.properties.process_name == "My Conversational Agent"
        assert conversational.properties.folder_path == "Shared/Agents"
        assert conversational.properties.cached_agent_card == {
            "name": "Conversational Agent"
        }
        assert conversational.properties.require_conversational_confirmation is True
        assert conversational.input_schema["required"] == ["message"]

    @pytest.mark.parametrize(
        "type_value",
        ["conversationalAgent", "ConversationalAgent", "conversationalagent"],
    )
    def test_type_casing_is_normalized(self, type_value: str):
        record = {**_CONVERSATIONAL_AGENT_TOOL, "type": type_value}

        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources

        assert type(resource) is AgentConversationalAgentToolResourceConfig
        assert resource.type == AgentToolType.CONVERSATIONAL_AGENT

    def test_optional_properties_may_be_missing_or_null(self):
        record = {
            **_CONVERSATIONAL_AGENT_TOOL,
            "properties": {"processName": "p", "cachedAgentCard": None},
        }

        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources

        assert isinstance(resource, AgentConversationalAgentToolResourceConfig)
        assert resource.properties.folder_path is None
        assert resource.properties.cached_agent_card is None

    def test_missing_process_name_still_loads_the_agent(self):
        record = {**_CONVERSATIONAL_AGENT_TOOL, "properties": {"folderPath": "x"}}

        config = AgentDefinition.model_validate(
            _conversational_agent_json(_AGENT_TOOL, record)
        )

        agent_tool, conversational = config.resources
        assert type(agent_tool) is AgentProcessToolResourceConfig
        assert type(conversational) is AgentConversationalAgentToolResourceConfig
        assert conversational.properties.process_name is None

    def test_contract_fixture_parses_with_every_field_preserved(self):
        record = json.loads(_CONTRACT_FIXTURE)

        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources

        assert type(resource) is AgentConversationalAgentToolResourceConfig
        assert resource.resource_type == AgentResourceType.TOOL
        assert resource.type == AgentToolType.CONVERSATIONAL_AGENT
        assert resource.name == "Support agent"
        assert resource.description == "Answers support questions"
        assert resource.is_enabled is True
        assert resource.input_schema == record["inputSchema"]
        assert resource.output_schema == record["outputSchema"]
        assert resource.properties.process_name == "SupportAgent"
        assert resource.properties.folder_path == "Shared/Support"
        assert resource.properties.cached_agent_card is None
        assert resource.properties.require_conversational_confirmation is False
        extras = resource.model_extra or {}
        assert extras["id"] == "conv-1"
        assert extras["location"] == "solution"
        assert extras["canvasNodeId"] == "node-1"

    def test_legacy_argument_properties_record_still_parses(self):
        legacy_properties = {"message": {"variant": "static"}}
        record = {
            **_CONVERSATIONAL_AGENT_TOOL,
            "argumentProperties": legacy_properties,
        }

        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources

        assert type(resource) is AgentConversationalAgentToolResourceConfig
        assert not hasattr(resource, "argument_properties")
        assert (resource.model_extra or {})["argumentProperties"] == legacy_properties

    def test_unknown_tool_type_still_goes_to_unknown(self):
        record = {**_CONVERSATIONAL_AGENT_TOOL, "type": "futureKind"}

        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources

        assert isinstance(resource, AgentUnknownToolResourceConfig)

    def test_round_trip_by_alias_keeps_type(self):
        config = AgentDefinition.model_validate(
            _conversational_agent_json(_CONVERSATIONAL_AGENT_TOOL)
        )

        dumped = config.model_dump(by_alias=True, mode="json")
        (resource,) = dumped["resources"]
        assert resource["$resourceType"] == "tool"
        assert resource["type"] == "ConversationalAgent"
        assert resource["properties"]["processName"] == "My Conversational Agent"
        assert resource["properties"]["folderPath"] == "Shared/Agents"

        reparsed = AgentDefinition.model_validate(dumped)
        assert isinstance(
            reparsed.resources[0], AgentConversationalAgentToolResourceConfig
        )


class TestConversationalAgentToolSettings:
    """Settings of the conversational agent tool: conversation mode, background."""

    @staticmethod
    def _parse_settings(settings: dict[str, Any]):
        record = {**_CONVERSATIONAL_AGENT_TOOL, "settings": settings}
        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources
        assert isinstance(resource, AgentConversationalAgentToolResourceConfig)
        return resource.settings

    @pytest.mark.parametrize("mode", ["single", "multiple"])
    def test_conversation_mode_parses(self, mode: str):
        settings = self._parse_settings({"conversationMode": mode})

        assert isinstance(settings, AgentConversationalAgentToolSettings)
        assert settings.conversation_mode == mode

    def test_conversation_mode_absent_is_none(self):
        settings = self._parse_settings({})

        assert settings.conversation_mode is None
        assert settings.run_in_background is None

    def test_conversation_mode_null_is_none(self):
        settings = self._parse_settings({"conversationMode": None})

        assert settings.conversation_mode is None

    @pytest.mark.parametrize("unknown", ["Single", "both", "", "parallel"])
    def test_unknown_conversation_mode_becomes_none_with_a_warning(
        self, unknown: str, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.WARNING, logger="uipath.agent.models.agent"):
            settings = AgentConversationalAgentToolSettings.model_validate(
                {"conversationMode": unknown}
            )

        assert settings.conversation_mode is None
        assert [r.levelno for r in caplog.records] == [logging.WARNING]
        assert repr(unknown) in caplog.records[0].getMessage()

    @pytest.mark.parametrize("mode", ["single", "multiple", None])
    def test_known_or_null_conversation_mode_does_not_warn(
        self, mode: str | None, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.WARNING, logger="uipath.agent.models.agent"):
            AgentConversationalAgentToolSettings.model_validate(
                {"conversationMode": mode}
            )

        assert caplog.records == []

    @pytest.mark.parametrize("bad", [1, True, ["single"], {"mode": "single"}])
    def test_non_string_conversation_mode_is_still_rejected(self, bad: Any):
        with pytest.raises(ValidationError):
            AgentConversationalAgentToolSettings.model_validate(
                {"conversationMode": bad}
            )

    def test_unknown_conversation_mode_does_not_fail_the_agent_definition(self):
        record = {
            **_CONVERSATIONAL_AGENT_TOOL,
            "settings": {
                "conversationMode": "bogus",
                "runInBackground": True,
                "timeout": 30,
            },
        }

        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources

        assert isinstance(resource, AgentConversationalAgentToolResourceConfig)
        assert resource.settings.conversation_mode is None
        assert resource.settings.run_in_background is True
        assert resource.settings.timeout == 30

    @pytest.mark.parametrize("value", [True, False])
    def test_run_in_background_parses(self, value: bool):
        settings = self._parse_settings({"runInBackground": value})

        assert settings.run_in_background is value

    def test_both_settings_together_keep_base_settings_and_extras(self):
        settings = self._parse_settings(
            {
                "conversationMode": "multiple",
                "runInBackground": True,
                "timeout": 30,
                "maxAttempts": 2,
                "futureSetting": "x",
            }
        )

        assert settings.conversation_mode == "multiple"
        assert settings.run_in_background is True
        assert settings.timeout == 30
        assert settings.max_attempts == 2
        assert (settings.model_extra or {})["futureSetting"] == "x"

    def test_record_without_settings_key_still_parses(self):
        record = {
            k: v for k, v in _CONVERSATIONAL_AGENT_TOOL.items() if k != "settings"
        }

        (resource,) = AgentDefinition.model_validate(
            _conversational_agent_json(record)
        ).resources

        assert isinstance(resource, AgentConversationalAgentToolResourceConfig)
        assert resource.settings.conversation_mode is None

    def test_round_trip_by_alias_keeps_conversation_mode(self):
        record = {
            **_CONVERSATIONAL_AGENT_TOOL,
            "settings": {"conversationMode": "multiple", "runInBackground": False},
        }
        config = AgentDefinition.model_validate(_conversational_agent_json(record))

        dumped = config.model_dump(by_alias=True, mode="json")
        (resource,) = dumped["resources"]
        assert resource["settings"]["conversationMode"] == "multiple"
        assert resource["settings"]["runInBackground"] is False

        (reparsed,) = AgentDefinition.model_validate(dumped).resources
        assert isinstance(reparsed, AgentConversationalAgentToolResourceConfig)
        assert reparsed.settings.conversation_mode == "multiple"


class TestAdvancedSubagents:
    """``settings.mode`` and ``settings.subagents`` as written by Agent Builder."""

    base = {"engine": "basic-v1", "model": "gpt-4o", "maxTokens": 100, "temperature": 0}

    def test_absent_mode_and_subagents_are_none(self):
        settings = AgentSettings.model_validate(self.base)
        assert settings.mode is None
        assert settings.subagents is None

    def test_empty_list_is_kept_distinct_from_absent(self):
        settings = AgentSettings.model_validate(
            {**self.base, "mode": "advanced", "subagents": []}
        )
        assert settings.mode == "advanced"
        assert settings.subagents == []

    def test_parses_a_subagent_by_alias_with_defaults(self):
        settings = AgentSettings.model_validate(
            {
                **self.base,
                "mode": "advanced",
                "subagents": [
                    {"id": "s1", "name": "general-purpose", "description": "Anything"}
                ],
            }
        )
        assert settings.subagents is not None
        (subagent,) = settings.subagents
        assert isinstance(subagent, AdvancedSubagent)
        assert subagent.mode == "isolated"
        assert subagent.tools is None
        assert subagent.model is None
        assert subagent.system_prompt is None
        assert subagent.byom_properties is None

    def test_parses_a_fully_configured_subagent(self):
        subagent = AdvancedSubagent.model_validate(
            {
                "id": "s2",
                "name": "researcher",
                "description": "Reads files",
                "systemPrompt": "Be brief",
                "model": "gpt-4o-mini",
                "byomProperties": {
                    "connectionId": "c1",
                    "connectorKey": "uipath-openai",
                },
                "mode": "fork",
                "tools": ["tool-1"],
            }
        )
        assert subagent.system_prompt == "Be brief"
        assert subagent.mode == "fork"
        assert subagent.tools == ["tool-1"]
        assert subagent.byom_properties is not None
        assert subagent.byom_properties.connection_id == "c1"

    def test_malformed_subagent_entry_is_dropped_and_others_kept(
        self, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.WARNING):
            settings = AgentSettings.model_validate(
                {
                    **self.base,
                    "mode": "advanced",
                    "subagents": [
                        {"name": "no-description"},
                        {
                            "id": "s1",
                            "name": "future",
                            "description": "d",
                            "mode": "async",
                        },
                        {"name": "no-id", "description": "d"},
                        {"id": "s2", "name": "kept", "description": "d"},
                        "not-an-object",
                    ],
                }
            )
        assert settings.subagents is not None
        assert [subagent.name for subagent in settings.subagents] == ["kept"]
        assert "no-description" in caplog.text
        assert "future" in caplog.text
        assert "no-id" in caplog.text

    @pytest.mark.parametrize("subagents", ["x", {"name": "x"}, 5])
    def test_malformed_subagents_is_ignored(
        self, subagents: Any, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.WARNING):
            settings = AgentSettings.model_validate(
                {**self.base, "mode": "advanced", "subagents": subagents}
            )
        assert settings.subagents is None
        assert "subagents" in caplog.text

    def test_rejects_an_unknown_mode(self):
        with pytest.raises(ValidationError):
            AdvancedSubagent.model_validate(
                {"id": "s1", "name": "x", "description": "y", "mode": "handoff"}
            )


_BUSINESS_RULE_TOOL: dict[str, Any] = {
    "$resourceType": "tool",
    "id": "br-0001-0000-0000-000000000001",
    "name": "LoanPricing",
    "description": "Prices a loan from the applicant's credit profile",
    "type": "businessRule",
    "location": "solution",
    "referenceKey": "ref-br-1",
    "isEnabled": True,
    "inputSchema": {
        "type": "object",
        "properties": {"creditScore": {"type": "number"}},
        "required": ["creditScore"],
    },
    "outputSchema": {
        "type": "object",
        "properties": {
            "Loan Decision": {
                "type": "object",
                "properties": {"decision": {"type": "string"}},
            }
        },
    },
    "settings": {"timeout": 30},
    "properties": {
        "businessRuleName": "Loan Pricing",
        "folderPath": "Finance",
        "entryPointPath": "/Rule.dmn#decision_1",
        "decisionNames": ["Loan Decision"],
        "version": "1.2.0",
    },
    "argumentProperties": {},
}


def _business_rule_json(resource: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "id": "aaaaaaaa-0000-0000-0000-00000000001b",
        "name": "Agent with Business Rule Tool",
        "metadata": {"isConversational": False, "storageVersion": "50.0.0"},
        "messages": [{"role": "System", "content": "You are an agentic assistant."}],
        "inputSchema": {"type": "object", "properties": {}},
        "outputSchema": {"type": "object", "properties": {}},
        "settings": {
            "model": "gpt-4o-2024-11-20",
            "maxTokens": 16384,
            "temperature": 0,
            "engine": "basic-v2",
        },
        "resources": [resource],
        "features": [],
    }


class TestBusinessRuleTool:
    def test_parses_into_the_typed_config(self):
        (resource,) = AgentDefinition.model_validate(
            _business_rule_json(_BUSINESS_RULE_TOOL)
        ).resources

        assert isinstance(resource, AgentBusinessRuleToolResourceConfig)
        assert resource.resource_type == AgentResourceType.TOOL
        assert resource.type == AgentToolType.BUSINESS_RULE
        assert resource.name == "LoanPricing"
        assert resource.is_enabled is True

    def test_maps_every_property_alias(self):
        """extra='allow' means a misspelled alias defaults silently, so assert each one."""
        (resource,) = AgentDefinition.model_validate(
            _business_rule_json(_BUSINESS_RULE_TOOL)
        ).resources
        assert isinstance(resource, AgentBusinessRuleToolResourceConfig)

        assert resource.properties.business_rule_name == "Loan Pricing"
        assert resource.properties.folder_path == "Finance"
        assert resource.properties.entry_point_path == "/Rule.dmn#decision_1"
        assert resource.properties.decision_names == ["Loan Decision"]
        assert resource.properties.version == "1.2.0"
        assert resource.input_schema["required"] == ["creditScore"]
        assert "Loan Decision" in resource.output_schema["properties"]
        assert resource.settings.timeout == 30

    def test_lowercase_type_normalises_rather_than_falling_back_to_unknown(self):
        """A TOOL_MAP miss does not raise; it rewrites to 'Unknown' and the tool is dropped."""
        for written in ("businessRule", "BusinessRule", "BUSINESSRULE"):
            record = {**_BUSINESS_RULE_TOOL, "type": written}
            (resource,) = AgentDefinition.model_validate(
                _business_rule_json(record)
            ).resources

            assert isinstance(resource, AgentBusinessRuleToolResourceConfig), written
            assert resource.type == AgentToolType.BUSINESS_RULE

    def test_unknown_tool_type_still_falls_back(self):
        record = {**_BUSINESS_RULE_TOOL, "type": "somethingElse"}

        (resource,) = AgentDefinition.model_validate(
            _business_rule_json(record)
        ).resources

        assert isinstance(resource, AgentUnknownToolResourceConfig)
        assert resource.type == AgentToolType.UNKNOWN

    def test_optional_properties_may_be_absent(self):
        record = {
            **_BUSINESS_RULE_TOOL,
            "properties": {"businessRuleName": "Loan Pricing"},
            "settings": {},
        }

        (resource,) = AgentDefinition.model_validate(
            _business_rule_json(record)
        ).resources

        assert isinstance(resource, AgentBusinessRuleToolResourceConfig)
        assert resource.properties.business_rule_name == "Loan Pricing"
        assert resource.properties.folder_path is None
        assert resource.properties.entry_point_path is None
        assert resource.properties.decision_names is None
        assert resource.properties.version is None

    def test_settings_expose_a_timeout_only(self):
        """The storage schema drops job-retry settings; the typed model must not offer them."""
        record = {
            **_BUSINESS_RULE_TOOL,
            "settings": {"timeout": 60, "maxAttempts": 3, "retryDelay": 5},
        }

        (resource,) = AgentDefinition.model_validate(
            _business_rule_json(record)
        ).resources

        assert isinstance(resource, AgentBusinessRuleToolResourceConfig)
        assert set(type(resource.settings).model_fields) == {"timeout"}
        assert resource.settings.timeout == 60

    @pytest.mark.parametrize("timeout", [1, 0.5, 30, 2.75])
    def test_settings_accept_a_fractional_timeout(self, timeout):
        """Storage declares the timeout as a number, so an int here would reject 0.5 and fail
        validation for the whole agent."""
        record = {**_BUSINESS_RULE_TOOL, "settings": {"timeout": timeout}}

        (resource,) = AgentDefinition.model_validate(
            _business_rule_json(record)
        ).resources

        assert isinstance(resource, AgentBusinessRuleToolResourceConfig)
        assert resource.settings.timeout == timeout

    def test_round_trip_by_alias(self):
        config = AgentDefinition.model_validate(
            _business_rule_json(_BUSINESS_RULE_TOOL)
        )

        dumped = config.model_dump(by_alias=True, mode="json")
        (resource,) = dumped["resources"]
        assert resource["type"] == "BusinessRule"
        assert resource["properties"]["businessRuleName"] == "Loan Pricing"
        assert resource["properties"]["decisionNames"] == ["Loan Decision"]
        assert resource["properties"]["entryPointPath"] == "/Rule.dmn#decision_1"
        assert resource["properties"]["version"] == "1.2.0"

        (reparsed,) = AgentDefinition.model_validate(dumped).resources
        assert isinstance(reparsed, AgentBusinessRuleToolResourceConfig)
        assert reparsed.properties.decision_names == ["Loan Decision"]
