"""Agent Models."""

from __future__ import annotations

import logging
from enum import Enum
from typing import (
    Annotated,
    Any,
    ClassVar,
    Dict,
    Iterable,
    List,
    Literal,
    Mapping,
    Optional,
    TypeVar,
    Union,
)

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    StrictBool,
    Tag,
    ValidationError,
    field_validator,
    model_validator,
)

from uipath.agent.models._legacy import normalize_legacy_format
from uipath.core.guardrails import (
    BaseGuardrail,
    FieldReference,
    SpecificFieldsSelector,
    UniversalRule,
)
from uipath.eval.mocks import ExampleCall
from uipath.platform.connections import Connection
from uipath.platform.entities import DataFabricEntityItem, DataFabricOntologyItem
from uipath.platform.guardrails import (
    BuiltInValidatorGuardrail,
)

logger = logging.getLogger(__name__)

EMPTY_SCHEMA = {"type": "object", "properties": {}}


EnumT = TypeVar("EnumT", bound=Enum)


def _match_enum_case_insensitive(enum: type[EnumT], value: str) -> EnumT | None:
    """Find the corresponding enum value, ignoring case."""
    for enum_value in enum:
        if (
            isinstance(enum_value.value, str)
            and enum_value.value.lower() == value.lower()
        ):
            return enum_value
    return None


def _case_insensitive_enum_validator(
    field_name: str,
    enum_cls: type[Enum],
    alias: str | Iterable[str] = (),
) -> BeforeValidator:
    """Create a BeforeValidator for case-insensitive enum normalization."""

    def normalizer(v: Any) -> Any:
        if not isinstance(v, dict):
            return v

        aliases = [alias] if isinstance(alias, str) else list(alias)
        for key in [field_name, *aliases]:
            value = v.get(key)
            if isinstance(value, str):
                match = _match_enum_case_insensitive(enum_cls, value)
                if match is not None:
                    v[key] = match.value
                    break
        return v

    return BeforeValidator(normalizer)


class CaseInsensitiveEnum(Enum):
    """Base class for case-insensitive enums."""

    @classmethod
    def _missing_(cls, value: Any) -> Enum | None:
        """Called when enum value is not found during lookup."""
        if isinstance(value, str):
            match = _match_enum_case_insensitive(cls, value)
            if match is not None:
                return match
        return None


class AgentResourceType(str, CaseInsensitiveEnum):
    """Agent resource type enumeration."""

    TOOL = "tool"
    CONTEXT = "context"
    ESCALATION = "escalation"
    MCP = "mcp"
    A2A = "a2a"
    UNKNOWN = "unknown"  # fallback branch discriminator


class AgentToolType(str, CaseInsensitiveEnum):
    """Agent tool type enumeration."""

    AGENT = "Agent"
    PROCESS = "Process"
    API = "Api"
    PROCESS_ORCHESTRATION = "ProcessOrchestration"
    FLOW = "Flow"
    FUNCTION = "Function"
    CONVERSATIONAL_AGENT = "ConversationalAgent"
    INTEGRATION = "Integration"
    INTERNAL = "Internal"
    IXP = "Ixp"
    CLIENT_SIDE = "ClientSide"
    BUSINESS_RULE = "BusinessRule"
    UNKNOWN = "Unknown"  # fallback branch discriminator


class AgentInternalToolType(str, CaseInsensitiveEnum):
    """Agent internal tool type enumeration."""

    ANALYZE_FILES = "analyze-attachments"
    DEEP_RAG = "deep-rag"
    BATCH_TRANSFORM = "batch-transform"
    HTTP_REQUEST = "http-request"
    CREATE_FILE = "create-file"
    CLASSIFIER = "classifier"


class AgentEscalationRecipientType(str, CaseInsensitiveEnum):
    """Agent escalation recipient type enumeration."""

    USER_ID = "UserId"
    GROUP_ID = "GroupId"
    USER_EMAIL = "UserEmail"
    ASSET_USER_EMAIL = "AssetUserEmail"
    GROUP_NAME = "GroupName"
    ASSET_GROUP_NAME = "AssetGroupName"
    ARGUMENT_EMAIL = "ArgumentEmail"
    ARGUMENT_GROUP_NAME = "ArgumentGroupName"
    WORKLOAD = "Workload"
    ROUND_ROBIN = "RoundRobin"
    CUSTOM_ASSIGNEES = "CustomAssignees"


class AgentEscalationChannelType(str, CaseInsensitiveEnum):
    """Agent escalation channel type enumeration."""

    ACTION_CENTER = "actionCenter"
    ACTION_CENTER_QUICK_FORM = "actionCenterQuickForm"


class AgentContextRetrievalMode(str, CaseInsensitiveEnum):
    """Agent context retrieval mode enumeration."""

    SEMANTIC = "Semantic"
    STRUCTURED = "Structured"
    DEEP_RAG = "DeepRAG"
    BATCH_TRANSFORM = "BatchTransform"
    DATA_FABRIC = "DataFabric"
    UNKNOWN = "Unknown"  # fallback branch discriminator


class AgentContextType(str, CaseInsensitiveEnum):
    """Agent context type enumeration."""

    INDEX = "index"
    ATTACHMENTS = "attachments"
    DATA_FABRIC_ENTITY_SET = "datafabricentityset"
    DATA_FABRIC_ONTOLOGY = "datafabricontology"


class AgentMessageRole(str, CaseInsensitiveEnum):
    """Agent message role enumeration."""

    SYSTEM = "system"
    USER = "user"


class AgentVariant(str, CaseInsensitiveEnum):
    """Agent variant enumeration."""

    CASE_MANAGER = "caseManager"
    CONVERSATIONAL_CASE_MANAGER = "conversationalCaseManager"


class AgentGuardrailActionType(str, CaseInsensitiveEnum):
    """Agent guardrail action type enumeration."""

    BLOCK = "block"
    ESCALATE = "escalate"
    FAIL_AND_RETRY = "failAndRetry"
    FILTER = "filter"
    LOG = "log"
    USER_CONFIRMATION = "userConfirmation"
    UNKNOWN = "unknown"  # fallback branch discriminator


class AgentToolArgumentPropertiesVariant(str, CaseInsensitiveEnum):
    """Agent tool argument properties variant enumeration."""

    DYNAMIC = "dynamic"
    ARGUMENT = "argument"
    STATIC = "static"
    TEXT_BUILDER = "textBuilder"
    ARRAY_BUILDER = "arrayBuilder"
    OBJECT_BUILDER = "objectBuilder"


class TextTokenType(str, CaseInsensitiveEnum):
    """Text token type enumeration."""

    SIMPLE_TEXT = "simpleText"
    VARIABLE = "variable"
    EXPRESSION = "expression"


class CitationMode(str, CaseInsensitiveEnum):
    """Citation mode enumeration."""

    INLINE = "Inline"
    SKIP = "Skip"


class DeepRagFileExtension(str, CaseInsensitiveEnum):
    """File extension enumeration for DeepRAG."""

    PDF = "pdf"
    TXT = "txt"


class BatchTransformFileExtension(str, CaseInsensitiveEnum):
    """File extension enumeration for Batch Transform."""

    CSV = "csv"


class BatchTransformWebSearchGrounding(str, CaseInsensitiveEnum):
    """Batch Transform web search grounding enumeration."""

    ENABLED = "Enabled"
    DISABLED = "Disabled"


class BaseCfg(BaseModel):
    """Base configuration model with common settings."""

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )


class TextToken(BaseCfg):
    """Text token model."""

    type: TextTokenType
    raw_string: str = Field(alias="rawString")


class BaseAgentToolArgumentProperties(BaseCfg):
    """Base tool argument properties model."""

    variant: AgentToolArgumentPropertiesVariant
    is_sensitive: bool = Field(alias="isSensitive")


class AgentToolStaticArgumentProperties(BaseAgentToolArgumentProperties):
    """Static tool argument properties model."""

    variant: Literal[AgentToolArgumentPropertiesVariant.STATIC] = Field(
        default=AgentToolArgumentPropertiesVariant.STATIC, frozen=True
    )
    value: Optional[Any]


class AgentToolArgumentArgumentProperties(BaseAgentToolArgumentProperties):
    """Agent argument argument properties model."""

    variant: Literal[AgentToolArgumentPropertiesVariant.ARGUMENT] = Field(
        default=AgentToolArgumentPropertiesVariant.ARGUMENT,
        frozen=True,
    )
    argument_path: str = Field(alias="argumentPath")


class AgentToolTextBuilderArgumentProperties(BaseAgentToolArgumentProperties):
    """Agent text builder argument properties model."""

    variant: Literal[AgentToolArgumentPropertiesVariant.TEXT_BUILDER] = Field(
        default=AgentToolArgumentPropertiesVariant.TEXT_BUILDER,
        frozen=True,
    )
    tokens: List[TextToken]


