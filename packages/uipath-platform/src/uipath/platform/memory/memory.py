"""Pydantic models for the Memory Spaces API.

Memory space CRUD goes through ECS v2. Search goes through LLMOps,
which enriches traces/feedback before forwarding to ECS.
Escalation memory operations also go through LLMOps.
"""

import json
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..common._span_utils import ExecutionType

# Capitalized keys some stored escalation answers use, mapped to CachedRecall's.
_CACHED_RECALL_KEYS = {"Output": "output", "Outcome": "outcome"}

# ── Enums ──────────────────────────────────────────────────────────────


class SearchMode(str, Enum):
    """Search mode for memory space queries."""

    Hybrid = "Hybrid"
    Semantic = "Semantic"


class FieldMatching(str, Enum):
    """How per-field matches combine: any field passes (Or) or every field passes (And)."""

    Or = "Or"
    And = "And"

    @classmethod
    def _missing_(cls, value: object) -> Optional["FieldMatching"]:
        if isinstance(value, str):
            for member in cls:
                if member.value.lower() == value.lower():
                    return member
        return None


# ── Shared field models (used by both ECS and LLMOps) ─────────────────


class FieldSettings(BaseModel):
    """Per-field search settings (optional overrides)."""

    model_config = ConfigDict(populate_by_name=True)

    weight: float = Field(default=1.0, alias="weight", ge=0.0, le=1.0)
    threshold: Optional[float] = Field(None, alias="threshold", ge=0.0, le=1.0)
    search_mode: Optional[SearchMode] = Field(None, alias="searchMode")


class SearchField(BaseModel):
    """A field in a search request, with per-field settings."""

    model_config = ConfigDict(populate_by_name=True)

    key_path: List[str] = Field(..., alias="keyPath", min_length=1)
    value: str = Field(..., alias="value", min_length=1)
    settings: FieldSettings = Field(default_factory=FieldSettings, alias="settings")


class SearchSettings(BaseModel):
    """Top-level search settings."""

    model_config = ConfigDict(populate_by_name=True)

    threshold: float = Field(default=0.0, alias="threshold", ge=0.0, le=1.0)
    result_count: int = Field(default=1, alias="resultCount", ge=1, le=10)
    search_mode: SearchMode = Field(..., alias="searchMode")
    field_matching: FieldMatching = Field(
        default=FieldMatching.Or, alias="fieldMatching"
    )


class MemoryMatchField(BaseModel):
    """A field within a search result, with scoring details.

    ``semantic_score`` is the field's vector similarity, as distinct from
    ``score``.
    """

    model_config = ConfigDict(populate_by_name=True)

    key_path: List[str] = Field(..., alias="keyPath")
    value: str = Field(..., alias="value")
    weight: float = Field(..., alias="weight")
    score: float = Field(..., alias="score")
    semantic_score: Optional[float] = Field(None, alias="semanticScore")
    weighted_score: float = Field(..., alias="weightedScore")


# ── ECS request models (memory space CRUD) ────────────────────────────


class MemorySpaceCreateRequest(BaseModel):
    """Request payload for creating a memory space (ECS)."""

    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(..., alias="name", max_length=128, min_length=1)
    description: Optional[str] = Field(None, alias="description", max_length=1024)
    is_encrypted: Optional[bool] = Field(None, alias="isEncrypted")


# ── ECS response models ───────────────────────────────────────────────


class MemorySpace(BaseModel):
    """A memory space (folder-scoped, from ECS)."""

    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(..., alias="id")
    name: str = Field(..., alias="name")
    description: Optional[str] = Field(None, alias="description")
    last_queried: Optional[str] = Field(None, alias="lastQueried")
    memories_count: int = Field(default=0, alias="memoriesCount")
    folder_key: str = Field(..., alias="folderKey")
    created_by_user_id: Optional[str] = Field(None, alias="createdByUserId")
    is_encrypted: bool = Field(default=False, alias="isEncrypted")


class MemorySpaceListResponse(BaseModel):
    """OData response from listing memory spaces (ECS)."""

    model_config = ConfigDict(populate_by_name=True)

    value: List[MemorySpace] = Field(default_factory=list, alias="value")


# ── LLMOps search models ──────────────────────────────────────────────


class MemorySearchRequest(BaseModel):
    """Request payload for searching memory via LLMOps.

    Includes definitionSystemPrompt so LLMOps can generate the
    systemPromptInjection for the agent loop.
    """

    model_config = ConfigDict(populate_by_name=True)

    fields: List[SearchField] = Field(..., alias="fields", min_length=1, max_length=20)
    settings: SearchSettings = Field(..., alias="settings")
    definition_system_prompt: Optional[str] = Field(
        None, alias="definitionSystemPrompt"
    )
    # Whether the calling run is a debug or a deployed run. LLMOps counts how often
    # deployed runs use each memory. Left unset, the service fills it from
    # resolve_execution_type(), the same value agent spans report.
    execution_type: Optional[ExecutionType] = Field(None, alias="executionType")


class MemoryMatch(BaseModel):
    """A single matched memory from a search operation (LLMOps)."""

    model_config = ConfigDict(populate_by_name=True)

    memory_item_id: str = Field(..., alias="memoryItemId")
    score: float = Field(..., alias="score")
    semantic_score: float = Field(..., alias="semanticScore")
    weighted_score: float = Field(..., alias="weightedScore")
    fields: List[MemoryMatchField] = Field(..., alias="fields")
    span: Optional[Any] = Field(None, alias="span")
    feedback: Optional[Any] = Field(None, alias="feedback")


