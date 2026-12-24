"""Pydantic models for the Decisions API (llmopstenant_/api/Decisions)."""

import re
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

_TRACE_ID = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)
_DECISION_ID = re.compile(r"^[0-9a-f]{16}$", re.IGNORECASE)


class DecisionPlatform(str, Enum):
    """Platform a decision was captured from."""

    ACTION_CENTER = "ActionCenter"
    CODED_APP = "CodedApp"
    VERTICAL_UI = "VerticalUi"


class DecisionActorKind(str, Enum):
    """Who or what made the decision."""

    AUTOMATION = "Automation"
    HUMAN = "Human"
    RULE = "Rule"
    AGENT = "Agent"


class DecisionProposerKind(str, Enum):
    """Who or what proposed a single field's value."""

    AUTOMATION = "Automation"
    PERSON = "Person"
    AGENT = "Agent"
    TEAM = "Team"


class DecisionFieldDisposition(str, Enum):
    """How a proposed field value was treated by the actor."""

    ACCEPTED = "Accepted"
    LIGHTLY_EDITED = "LightlyEdited"
    REWRITTEN = "Rewritten"
    REJECTED = "Rejected"
    IGNORED = "Ignored"


class DecisionSourceAssetKind(str, Enum):
    """Kind of asset that proposed a field value."""

    AGENT = "Agent"
    AUTOMATION = "Automation"
    PROCESS = "Process"
    RULE = "Rule"
    ONTOLOGY = "Ontology"
    KNOWLEDGE = "Knowledge"


class DecisionSortField(str, Enum):
    """Field a decision query page is ordered by."""

    UPDATED_AT = "UpdatedAt"
    CREATED_AT = "CreatedAt"


class _DecisionModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")


class DecisionActor(_DecisionModel):
    """Who made the decision."""

    identity: str = Field(description="An email, a robot account or an agent id.")
    kind: DecisionActorKind
    display_name: Optional[str] = Field(default=None, alias="displayName")


class DecisionProposedBy(_DecisionModel):
    """Who or what proposed a field's value."""

    identity: str
    kind: DecisionProposerKind


class DecisionSourceAsset(_DecisionModel):
    """The asset a proposed value traces back to."""

    kind: DecisionSourceAssetKind
    id: str
    version: Optional[str] = None


class DecisionFieldData(_DecisionModel):
    """One field of a decision: what was proposed, what the actor kept, and by whom."""

    proposed_value: Optional[Any] = Field(default=None, alias="proposedValue")
    final_value: Optional[Any] = Field(default=None, alias="finalValue")
    disposition: DecisionFieldDisposition
    proposed_by: DecisionProposedBy = Field(alias="proposedBy")
    source_asset: Optional[DecisionSourceAsset] = Field(
        default=None, alias="sourceAsset"
    )


class DecisionProcessInstanceMetadata(_DecisionModel):
    """Process context a decision was made in."""

    process_key: Optional[str] = Field(default=None, alias="processKey")
    process_name: Optional[str] = Field(default=None, alias="processName")
    process_version: Optional[str] = Field(default=None, alias="processVersion")
    instance_id: Optional[str] = Field(default=None, alias="instanceId")
    element_id: Optional[str] = Field(default=None, alias="elementId")


class Decision(_DecisionModel):
    """A decision as sent to or echoed back by the Decisions API."""

    decision_id: str = Field(
        alias="decisionId", description="16 hex characters, an OTEL span id."
    )
    data: Dict[str, DecisionFieldData]
    actor: DecisionActor
    accepted_outcome: str = Field(alias="acceptedOutcome")
    rejected_outcomes: Optional[List[str]] = Field(
        default=None, alias="rejectedOutcomes"
    )
    decision_timestamp: datetime = Field(alias="decisionTimestamp")
    explicit_evidences: Optional[List[str]] = Field(
        default=None,
        alias="explicitEvidences",
        description="Evidence the actor cited; presented as Reasoning in the product.",
    )
    implicit_signals: Optional[Any] = Field(default=None, alias="implicitSignals")
    process_instance_metadata: Optional[DecisionProcessInstanceMetadata] = Field(
        default=None, alias="processInstanceMetadata"
    )
    platform: DecisionPlatform

    @field_validator("decision_id")
    @classmethod
    def _check_decision_id(cls, value: str) -> str:
        if not _DECISION_ID.match(value):
            raise ValueError(
                f"decision_id '{value}' must be 16 hex characters (an OTEL span ID)"
            )
        return value


class DecisionIngestAck(_DecisionModel):
    """Acknowledgement for one written decision, in input order."""

    decision_id: str = Field(alias="decisionId")
    feedback_id: str = Field(alias="feedbackId")


class DecisionResponse(_DecisionModel):
    """A decision as returned by get, list and query."""

    feedback_id: str = Field(alias="feedbackId")
    trace_id: str = Field(alias="traceId")
    folder_key: Optional[str] = Field(default=None, alias="folderKey")
    origin: str
    decision: Decision
    created_time: datetime = Field(alias="createdAt")
    updated_time: datetime = Field(alias="updatedAt")
    span: Optional[Dict[str, Any]] = Field(
        default=None, description="The OTEL span; null unless spans were requested."
    )


class DecisionsPage(_DecisionModel):
    """A page of decisions."""

    items: List[DecisionResponse]
    total_count: int = Field(alias="totalCount")
    effective_from: Optional[datetime] = Field(default=None, alias="effectiveFrom")


def validate_trace_id(trace_id: str) -> str:
    """Return the trace id if it is 32 hex characters, else raise ValueError."""
    if not _TRACE_ID.match(trace_id or ""):
        raise ValueError("trace_id must be 32 hex characters")
    return trace_id


def validate_decision_id(decision_id: str) -> str:
    """Return the decision id if it is 16 hex characters, else raise ValueError."""
    if not _DECISION_ID.match(decision_id or ""):
        raise ValueError("decision_id must be 16 hex characters (an OTEL span ID)")
    return decision_id