class AgentToolArrayBuilderArgumentProperties(BaseCfg):
    """Agent array builder argument properties model."""

    variant: Literal[AgentToolArgumentPropertiesVariant.ARRAY_BUILDER] = Field(
        default=AgentToolArgumentPropertiesVariant.ARRAY_BUILDER,
        frozen=True,
    )


class AgentToolObjectBuilderArgumentProperties(BaseCfg):
    """Agent object builder argument properties model.

    A marker on an object argument: each of its properties carries its own
    argument properties.
    """

    variant: Literal[AgentToolArgumentPropertiesVariant.OBJECT_BUILDER] = Field(
        default=AgentToolArgumentPropertiesVariant.OBJECT_BUILDER,
        frozen=True,
    )


AgentToolArgumentProperties = Annotated[
    Union[
        AgentToolStaticArgumentProperties,
        AgentToolArgumentArgumentProperties,
        AgentToolTextBuilderArgumentProperties,
        AgentToolArrayBuilderArgumentProperties,
        AgentToolObjectBuilderArgumentProperties,
    ],
    Field(discriminator="variant"),
    _case_insensitive_enum_validator("variant", AgentToolArgumentPropertiesVariant),
]


class BaseResourceProperties(BaseCfg):
    """Base resource properties model."""

    example_calls: Optional[list[ExampleCall]] = Field(None, alias="exampleCalls")
    require_conversational_confirmation: bool = Field(
        default=False, alias="requireConversationalConfirmation"
    )


class AgentToolSettings(BaseCfg):
    """Agent tool settings model."""

    max_attempts: Optional[int] = Field(None, alias="maxAttempts")
    retry_delay: Optional[int] = Field(None, alias="retryDelay")
    timeout: Optional[int] = Field(None)


class BaseAgentResourceConfig(BaseCfg):
    """Base agent resource configuration model."""

    name: str
    description: str
    is_enabled: bool = Field(default=True, alias="isEnabled")
    # NOTE: this is the union discriminator; don't attach validators here.
    resource_type: Literal[
        AgentResourceType.TOOL,
        AgentResourceType.CONTEXT,
        AgentResourceType.ESCALATION,
        AgentResourceType.MCP,
        AgentResourceType.A2A,
        AgentResourceType.UNKNOWN,
    ] = Field(alias="$resourceType")


class AgentUnknownResourceConfig(BaseAgentResourceConfig):
    """Fallback for unknown or future resource types."""

    resource_type: Literal[AgentResourceType.UNKNOWN] = Field(
        alias="$resourceType", default=AgentResourceType.UNKNOWN, frozen=True
    )


class AgentContextQuerySetting(BaseCfg):
    """Agent context query setting model."""

    value: str | None = Field(default=None)
    description: str | None = Field(default=None)
    variant: AgentToolArgumentPropertiesVariant | None = Field(default=None)


class AgentContextValueSetting(BaseCfg):
    """Agent context value setting model."""

    value: Any = Field(...)


class DeepRagCitationModeSetting(BaseCfg):
    """DeepRAG citation mode setting model."""

    value: CitationMode = Field(...)


class DeepRagFileExtensionSetting(BaseCfg):
    """DeepRAG file extension setting model."""

    value: DeepRagFileExtension = Field(...)


class BatchTransformFileExtensionSetting(BaseCfg):
    """Batch Transform file extension setting model."""

    value: BatchTransformFileExtension = Field(...)


class BatchTransformWebSearchGroundingSetting(BaseCfg):
    """DeepRAG file extension setting model."""

    value: BatchTransformWebSearchGrounding = Field(...)


class AgentContextOutputColumn(BaseCfg):
    """Agent context output column model."""

    name: str = Field(...)
    description: Optional[str] = Field(None)


class AgentContextSettings(BaseCfg):
    """Agent context settings model."""

    result_count: int = Field(alias="resultCount")
    # Allow Unknown explicitly so we can serialize deterministically
    retrieval_mode: AgentContextRetrievalMode = Field(alias="retrievalMode")
    threshold: float = Field(default=0)
    query: AgentContextQuerySetting = Field(
        default_factory=lambda: AgentContextQuerySetting(
            variant=AgentToolArgumentPropertiesVariant.DYNAMIC
        )
    )
    folder_path_prefix: Optional[AgentContextQuerySetting] = Field(
        None, alias="folderPathPrefix"
    )
    file_extension: Optional[AgentContextValueSetting] = Field(
        None, alias="fileExtension"
    )
    citation_mode: Optional[AgentContextValueSetting] = Field(
        None, alias="citationMode"
    )
    web_search_grounding: Optional[AgentContextValueSetting] = Field(
        None, alias="webSearchGrounding"
    )
    output_columns: Optional[List[AgentContextOutputColumn]] = Field(
        None, alias="outputColumns"
    )
    search_during_ingestion: bool = Field(
        default=False,
        alias="searchDuringIngestion",
        description=(
            "Allow the agent to query this index while an ingestion is still in "
            "progress, returning results from the documents indexed so far. When "
            "False, a search against an ingesting index fails instead."
        ),
    )


class AgentContextResourceConfig(BaseAgentResourceConfig):
    """Agent context resource configuration model."""

    resource_type: Literal[AgentResourceType.CONTEXT] = Field(
        alias="$resourceType", default=AgentResourceType.CONTEXT, frozen=True
    )
    context_type: Optional[AgentContextType] = Field(None, alias="contextType")
    folder_path: Optional[str] = Field(None, alias="folderPath")
    index_name: Optional[str] = Field(None, alias="indexName")
    settings: Optional[AgentContextSettings] = Field(
        None, description="Context settings"
    )
    entity_set: Optional[List[DataFabricEntityItem]] = Field(None, alias="entitySet")
    ontology_set: Optional[List[DataFabricOntologyItem]] = Field(
        None, alias="ontologySet"
    )
    argument_properties: Dict[str, AgentToolArgumentProperties] = Field(
        {}, alias="argumentProperties"
    )

    @property
    def is_datafabric(self) -> bool:
        """Check if this context is a Data Fabric entity set resource."""
        return self.context_type == AgentContextType.DATA_FABRIC_ENTITY_SET

    @property
    def is_datafabric_ontology(self) -> bool:
        """Check if this context is a Data Fabric ontology resource."""
        return self.context_type == AgentContextType.DATA_FABRIC_ONTOLOGY

    @property
    def datafabric_entity_identifiers(self) -> list[str]:
        """Extract entity identifiers from entitySet."""
        if self.entity_set:
            return [item.id for item in self.entity_set]
        return []


class AgentMcpTool(BaseCfg):
    """Agent MCP tool model."""

    name: str = Field(..., alias="name")
    description: str = Field(..., alias="description")
    input_schema: Dict[str, Any] = Field(..., alias="inputSchema")
    output_schema: Optional[Dict[str, Any]] = Field(None, alias="outputSchema")
    argument_properties: Dict[str, AgentToolArgumentProperties] = Field(
        {}, alias="argumentProperties"
    )


class DynamicToolsMode(str, CaseInsensitiveEnum):
    """Dynamic tools mode enumeration.

    Deprecated: kept for backwards compatibility with older ``agent.json`` files
    that still serialize the ``dynamicTools`` field. New code should use
    `ToolsConfiguration` (see ``AgentMcpResourceConfig.tools_configuration``).
    """

    NONE = "none"
    SCHEMA = "schema"
    ALL = "all"


class CachedToolsConfig(BaseCfg):
    """Cached tools configuration: use the tools saved in the agent definition snapshot.

    When ``refresh_schema_before_call`` is true, the live tool schema is fetched
    from the MCP server immediately before a tool is invoked. The agent still uses
    the cached schema to decide which tool to call; the fresh schema is applied only
    at invocation time.
    """

    type: Literal["cached"] = Field(default="cached", frozen=True)
    refresh_schema_before_call: bool = Field(
        default=True, alias="refreshSchemaBeforeCall"
    )


class DynamicToolsConfig(BaseCfg):
    """Dynamic tools configuration: fetch the tool list from the MCP server at runtime.

    When ``allow_all`` is true, every tool the server exposes is forwarded
    to the agent. When false, the live list is filtered by the snapshot's
    ``available_tools`` allowlist (live schemas, curated tool set).
    """

    type: Literal["dynamic"] = Field(default="dynamic", frozen=True)
    allow_all: bool = Field(alias="allowAll")


DiscoveryMode = Annotated[
    Union[CachedToolsConfig, DynamicToolsConfig],
    Field(discriminator="type"),
]


class ToolsConfiguration(BaseCfg):
    """Configuration describing how tools are sourced for an MCP resource."""

    discovery_mode: DiscoveryMode = Field(alias="discoveryMode")