class MemorySearchResponse(BaseModel):
    """Response from LLMOps search, including system prompt injection."""

    model_config = ConfigDict(populate_by_name=True)

    results: List[MemoryMatch] = Field(default_factory=list, alias="results")
    metadata: Dict[str, str] = Field(default_factory=dict, alias="metadata")
    system_prompt_injection: str = Field("", alias="systemPromptInjection")


# ── LLMOps escalation memory models ──────────────────────────────────


class EscalationMemoryIngestRequest(BaseModel):
    """Request payload for ingesting an escalation outcome into memory.

    Used by the escalation tool to persist resolved outcomes so
    future runs can recall them without re-escalating.
    """

    model_config = ConfigDict(populate_by_name=True)

    span_id: str = Field(..., alias="spanId")
    trace_id: str = Field(..., alias="traceId")
    answer: str = Field(..., alias="answer")
    attributes: str = Field(..., alias="attributes")
    user_id: Optional[str] = Field(None, alias="userId")


class CachedRecall(BaseModel):
    """A cached escalation answer retrieved from memory."""

    model_config = ConfigDict(populate_by_name=True)

    output: Optional[Any] = Field(None, alias="output")
    outcome: Optional[str] = Field(None, alias="outcome")


class EscalationMemoryMatch(BaseModel):
    """A single match from an escalation memory search."""

    model_config = ConfigDict(populate_by_name=True)

    answer: Optional[CachedRecall] = Field(None, alias="answer")

    @field_validator("answer", mode="before")
    @classmethod
    def _parse_stored_answer(cls, value: Any) -> Any:
        """Parse the answer LLMOps returns as the stored JSON string.

        Keys may be stored capitalized (``Output`` / ``Outcome``). An answer that
        is not valid JSON is passed through unchanged and still fails validation.
        """
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return value
        if isinstance(value, dict):
            return {
                _CACHED_RECALL_KEYS.get(key, key): item for key, item in value.items()
            }
        return value


class EscalationMemorySearchResponse(BaseModel):
    """Response from LLMOps escalation memory search."""

    model_config = ConfigDict(populate_by_name=True)

    results: Optional[List[EscalationMemoryMatch]] = Field(None, alias="results")


# ── LLMOps agent memory models (notes and run history) ───────────────


class MemoryNoteHit(BaseModel):
    """One note that matched a search. Its full text comes from ``retrieve_note``."""

    model_config = ConfigDict(populate_by_name=True)

    key: str = Field(..., alias="key")
    title: str = Field(..., alias="title")
    description: str = Field("", alias="description")
    snippet: Optional[str] = Field(None, alias="snippet")
    updated_at: Optional[str] = Field(None, alias="updatedAt")


class MemoryNoteSearchResponse(BaseModel):
    """Notes that matched a search, best first."""

    model_config = ConfigDict(populate_by_name=True)

    hits: List[MemoryNoteHit] = Field(default_factory=list, alias="hits")
    # True when some of the folder's notes could not be read or were left out.
    partial: bool = Field(False, alias="partial")


class MemoryNoteSource(BaseModel):
    """A run that a note was written from."""

    model_config = ConfigDict(populate_by_name=True)

    folder_key: Optional[str] = Field(None, alias="folderKey")
    trace_id: str = Field(..., alias="traceId")


class MemoryNote(BaseModel):
    """A note with its full text and the runs it was written from."""

    model_config = ConfigDict(populate_by_name=True)

    key: str = Field(..., alias="key")
    title: str = Field(..., alias="title")
    description: str = Field("", alias="description")
    body: str = Field("", alias="body")
    sources: List[MemoryNoteSource] = Field(default_factory=list, alias="sources")
    updated_at: Optional[str] = Field(None, alias="updatedAt")


class MemoryHistoryHit(BaseModel):
    """One recorded step that matched. Its full record comes from ``retrieve_history``."""

    model_config = ConfigDict(populate_by_name=True)

    trace_id: str = Field(..., alias="traceId")
    span_id: str = Field(..., alias="spanId")
    name: Optional[str] = Field(None, alias="name")
    span_type: Optional[str] = Field(None, alias="spanType")
    start_time: Optional[str] = Field(None, alias="startTime")
    snippets: List[str] = Field(default_factory=list, alias="snippets")


class MemoryHistorySearchResponse(BaseModel):
    """Recorded steps that matched a search, best first."""

    model_config = ConfigDict(populate_by_name=True)

    hits: List[MemoryHistoryHit] = Field(default_factory=list, alias="hits")


class MemoryHistoryStep(BaseModel):
    """One recorded step of an earlier run."""

    model_config = ConfigDict(populate_by_name=True)

    span_id: str = Field(..., alias="id")
    trace_id: str = Field(..., alias="traceId")
    parent_id: Optional[str] = Field(None, alias="parentId")
    name: Optional[str] = Field(None, alias="name")
    span_type: Optional[str] = Field(None, alias="spanType")
    start_time: Optional[str] = Field(None, alias="startTime")
    end_time: Optional[str] = Field(None, alias="endTime")
    # The step's recorded input, output and other details, as a JSON string.
    # None when the caller may not see the step.
    attributes: Optional[str] = Field(None, alias="attributes")

    @model_validator(mode="before")
    @classmethod
    def _accept_capitalized_keys(cls, value: Any) -> Any:
        """Accept ``TraceId`` as well as ``traceId``: this route capitalizes its keys."""
        if isinstance(value, dict):
            return {key[:1].lower() + key[1:]: item for key, item in value.items()}
        return value