class AgentMcpResourceConfig(BaseAgentResourceConfig):
    """Agent MCP resource configuration model."""

    resource_type: Literal[AgentResourceType.MCP] = Field(
        alias="$resourceType", default=AgentResourceType.MCP, frozen=True
    )
    folder_path: str = Field(alias="folderPath")
    slug: str = Field(..., alias="slug")
    available_tools: List[AgentMcpTool] = Field(..., alias="availableTools")
    tools_configuration: Optional[ToolsConfiguration] = Field(
        default=None, alias="toolsConfiguration"
    )


class AgentA2aResourceConfig(BaseAgentResourceConfig):
    """Agent A2A resource configuration model."""

    resource_type: Literal[AgentResourceType.A2A] = Field(
        alias="$resourceType", default=AgentResourceType.A2A, frozen=True
    )
    id: str
    slug: str = Field(..., alias="slug")
    folder_path: str = Field(alias="folderPath")
    cached_agent_card: Optional[Dict[str, Any]] = Field(
        default=None, alias="cachedAgentCard"
    )


_RECIPIENT_TYPE_NORMALIZED_MAP: Mapping[int | str, AgentEscalationRecipientType] = {
    1: AgentEscalationRecipientType.USER_ID,
    2: AgentEscalationRecipientType.GROUP_ID,
    3: AgentEscalationRecipientType.USER_EMAIL,
    4: AgentEscalationRecipientType.ASSET_USER_EMAIL,
    5: AgentEscalationRecipientType.GROUP_NAME,
    "staticgroupname": AgentEscalationRecipientType.GROUP_NAME,
    6: AgentEscalationRecipientType.ASSET_GROUP_NAME,
    7: AgentEscalationRecipientType.ARGUMENT_EMAIL,
    8: AgentEscalationRecipientType.ARGUMENT_GROUP_NAME,
    9: AgentEscalationRecipientType.WORKLOAD,
    10: AgentEscalationRecipientType.ROUND_ROBIN,
    11: AgentEscalationRecipientType.CUSTOM_ASSIGNEES,
}


def _normalize_recipient_type(recipient: Any) -> Any:
    """Normalize recipient type from integer or string to enum before discrimination."""
    if not isinstance(recipient, dict):
        return recipient
    recipient_type = recipient.get("type")

    normalized: AgentEscalationRecipientType | None = None
    if isinstance(recipient_type, int):
        normalized = _RECIPIENT_TYPE_NORMALIZED_MAP.get(recipient_type)
    elif isinstance(recipient_type, str):
        normalized = _RECIPIENT_TYPE_NORMALIZED_MAP.get(recipient_type.lower())
        if normalized is None:
            normalized = _match_enum_case_insensitive(
                AgentEscalationRecipientType, recipient_type
            )

    if normalized is not None:
        recipient["type"] = normalized.value

    return recipient


class BaseEscalationRecipient(BaseCfg):
    """Base class for escalation recipients."""

    type: Union[AgentEscalationRecipientType, str] = Field(..., alias="type")


class StandardRecipient(BaseEscalationRecipient):
    """Standard recipient with value field."""

    type: Literal[
        AgentEscalationRecipientType.USER_ID,
        AgentEscalationRecipientType.GROUP_ID,
        AgentEscalationRecipientType.USER_EMAIL,
        AgentEscalationRecipientType.GROUP_NAME,
    ] = Field(..., alias="type")
    value: str = Field(..., alias="value")
    display_name: Optional[str] = Field(default=None, alias="displayName")


class AssetRecipient(BaseEscalationRecipient):
    """Asset recipient with assetName and folderPath."""

    type: Literal[
        AgentEscalationRecipientType.ASSET_USER_EMAIL,
        AgentEscalationRecipientType.ASSET_GROUP_NAME,
    ] = Field(..., alias="type")
    asset_name: str = Field(..., alias="assetName")
    folder_path: str = Field(..., alias="folderPath")


class ArgumentEmailRecipient(BaseEscalationRecipient):
    """Argument email recipient resolved from a named input argument.

    The argument_path supports dot-notation for nested input fields (e.g. "user.email").
    """

    type: Literal[AgentEscalationRecipientType.ARGUMENT_EMAIL,] = Field(
        ..., alias="type"
    )
    argument_path: str = Field(..., alias="argumentName")


class ArgumentGroupNameRecipient(BaseEscalationRecipient):
    """Argument group name recipient resolved from a named input argument.

    The argument_path supports dot-notation for nested input fields (e.g. "team.groupName").
    """

    type: Literal[AgentEscalationRecipientType.ARGUMENT_GROUP_NAME,] = Field(
        ..., alias="type"
    )
    argument_path: str = Field(..., alias="argumentName")


class WorkloadRecipient(BaseEscalationRecipient):
    """Workload-based group assignment.

    The Action Center distributes tasks to the group member with the lightest workload.
    """

    type: Literal[AgentEscalationRecipientType.WORKLOAD,] = Field(..., alias="type")
    value: str = Field(..., alias="value")
    display_name: str = Field(..., alias="displayName")


class RoundRobinRecipient(BaseEscalationRecipient):
    """Round-robin group assignment.

    The Action Center cycles through group members in order on each new task.
    """

    type: Literal[AgentEscalationRecipientType.ROUND_ROBIN,] = Field(..., alias="type")
    value: str = Field(..., alias="value")
    display_name: str = Field(..., alias="displayName")


class CustomAssigneesRecipient(BaseEscalationRecipient):
    """Custom multi-user assignment.

    A channel can carry multiple instances, one per assignee email. All are passed
    to Action Center together using a Workload assignment criteria.
    """

    type: Literal[AgentEscalationRecipientType.CUSTOM_ASSIGNEES,] = Field(
        ..., alias="type"
    )
    value: str = Field(..., alias="value")
    display_name: Optional[str] = Field(default=None, alias="displayName")


class ToolOutputRecipient(BaseEscalationRecipient):
    """Recipient whose value is resolved at runtime from a named tool's output.

    Instead of a literal value entered at design time, this binding points at a
    field within a named tool's output. The runtime walks the agent's message
    history, finds the most recent ToolMessage matching `tool_name`, parses its
    content as JSON, and extracts `output_path` (a top-level field for v1).

    Only the assignment-criteria recipient types that accept a runtime-computed
    value are supported: USER_ID, GROUP_ID, WORKLOAD, ROUND_ROBIN,
    CUSTOM_ASSIGNEES. The asset/static/argument types do not participate in
    tool-output binding (they have their own design-time resolution rules).
    """

    type: Literal[
        AgentEscalationRecipientType.USER_ID,
        AgentEscalationRecipientType.GROUP_ID,
        AgentEscalationRecipientType.WORKLOAD,
        AgentEscalationRecipientType.ROUND_ROBIN,
        AgentEscalationRecipientType.CUSTOM_ASSIGNEES,
    ] = Field(..., alias="type")
    source: Literal["toolOutput"] = Field(..., alias="source")
    tool_name: str = Field(..., alias="toolName")
    output_path: str = Field(..., alias="outputPath")


# ──────────────────────────────────────────────────────────────────────────────
# AgentEscalationRecipient — Union ordering & invariants
# ──────────────────────────────────────────────────────────────────────────────
# Pydantic evaluates Union members left-to-right and stops at the first
# successful match, so member order determines which class a payload resolves
# to when multiple members share the same `type` value (e.g. WORKLOAD is valid
# on both WorkloadRecipient and ToolOutputRecipient).
#
# How dispatching works:
#   - Payload with `source: "toolOutput"` → matches ToolOutputRecipient
#     (it is the only class declaring `source` as a required Literal field).
#   - Payload without `source` → ToolOutputRecipient validation fails
#     (`source` missing), so it falls through to the literal class below
#     that owns its `type`.
#
# Why we don't use `Field(discriminator="type")`:
#   The `type` values are NOT unique across the Union — both WorkloadRecipient
#   and ToolOutputRecipient declare `type=WORKLOAD`, same for the other
#   tool-output-capable criteria. A typed discriminator requires unique
#   discriminator values across members, which this union violates by design.
#
# Critical invariants (any of these breaking causes silent mis-typing):
#   1. ToolOutputRecipient remains the FIRST member of the Union.
#   2. ToolOutputRecipient.source remains a required `Literal["toolOutput"]`
#      (NOT `Optional`, NOT a default value).
#   3. No literal class below it gains an optional `source` field.
AgentEscalationRecipient = Annotated[
    Union[
        ToolOutputRecipient,
        StandardRecipient,
        AssetRecipient,
        ArgumentEmailRecipient,
        ArgumentGroupNameRecipient,
        WorkloadRecipient,
        RoundRobinRecipient,
        CustomAssigneesRecipient,
    ],
    BeforeValidator(_normalize_recipient_type),
]


class TaskTitleType(str, CaseInsensitiveEnum):
    """Task title type enumeration."""

    DYNAMIC = "dynamic"
    TEXT_BUILDER = "textBuilder"


class BaseTaskTitle(BaseCfg):
    """Base class for task titles."""

    type: Union[TaskTitleType, str] = Field(..., alias="type")


class DynamicTaskTitle(BaseTaskTitle):
    """Dynamic task title with argument path."""

    type: Literal[TaskTitleType.DYNAMIC] = Field(..., alias="type")
    argument_path: str = Field(..., alias="argumentPath")


class TextBuilderTaskTitle(BaseTaskTitle):
    """Text builder task title with tokens."""

    type: Literal[TaskTitleType.TEXT_BUILDER] = Field(..., alias="type")
    tokens: List[TextToken]


TaskTitle = Annotated[
    Union[DynamicTaskTitle, TextBuilderTaskTitle],
    Field(discriminator="type"),
]


def _resolve_task_title(v: Any) -> Any:
    """Resolve taskTitleV2 and taskTitle into a single task_title field."""
    if not isinstance(v, dict):
        return v

    task_title_v2 = v.get("taskTitleV2")
    task_title = v.get("taskTitle")

    # Priority 1: Use taskTitleV2 if present
    if task_title_v2 is not None:
        task_title_type = task_title_v2.get("type")
        if task_title_type is not None:
            normalized_type = _match_enum_case_insensitive(
                TaskTitleType, task_title_type
            )
            if normalized_type is not None:
                task_title_v2["type"] = normalized_type.value
        v["taskTitle"] = task_title_v2
        v.pop("taskTitleV2")
    # Priority 2: Use taskTitle if present (legacy string support)
    elif task_title is not None:
        pass
    else:
        v["taskTitle"] = "Escalation Task"
    return v


class BaseEscalationChannelProperties(BaseResourceProperties):
    """Fields shared by every escalation channel's properties."""

    is_actionable_message_enabled: Optional[bool] = Field(
        None, alias="isActionableMessageEnabled"
    )
    actionable_message_meta_data: Optional[Any] = Field(
        None, alias="actionableMessageMetaData"
    )


class AgentEscalationChannelProperties(BaseEscalationChannelProperties):
    """Action Center app-task channel properties (channel type ``actionCenter``)."""

    app_name: str | None = Field(default=None, alias="appName")
    app_version: int = Field(..., alias="appVersion")
    folder_name: Optional[str] = Field(None, alias="folderName")
    resource_key: str | None = Field(default=None, alias="resourceKey")


class AgentQuickFormChannelProperties(BaseEscalationChannelProperties):
    """Quick Form channel properties (channel type ``actionCenterQuickForm``)."""

    form_schema: Dict[str, Any] = Field(..., alias="schema")

    @property
    def schema_id(self) -> str | None:
        """Return the schema id nested inside the form schema body."""
        return self.form_schema.get("schemaId")


class BaseAgentEscalationChannel(BaseCfg):
    """Fields shared by every escalation channel variant."""

    id: Optional[str] = Field(None, alias="id")
    name: str = Field(..., alias="name")
    description: str = Field(..., alias="description")
    input_schema: Dict[str, Any] = Field(..., alias="inputSchema")
    output_schema: Dict[str, Any] = Field(EMPTY_SCHEMA, alias="outputSchema")
    argument_properties: Dict[str, AgentToolArgumentProperties] = Field(
        {}, alias="argumentProperties"
    )
    outcome_mapping: Optional[Dict[str, str]] = Field(None, alias="outcomeMapping")
    recipients: List[AgentEscalationRecipient] = Field(..., alias="recipients")
    task_title: Optional[Union[str, TaskTitle]] = Field(
        default="Escalation Task", alias="taskTitle"
    )
    priority: Optional[str] = None
    labels: List[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _apply_task_title_resolution(cls, v: Any) -> Any:
        """Apply task title resolution."""
        return _resolve_task_title(v)


class AgentEscalationChannel(BaseAgentEscalationChannel):
    """Action Center app-task escalation channel (channel type ``actionCenter``)."""

    type: Literal[AgentEscalationChannelType.ACTION_CENTER] = Field(
        default=AgentEscalationChannelType.ACTION_CENTER, alias="type"
    )
    properties: AgentEscalationChannelProperties = Field(..., alias="properties")


class AgentQuickFormEscalationChannel(BaseAgentEscalationChannel):
    """Quick Form escalation channel; FormLib schema lives in ``properties.form_schema``."""

    type: Literal[AgentEscalationChannelType.ACTION_CENTER_QUICK_FORM] = Field(
        default=AgentEscalationChannelType.ACTION_CENTER_QUICK_FORM, alias="type"
    )
    properties: AgentQuickFormChannelProperties = Field(..., alias="properties")


EscalationChannel = Annotated[
    Union[
        AgentEscalationChannel,
        AgentQuickFormEscalationChannel,
    ],
    Field(discriminator="type"),
    _case_insensitive_enum_validator("type", AgentEscalationChannelType),
]


class AgentEscalationResourceConfig(BaseAgentResourceConfig):
    """Agent escalation resource configuration model."""

    id: Optional[str] = Field(None, alias="id")
    resource_type: Literal[AgentResourceType.ESCALATION] = Field(
        alias="$resourceType", default=AgentResourceType.ESCALATION, frozen=True
    )
    channels: List[EscalationChannel] = Field(alias="channels")
    is_agent_memory_enabled: bool = Field(default=False, alias="isAgentMemoryEnabled")
    escalation_type: Literal[0] = Field(default=0, alias="escalationType")


class AgentIxpVsEscalationProperties(BaseCfg):
    """VS escalation properties model."""

    ixp_tool_id: str = Field(..., alias="ixpToolId")
    storage_bucket_name: str = Field(..., alias="storageBucketName")
    storage_bucket_folder_path: str = Field(..., alias="storageBucketFolderPath")


class AgentIxpVsEscalationResourceConfig(BaseAgentResourceConfig):
    """VS Agent escalation resource configuration model (escalationType=1)."""

    id: Optional[str] = Field(None, alias="id")
    resource_type: Literal[AgentResourceType.ESCALATION] = Field(
        alias="$resourceType", default=AgentResourceType.ESCALATION, frozen=True
    )
    channels: List[EscalationChannel] = Field(alias="channels")
    is_agent_memory_enabled: bool = Field(default=False, alias="isAgentMemoryEnabled")
    escalation_type: Literal[1] = Field(default=1, alias="escalationType")
    vs_escalation_properties: AgentIxpVsEscalationProperties = Field(
        ..., alias="vsEscalationProperties"
    )


class BaseAgentToolResourceConfig(BaseAgentResourceConfig):
    """Base agent tool resource configuration model."""

    resource_type: Literal[AgentResourceType.TOOL] = Field(
        alias="$resourceType", default=AgentResourceType.TOOL, frozen=True
    )
    input_schema: Dict[str, Any] = Field(..., alias="inputSchema")


class AgentProcessToolProperties(BaseResourceProperties):
    """Agent process tool properties model."""

    folder_path: Optional[str] = Field(None, alias="folderPath")
    process_name: Optional[str] = Field(None, alias="processName")
    entry_point_path: Optional[str] = Field(None, alias="entryPointPath")


class AgentProcessToolResourceConfig(BaseAgentToolResourceConfig):
    """Agent process tool resource configuration model."""

    type: Literal[
        AgentToolType.AGENT,
        AgentToolType.PROCESS,
        AgentToolType.API,
        AgentToolType.PROCESS_ORCHESTRATION,
        AgentToolType.FLOW,
        AgentToolType.FUNCTION,
    ]
    output_schema: Dict[str, Any] = Field(EMPTY_SCHEMA, alias="outputSchema")
    properties: AgentProcessToolProperties
    settings: AgentToolSettings = Field(default_factory=AgentToolSettings)
    arguments: Dict[str, Any] = Field(default_factory=dict)
    argument_properties: Dict[str, AgentToolArgumentProperties] = Field(
        {}, alias="argumentProperties"
    )


class AgentConversationalAgentToolProperties(BaseResourceProperties):
    """Conversational agent tool properties model."""

    # Optional so a record missing it loads; the runtime reports it at call time.
    process_name: Optional[str] = Field(None, alias="processName")
    folder_path: Optional[str] = Field(None, alias="folderPath")
    cached_agent_card: Optional[Dict[str, Any]] = Field(None, alias="cachedAgentCard")


class AgentConversationalAgentToolSettings(AgentToolSettings):
    """Conversational agent tool settings model."""

    # Absent (None) means "single": the tool keeps one ongoing conversation.
    conversation_mode: Literal["single", "multiple"] | None = Field(
        None, alias="conversationMode"
    )
    run_in_background: bool | None = Field(None, alias="runInBackground")

    @field_validator("conversation_mode", mode="before")
    @classmethod
    def _ignore_unknown_conversation_mode(cls, value: Any) -> Any:
        """Read a mode this version does not know as absent, like an unknown tool type."""
        if isinstance(value, str) and value not in ("single", "multiple"):
            logger.warning("Ignoring unknown conversationMode %r", value)
            return None
        return value


class AgentConversationalAgentToolResourceConfig(BaseAgentToolResourceConfig):
    """Conversational agent tool resource configuration model.

    Kept separate from ``AgentProcessToolResourceConfig`` so it is never routed to
    the job-start path; the runtime calls it as an A2A agent.
    """

    type: Literal[AgentToolType.CONVERSATIONAL_AGENT]
    output_schema: Dict[str, Any] = Field(EMPTY_SCHEMA, alias="outputSchema")
    properties: AgentConversationalAgentToolProperties
    settings: AgentConversationalAgentToolSettings = Field(
        default_factory=AgentConversationalAgentToolSettings
    )


class AgentIxpExtractionToolProperties(BaseResourceProperties):
    """Agent process tool properties model."""

    project_name: str | None = Field(None, alias="projectName")
    version_tag: str | None = Field(None, alias="versionTag")


class AgentIxpExtractionResourceConfig(BaseAgentToolResourceConfig):
    """Agent ixp extraction tool resource configuration model."""

    type: Literal[AgentToolType.IXP] = AgentToolType.IXP
    output_schema: dict[str, Any] = Field(EMPTY_SCHEMA, alias="outputSchema")
    settings: AgentToolSettings = Field(default_factory=AgentToolSettings)
    properties: AgentIxpExtractionToolProperties


class AgentIntegrationToolParameter(BaseCfg):
    """Agent integration tool parameter model."""

    name: str = Field(..., alias="name")
    type: str = Field(..., alias="type")
    value: Optional[Any] = Field(None, alias="value")
    field_location: str = Field(..., alias="fieldLocation")

    # Optional metadata
    display_name: Optional[str] = Field(None, alias="displayName")
    display_value: Optional[str] = Field(None, alias="displayValue")
    description: Optional[str] = Field(None, alias="description")
    position: Optional[str] = Field(None, alias="position")
    field_variant: Optional[str] = Field(None, alias="fieldVariant")
    dynamic: Optional[bool] = Field(None, alias="dynamic")
    is_cascading: Optional[bool] = Field(None, alias="isCascading")
    sort_order: Optional[int] = Field(None, alias="sortOrder")
    required: Optional[bool] = Field(None, alias="required")


class AgentIntegrationToolProperties(BaseResourceProperties):
    """Agent integration tool properties model."""

    tool_path: str = Field(..., alias="toolPath")
    object_name: str = Field(..., alias="objectName")
    tool_display_name: str = Field(..., alias="toolDisplayName")
    tool_description: str = Field(..., alias="toolDescription")
    method: str = Field(..., alias="method")
    connection: Connection = Field(..., alias="connection")
    body_structure: Optional[dict[str, Any]] = Field(None, alias="bodyStructure")
    parameters: List[AgentIntegrationToolParameter] = Field(
        default_factory=list, alias="parameters"
    )


class AgentInternalAnalyzeFilesToolProperties(BaseResourceProperties):
    """Agent internal analyze files tool properties model."""

    tool_type: Literal[AgentInternalToolType.ANALYZE_FILES] = Field(
        alias="toolType", default=AgentInternalToolType.ANALYZE_FILES, frozen=True
    )


class AgentInternalDeepRagToolProperties(BaseResourceProperties):
    """Agent internal DeepRAG tool properties model."""

    tool_type: Literal[AgentInternalToolType.DEEP_RAG] = Field(
        alias="toolType", default=AgentInternalToolType.DEEP_RAG, frozen=True
    )
    settings: AgentInternalDeepRagSettings = Field(..., alias="settings")


class AgentInternalBatchTransformToolProperties(BaseResourceProperties):
    """Agent internal Batch Tranform tool properties model."""

    tool_type: Literal[AgentInternalToolType.BATCH_TRANSFORM] = Field(
        alias="toolType", default=AgentInternalToolType.BATCH_TRANSFORM, frozen=True
    )
    settings: AgentInternalBatchTransformSettings = Field(..., alias="settings")


class AgentInternalHttpRequestToolProperties(BaseResourceProperties):
    """Agent internal http request tool properties model."""

    tool_type: Literal[AgentInternalToolType.HTTP_REQUEST] = Field(
        alias="toolType", default=AgentInternalToolType.HTTP_REQUEST, frozen=True
    )


class AgentInternalCreateFileToolProperties(BaseResourceProperties):
    """Agent internal create file tool properties model."""

    tool_type: Literal[AgentInternalToolType.CREATE_FILE] = Field(
        alias="toolType", default=AgentInternalToolType.CREATE_FILE, frozen=True
    )


class AgentInternalClassifierToolProperties(BaseResourceProperties):
    """Agent internal classifier tool properties model."""

    tool_type: Literal[AgentInternalToolType.CLASSIFIER] = Field(
        alias="toolType", default=AgentInternalToolType.CLASSIFIER, frozen=True
    )
    settings: AgentInternalClassifierSettings = Field(..., alias="settings")


AgentInternalToolProperties = Annotated[
    Union[
        AgentInternalAnalyzeFilesToolProperties,
        AgentInternalDeepRagToolProperties,
        AgentInternalBatchTransformToolProperties,
        AgentInternalHttpRequestToolProperties,
        AgentInternalCreateFileToolProperties,
        AgentInternalClassifierToolProperties,
    ],
    Field(discriminator="tool_type"),
    _case_insensitive_enum_validator("tool_type", AgentInternalToolType, "toolType"),
]


class AgentInternalDeepRagSettings(BaseCfg):
    """Agent internal DeepRAG tool settings model."""

    context_type: str = Field(..., alias="contextType")
    query: AgentContextQuerySetting = Field(...)
    folder_path_prefix: AgentContextQuerySetting | None = Field(
        default=None, alias="folderPathPrefix"
    )
    citation_mode: DeepRagCitationModeSetting = Field(..., alias="citationMode")
    file_extension: DeepRagFileExtensionSetting = Field(..., alias="fileExtension")


class AgentInternalBatchTransformSettings(BaseCfg):
    """Agent internal Batch Transform tool settings model."""

    context_type: str = Field(..., alias="contextType")
    query: AgentContextQuerySetting = Field(...)
    folder_path_prefix: AgentContextQuerySetting | None = Field(
        default=None, alias="folderPathPrefix"
    )
    file_extension: BatchTransformFileExtensionSetting = Field(
        ..., alias="fileExtension"
    )
    output_columns: List[AgentContextOutputColumn] = Field(..., alias="outputColumns")
    web_search_grounding: BatchTransformWebSearchGroundingSetting = Field(
        ..., alias="webSearchGrounding"
    )


# Question names are the keys of the answers in the tool output, for every provider.
CLASSIFIER_QUESTION_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"


class ClassifierProvider(str, CaseInsensitiveEnum):
    """The classification API a classifier tool calls, implied by its model."""

    TYPESAFE = "typesafe"  # TypeSafe AI's Jev models
    OPENAI = "openai"  # OpenAI's Decisions API


class BaseClassifierQuestion(BaseCfg):
    """Common fields of a classifier question.

    A question carries only the fields of its provider and type: ``foreign_fields``
    lists the fields of the other types (and of the other provider) it rejects.
    """

    foreign_fields: ClassVar[tuple[str, ...]] = ()

    name: str = Field(..., pattern=CLASSIFIER_QUESTION_NAME_PATTERN)
    instructions: str = Field(..., min_length=1)

    @model_validator(mode="after")
    def _only_own_fields(self) -> "BaseClassifierQuestion":
        extra = self.model_extra or {}
        present = [f for f in self.foreign_fields if extra.get(f) is not None]
        if present:
            raise ValueError(
                f"Question '{self.name}' cannot have {' or '.join(present)}"
            )
        return self


# --- Jev (TypeSafe) questions ---


class JevQuestionType(str, CaseInsensitiveEnum):
    """Jev question type enumeration (matches TypeSafe's question types)."""

    CHOICE = "choice"
    SCORE = "score"
    NOUL = "noul"


class JevChoiceOption(BaseCfg):
    """An option of a Jev choice question."""

    name: str = Field(..., min_length=1)
    description: Optional[str] = Field(None)


class JevChoiceQuestion(BaseClassifierQuestion):
    """Jev question selecting one of a set of options."""

    foreign_fields: ClassVar[tuple[str, ...]] = ("levels", "criteria", "choices")

    type: Literal[JevQuestionType.CHOICE] = JevQuestionType.CHOICE
    options: List[JevChoiceOption] = Field(..., min_length=2, max_length=255)

    @model_validator(mode="after")
    def _unique_option_names(self) -> "JevChoiceQuestion":
        names = [option.name for option in self.options]
        if len(names) != len(set(names)):
            raise ValueError(f"Question '{self.name}' has duplicate option names")
        return self


class JevScoreQuestion(BaseClassifierQuestion):
    """Jev question placing the input on an ordered scale of levels."""

    foreign_fields: ClassVar[tuple[str, ...]] = ("options", "criteria", "choices")

    type: Literal[JevQuestionType.SCORE] = JevQuestionType.SCORE
    levels: List[Annotated[str, Field(min_length=1)]] = Field(
        ..., min_length=2, max_length=10
    )


class JevNoulCriteria(BaseModel):
    """What counts as a true and as a false answer to a Jev noul question."""

    model_config = ConfigDict(extra="forbid")

    true: Optional[str] = Field(None)
    false: Optional[str] = Field(None)


class JevNoulQuestion(BaseClassifierQuestion):
    """Jev yes/no question answered with a probability."""

    foreign_fields: ClassVar[tuple[str, ...]] = ("options", "levels", "choices")

    type: Literal[JevQuestionType.NOUL] = JevQuestionType.NOUL
    criteria: Optional[JevNoulCriteria] = Field(None)


JevQuestion = Annotated[
    Union[JevChoiceQuestion, JevScoreQuestion, JevNoulQuestion],
    Field(discriminator="type"),
    _case_insensitive_enum_validator("type", JevQuestionType),
]


# --- OpenAI Decisions questions (matches the Decisions API request) ---


class DecisionsQuestionType(str, CaseInsensitiveEnum):
    """OpenAI Decisions question type enumeration."""

    CHOICE = "choice"
    SCORE = "score"
    PREDICATE = "predicate"


class DecisionsChoice(BaseCfg):
    """A choice of a Decisions choice question."""

    value: str = Field(..., min_length=1)
    description: Optional[str] = Field(None)


class DecisionsScoreLevel(BaseCfg):
    """A level of a Decisions score question."""

    label: str = Field(..., min_length=1)
    description: Optional[str] = Field(None)


class DecisionsChoiceQuestion(BaseClassifierQuestion):
    """Decisions question selecting one of a set of choices."""

    foreign_fields: ClassVar[tuple[str, ...]] = ("levels", "options", "criteria")

    type: Literal[DecisionsQuestionType.CHOICE] = DecisionsQuestionType.CHOICE
    choices: List[DecisionsChoice] = Field(..., min_length=2)

    @model_validator(mode="after")
    def _unique_choice_values(self) -> "DecisionsChoiceQuestion":
        values = [choice.value for choice in self.choices]
        if len(values) != len(set(values)):
            raise ValueError(f"Question '{self.name}' has duplicate choice values")
        return self


class DecisionsScoreQuestion(BaseClassifierQuestion):
    """Decisions question placing the input on levels ordered lowest to highest."""

    foreign_fields: ClassVar[tuple[str, ...]] = ("choices", "options", "criteria")

    type: Literal[DecisionsQuestionType.SCORE] = DecisionsQuestionType.SCORE
    levels: List[DecisionsScoreLevel] = Field(..., min_length=2)


class DecisionsPredicateQuestion(BaseClassifierQuestion):
    """Decisions question estimating the probability that a condition is true."""

    foreign_fields: ClassVar[tuple[str, ...]] = (
        "choices",
        "levels",
        "options",
        "criteria",
    )

    type: Literal[DecisionsQuestionType.PREDICATE] = DecisionsQuestionType.PREDICATE


DecisionsQuestion = Annotated[
    Union[DecisionsChoiceQuestion, DecisionsScoreQuestion, DecisionsPredicateQuestion],
    Field(discriminator="type"),
    _case_insensitive_enum_validator("type", DecisionsQuestionType),
]

ClassifierQuestion = Union[JevQuestion, DecisionsQuestion]


class AgentInternalClassifierSettings(BaseCfg):
    """Agent internal classifier tool settings model.

    Only the configuration that is never a call argument: the input and the
    ``questions`` the tool sends are declared in the resource's ``inputSchema``
    and supplied through its ``argumentProperties``, in the shapes of the
    provider. The provider and the model are required: there is no default.
    """

    provider: ClassifierProvider = Field(...)
    model: str = Field(..., min_length=1)


class AgentIntegrationToolResourceConfig(BaseAgentToolResourceConfig):
    """Agent integration tool resource configuration model."""

    type: Literal[AgentToolType.INTEGRATION] = AgentToolType.INTEGRATION
    properties: AgentIntegrationToolProperties
    settings: Optional[AgentToolSettings] = Field(None)
    arguments: Optional[Dict[str, Any]] = Field(default_factory=dict)
    # is output schemas were only recently added so they will be missing in some resources
    output_schema: Optional[Dict[str, Any]] = Field(None, alias="outputSchema")


class AgentInternalToolResourceConfig(BaseAgentToolResourceConfig):
    """Agent internal tool resource configuration model."""

    type: Literal[AgentToolType.INTERNAL] = AgentToolType.INTERNAL
    properties: AgentInternalToolProperties
    settings: Optional[AgentToolSettings] = Field(None)
    arguments: Optional[Dict[str, Any]] = Field(default_factory=dict)
    output_schema: Dict[str, Any] = Field(EMPTY_SCHEMA, alias="outputSchema")
    argument_properties: Dict[str, AgentToolArgumentProperties] = Field(
        {}, alias="argumentProperties"
    )


class AgentClientSideToolResourceConfig(BaseAgentToolResourceConfig):
    """Resource config for client-side tools executed by the client SDK."""

    type: Literal[AgentToolType.CLIENT_SIDE] = AgentToolType.CLIENT_SIDE
    properties: BaseResourceProperties = Field(default_factory=BaseResourceProperties)
    output_schema: Optional[Dict[str, Any]] = Field(None, alias="outputSchema")
    arguments: Optional[Dict[str, Any]] = Field(default_factory=dict)


class AgentBusinessRuleToolProperties(BaseResourceProperties):
    """Agent business rule tool properties model.

    ``entry_point_path`` names a decision by id and is design-time only; ``decision_names`` is
    what the evaluate call sends. Absent ``version`` means the rule's default version.
    """

    business_rule_name: Optional[str] = Field(None, alias="businessRuleName")
    folder_path: Optional[str] = Field(None, alias="folderPath")
    entry_point_path: Optional[str] = Field(None, alias="entryPointPath")
    decision_names: Optional[List[str]] = Field(None, alias="decisionNames")
    version: Optional[str] = Field(None, alias="version")


class AgentBusinessRuleToolSettings(BaseCfg):
    """Business rule tool settings: a timeout only, as there is no job to retry.

    Fractional, because the storage contract declares the timeout as a number: an int here
    rejects ``0.5`` and fails validation for the whole agent, not just the tool.
    """

    timeout: Optional[float] = Field(None)


class AgentBusinessRuleToolResourceConfig(BaseAgentToolResourceConfig):
    """Agent business rule tool resource configuration model.

    Standalone, not part of ``AgentProcessToolResourceConfig``: the runtime evaluates the rule
    through the Business Rules API rather than starting a job, so it has no job-retry settings.
    """

    type: Literal[AgentToolType.BUSINESS_RULE] = AgentToolType.BUSINESS_RULE
    output_schema: Dict[str, Any] = Field(EMPTY_SCHEMA, alias="outputSchema")
    properties: AgentBusinessRuleToolProperties
    settings: AgentBusinessRuleToolSettings = Field(
        default_factory=AgentBusinessRuleToolSettings
    )
    arguments: Dict[str, Any] = Field(default_factory=dict)
    argument_properties: Dict[str, AgentToolArgumentProperties] = Field(
        {}, alias="argumentProperties"
    )


class AgentUnknownToolResourceConfig(BaseAgentToolResourceConfig):
    """Fallback for unknown tool types (parent normalizer sets type='Unknown')."""

    type: Literal[AgentToolType.UNKNOWN] = AgentToolType.UNKNOWN
    arguments: Optional[Dict[str, Any]] = Field(default_factory=dict)


ToolResourceConfig = Annotated[
    Union[
        AgentProcessToolResourceConfig,
        AgentConversationalAgentToolResourceConfig,
        AgentIntegrationToolResourceConfig,
        AgentInternalToolResourceConfig,
        AgentIxpExtractionResourceConfig,
        AgentClientSideToolResourceConfig,
        AgentBusinessRuleToolResourceConfig,
        AgentUnknownToolResourceConfig,  # when parent sets type="Unknown"
    ],
    Field(discriminator="type"),
]


EscalationResourceConfig = Annotated[
    Union[
        Annotated[AgentEscalationResourceConfig, Tag(0)],
        Annotated[AgentIxpVsEscalationResourceConfig, Tag(1)],
    ],
    Discriminator(lambda v: v.get("escalation_type") or v.get("escalationType") or 0),
]

AgentResourceConfig = Annotated[
    Union[
        ToolResourceConfig,  # nested discrim on 'type'
        AgentContextResourceConfig,
        EscalationResourceConfig,  # nested discrim on 'escalation_type'
        AgentMcpResourceConfig,
        AgentA2aResourceConfig,
        AgentUnknownResourceConfig,  # when parent sets resource_type="Unknown"
    ],
    Field(discriminator="resource_type"),
]


class AgentGuardrailBlockAction(BaseModel):
    """Agent guardrail block action model."""

    action_type: Literal[AgentGuardrailActionType.BLOCK] = Field(
        alias="$actionType", default=AgentGuardrailActionType.BLOCK, frozen=True
    )
    reason: str
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentGuardrailFailAndRetryAction(BaseModel):
    """Agent guardrail fail and retry action model.

    A blocked tool input goes back to the model as a failed tool call. The run ends
    at ``max_failed_attempts`` failed attempts.
    """

    action_type: Literal[AgentGuardrailActionType.FAIL_AND_RETRY] = Field(
        alias="$actionType",
        default=AgentGuardrailActionType.FAIL_AND_RETRY,
        frozen=True,
    )
    max_failed_attempts: int = Field(3, alias="maxFailedAttempts", ge=2, le=10)
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentGuardrailFilterAction(BaseModel):
    """Agent guardrail filter action model."""

    action_type: Literal[AgentGuardrailActionType.FILTER] = Field(
        alias="$actionType", default=AgentGuardrailActionType.FILTER, frozen=True
    )
    fields: List[FieldReference]
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentGuardrailSeverityLevel(str, CaseInsensitiveEnum):
    """Severity level enumeration."""

    ERROR = "Error"
    INFO = "Info"
    WARNING = "Warning"


class AgentGuardrailLogAction(BaseModel):
    """Agent guardrail log action model."""

    action_type: Literal[AgentGuardrailActionType.LOG] = Field(
        alias="$actionType", default=AgentGuardrailActionType.LOG, frozen=True
    )
    message: Optional[str] = Field(None, alias="message")
    severity_level: AgentGuardrailSeverityLevel = Field(alias="severityLevel")
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentGuardrailEscalateActionApp(BaseModel):
    """Agent guardrail escalate action app model."""

    id: Optional[str] = None
    version: int
    name: str
    folder_id: Optional[str] = Field(None, alias="folderId")
    folder_name: str = Field(alias="folderName")
    app_process_key: Optional[str] = Field(None, alias="appProcessKey")
    runtime: Optional[str] = None
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentGuardrailEscalateAction(BaseModel):
    """Agent guardrail escalate action model."""

    action_type: Literal[AgentGuardrailActionType.ESCALATE] = Field(
        alias="$actionType", default=AgentGuardrailActionType.ESCALATE, frozen=True
    )
    app: AgentGuardrailEscalateActionApp
    recipient: "AgentEscalationRecipient"  # forward ref ok
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentGuardrailUserConfirmationAction(BaseModel):
    """Agent guardrail user confirmation action model.

    A blocked tool input waits for the user to confirm or reject the call in the chat.
    """

    action_type: Literal[AgentGuardrailActionType.USER_CONFIRMATION] = Field(
        alias="$actionType",
        default=AgentGuardrailActionType.USER_CONFIRMATION,
        frozen=True,
    )
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentGuardrailUnknownAction(BaseModel):
    """Fallback for unknown guardrail actions."""

    action_type: Literal[AgentGuardrailActionType.UNKNOWN] = Field(
        alias="$actionType", default=AgentGuardrailActionType.UNKNOWN, frozen=True
    )
    # Accept arbitrary payload for forward-compat
    details: Optional[Dict[str, Any]] = None
    model_config = ConfigDict(populate_by_name=True, extra="allow")


GuardrailAction = Annotated[
    Union[
        AgentGuardrailBlockAction,
        AgentGuardrailFailAndRetryAction,
        AgentGuardrailFilterAction,
        AgentGuardrailLogAction,
        AgentGuardrailEscalateAction,
        AgentGuardrailUserConfirmationAction,
        AgentGuardrailUnknownAction,  # when parent sets $actionType="unknown"
    ],
    Field(discriminator="action_type"),
    _case_insensitive_enum_validator(
        "action_type", AgentGuardrailActionType, "$actionType"
    ),
]


class AgentBuiltInValidatorGuardrail(BuiltInValidatorGuardrail):
    """Agent built-in validator guardrail with action capabilities."""

    action: GuardrailAction = Field(
        ..., description="Action to take when guardrail is triggered"
    )

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )


class AgentWordOperator(str, CaseInsensitiveEnum):
    """Word operator enumeration."""

    CONTAINS = "contains"
    DOES_NOT_CONTAIN = "doesNotContain"
    DOES_NOT_END_WITH = "doesNotEndWith"
    DOES_NOT_EQUAL = "doesNotEqual"
    DOES_NOT_START_WITH = "doesNotStartWith"
    ENDS_WITH = "endsWith"
    EQUALS = "equals"
    IS_EMPTY = "isEmpty"
    IS_NOT_EMPTY = "isNotEmpty"
    MATCHES_REGEX = "matchesRegex"
    STARTS_WITH = "startsWith"


class AgentWordRule(BaseModel):
    """Word rule model."""

    rule_type: Literal["word"] = Field(alias="$ruleType")
    field_selector: AgentFieldSelector = Field(alias="fieldSelector")
    operator: AgentWordOperator
    value: str | None = None

    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentAllFieldsSelector(BaseModel):
    """All fields selector."""

    selector_type: Literal["all"] = Field(alias="$selectorType")

    model_config = ConfigDict(populate_by_name=True, extra="allow")


AgentFieldSelector = Annotated[
    AgentAllFieldsSelector | SpecificFieldsSelector,
    Field(discriminator="selector_type"),
]


class AgentNumberOperator(str, CaseInsensitiveEnum):
    """Number operator enumeration."""

    DOES_NOT_EQUAL = "doesNotEqual"
    EQUALS = "equals"
    GREATER_THAN = "greaterThan"
    GREATER_THAN_OR_EQUAL = "greaterThanOrEqual"
    LESS_THAN = "lessThan"
    LESS_THAN_OR_EQUAL = "lessThanOrEqual"


class AgentNumberRule(BaseModel):
    """Number rule model."""

    rule_type: Literal["number"] = Field(alias="$ruleType")
    field_selector: AgentFieldSelector = Field(alias="fieldSelector")
    operator: AgentNumberOperator
    value: float

    model_config = ConfigDict(populate_by_name=True, extra="allow")


class AgentBooleanOperator(str, CaseInsensitiveEnum):
    """Boolean operator enumeration."""

    EQUALS = "equals"


class AgentBooleanRule(BaseModel):
    """Boolean rule model."""

    rule_type: Literal["boolean"] = Field(alias="$ruleType")
    field_selector: AgentFieldSelector = Field(alias="fieldSelector")
    operator: AgentBooleanOperator
    value: bool

    model_config = ConfigDict(populate_by_name=True, extra="allow")


AgentRule = Annotated[
    AgentWordRule | AgentNumberRule | AgentBooleanRule | UniversalRule,
    Field(discriminator="rule_type"),
]


class AgentCustomGuardrail(BaseGuardrail):
    """Agent custom guardrail with action capabilities."""

    guardrail_type: Literal["custom"] = Field(alias="$guardrailType")
    rules: list[AgentRule]

    action: GuardrailAction = Field(
        ..., description="Action to take when guardrail is triggered"
    )

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )


class AgentUnknownGuardrail(BaseCfg):
    """Fallback wrapper for unknown guardrail kinds."""

    guardrail_type: Literal["unknown"] = Field(
        alias="$guardrailType", default="unknown", frozen=True
    )
    # store the original payload under 'raw' for round-trip/debug
    raw: Dict[str, Any]


AgentGuardrail = Annotated[
    Union[
        # known kinds from SDK
        AgentCustomGuardrail,
        AgentBuiltInValidatorGuardrail,
        # unknown kind fallback
        AgentUnknownGuardrail,
    ],
    Field(discriminator="guardrail_type"),
]


class AgentMetadata(BaseCfg):
    """Agent metadata model."""

    is_conversational: bool = Field(alias="isConversational")
    variant: Optional[AgentVariant] = Field(default=None, alias="variant")
    storage_version: str = Field(alias="storageVersion")


class AgentMessage(BaseCfg):
    """Agent message model."""

    role: AgentMessageRole
    content: str
    content_tokens: Optional[List[TextToken]] = Field(None, alias="contentTokens")


class AgentByomProperties(BaseCfg):
    """Agent byom properties model."""

    connection_id: str = Field(alias="connectionId")
    connector_key: str = Field(alias="connectorKey")


class ModelSettings(BaseCfg):
    """Provider-native model settings bag (``settings.modelSettings``).

    Keys are the target model's own parameter names, forwarded verbatim — no fixed
    schema; discovery is the source of truth for the shape.
    """


class AdvancedAgentBuiltInToolSettings(BaseCfg):
    """One built-in tool's entry in ``settings.advancedAgent.builtInTools``.

    ``enabled`` must be a real boolean; anything else fails this entry, and the
    caller drops it, which leaves the tool off. ``config`` is kept as a plain
    mapping, as written: no built-in tool takes settings yet, and the runtime
    logs and ignores them.
    """

    enabled: StrictBool = False
    config: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("config", mode="before")
    @classmethod
    def _ignore_malformed_config(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return value
        logger.warning(
            "Ignoring built-in tool config: expected an object, got %s",
            type(value).__name__,
        )
        return {}


class AdvancedAgentSettings(BaseCfg):
    """Advanced-agent settings model (``settings.advancedAgent``).

    ``built_in_tools`` holds the raw entries from agent.json; uipath-langchain
    resolves them into the tools to build. It is None when ``builtInTools`` is
    absent, null or not an object, which the runtime reads as the tool set from
    before the entries existed. An empty ``builtInTools`` is kept as an empty
    mapping, which turns every tool off except ``read_file``. Nothing here fails
    parsing of the agent definition: a malformed part
    is logged and ignored, and a tool entry that doesn't parse is dropped, which
    leaves that tool off.
    """

    built_in_tools: Optional[Dict[str, AdvancedAgentBuiltInToolSettings]] = Field(
        None, alias="builtInTools"
    )

    @field_validator("built_in_tools", mode="before")
    @classmethod
    def _drop_malformed_tools(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, dict):
            logger.warning(
                "Ignoring settings.advancedAgent.builtInTools: expected an object, got %s",
                type(value).__name__,
            )
            return None
        tools: Dict[str, AdvancedAgentBuiltInToolSettings] = {}
        for name, entry in value.items():
            try:
                tools[name] = AdvancedAgentBuiltInToolSettings.model_validate(entry)
            except ValidationError as exc:
                logger.warning(
                    "Ignoring built-in tool %r in settings.advancedAgent.builtInTools: %s",
                    name,
                    exc.errors(include_url=False),
                )
        return tools


class AdvancedSubagent(BaseCfg):
    """A subagent of an advanced-mode agent (``settings.subagents[]``).

    ``model`` absent means the parent agent's model; ``tools`` absent means every
    parent tool, while an explicit list names parent tool resource ids. An entry
    that doesn't parse is logged and dropped by ``AgentSettings``, so it never
    fails parsing of the agent definition.
    """

    id: str
    name: str
    description: str
    system_prompt: str | None = Field(None, alias="systemPrompt")
    model: str | None = None
    byom_properties: AgentByomProperties | None = Field(None, alias="byomProperties")
    mode: Literal["isolated", "fork"] = "isolated"
    tools: list[str] | None = None


class AgentSettings(BaseCfg):
    """Agent settings model."""

    engine: str
    model: str
    max_tokens: int = Field(..., alias="maxTokens")
    temperature: float
    byom_properties: Optional[AgentByomProperties] = Field(None, alias="byomProperties")
    max_iterations: Optional[int] = Field(None, alias="maxIterations")
    persona: Optional[str] = Field(None, alias="persona")
    model_settings: Optional[ModelSettings] = Field(None, alias="modelSettings")
    mode: str | None = None
    subagents: list[AdvancedSubagent] | None = None
    advanced_agent: Optional[AdvancedAgentSettings] = Field(None, alias="advancedAgent")

    @field_validator("subagents", mode="before")
    @classmethod
    def _drop_malformed_subagents(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, list):
            logger.warning(
                "Ignoring settings.subagents: expected a list, got %s",
                type(value).__name__,
            )
            return None
        subagents: List[AdvancedSubagent] = []
        for index, entry in enumerate(value):
            try:
                subagents.append(AdvancedSubagent.model_validate(entry))
            except ValidationError as exc:
                name = entry.get("name") if isinstance(entry, dict) else None
                logger.warning(
                    "Ignoring subagent %r at settings.subagents[%d]: %s",
                    name,
                    index,
                    exc.errors(include_url=False),
                )
        return subagents

    @field_validator("advanced_agent", mode="before")
    @classmethod
    def _ignore_malformed_advanced_agent(cls, value: Any) -> Any:
        if value is None or isinstance(value, (dict, AdvancedAgentSettings)):
            return value
        logger.warning(
            "Ignoring settings.advancedAgent: expected an object, got %s",
            type(value).__name__,
        )
        return None


class AgentDefinition(BaseModel):
    """Unified agent definition with parent-level normalization for guardrails and resources."""

    input_schema: Dict[str, Any] = Field(..., alias="inputSchema")
    output_schema: Dict[str, Any] = Field(..., alias="outputSchema")
    guardrails: Optional[List[AgentGuardrail]] = Field(None)

    id: Optional[str] = None
    name: Optional[str] = None
    metadata: Optional[AgentMetadata] = None
    messages: List[AgentMessage]

    version: str = "1.0.0"
    resources: List[AgentResourceConfig] = Field(default_factory=list)
    features: List[Any] = Field(default_factory=list)
    settings: AgentSettings

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )

    @property
    def is_conversational(self) -> bool:
        """Checks the settings.engine property to determine if the agent is conversational."""
        if hasattr(self, "metadata") and self.metadata:
            metadata = self.metadata
            if hasattr(metadata, "is_conversational"):
                return metadata.is_conversational
        return False

    @property
    def is_case_manager(self) -> bool:
        """Checks if the agent is a case manager agent."""
        if not self.metadata:
            return False
        return self.metadata.variant == AgentVariant.CASE_MANAGER

    @staticmethod
    def _normalize_guardrails(v: Dict[str, Any]) -> None:
        guards = v.get("guardrails")
        if not isinstance(guards, list):
            return

        normalized = []
        for g in guards:
            if not isinstance(g, dict):
                normalized.append(g)
                continue

            gt = g.get("$guardrailType") or g.get("guardrail_type")
            # Normalize to the expected discriminator values
            if isinstance(gt, str):
                gt_lower = gt.lower()
                if gt_lower == "custom":
                    g["$guardrailType"] = "custom"
                elif gt_lower == "builtinvalidator":
                    g["$guardrailType"] = "builtInValidator"
                else:
                    # Unknown guardrail type
                    normalized.append({"guardrail_type": "unknown", "raw": g})
                    continue
            else:
                # Non-string guardrail type
                normalized.append({"guardrail_type": "unknown", "raw": g})
                continue

            # Normalize the action if present
            action = g.get("action")
            if isinstance(action, dict):
                at = action.get("$actionType")
                if isinstance(at, str):
                    known = _match_enum_case_insensitive(AgentGuardrailActionType, at)
                    if known and known != AgentGuardrailActionType.UNKNOWN:
                        g["action"]["$actionType"] = known.value
                    else:
                        # Unknown action type
                        g["action"] = {"$actionType": "unknown", "details": action}
                else:
                    # Non-string action type
                    g["action"] = {"$actionType": "unknown", "details": action}

            normalized.append(g)

        v["guardrails"] = normalized

    @staticmethod
    def _normalize_resources(v: Dict[str, Any]) -> None:
        KNOWN_RES = {"tool", "context", "escalation", "mcp", "a2a"}
        TOOL_MAP = {
            "agent": "Agent",
            "process": "Process",
            "api": "Api",
            "processorchestration": "ProcessOrchestration",
            "flow": "Flow",
            "function": "Function",
            "conversationalagent": "ConversationalAgent",
            "integration": "Integration",
            "internal": "Internal",
            "ixp": "Ixp",
            "clientside": "ClientSide",
            "businessrule": "BusinessRule",
            "unknown": "Unknown",
        }
        CONTEXT_MODE_MAP = {
            "semantic": "Semantic",
            "structured": "Structured",
            "deeprag": "DeepRAG",
            "batchtransform": "BatchTransform",
            "datafabric": "DataFabric",
            "unknown": "Unknown",
        }

        res_list = v.get("resources")
        if not isinstance(res_list, list):
            return

        out = []
        for res in res_list:
            if not isinstance(res, dict):
                out.append(res)
                continue

            rt = res.get("$resourceType") or res.get("resource_type")
            res["$resourceType"] = (
                rt.lower()
                if isinstance(rt, str) and rt.lower() in KNOWN_RES
                else "unknown"
            )

            if res["$resourceType"] == "tool":
                t = res.get("type")
                res["type"] = (
                    TOOL_MAP.get(t.lower(), "Unknown")
                    if isinstance(t, str)
                    else "Unknown"
                )

            if res["$resourceType"] == "context":
                settings = res.get("settings")
                if settings is not None:
                    rm = settings.get("retrievalMode") or settings.get("retrieval_mode")
                    settings["retrievalMode"] = (
                        CONTEXT_MODE_MAP.get(rm.lower(), "Unknown")
                        if isinstance(rm, str)
                        else "Unknown"
                    )
                    res["settings"] = settings

            out.append(res)

        v["resources"] = out

    @model_validator(mode="before")
    @classmethod
    def _normalize_all(cls, v: Any) -> Any:
        if not isinstance(v, dict):
            return v
        normalize_legacy_format(v)
        cls._normalize_guardrails(v)
        cls._normalize_resources(v)
        return v


LowCodeAgentDefinition = AgentDefinition
