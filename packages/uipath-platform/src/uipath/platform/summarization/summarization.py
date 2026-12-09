"""Models for Summarize runs on the Enterprise Context Service (ECS)."""

import uuid
from enum import Enum
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import Required, TypedDict


class SummaryFormat(str, Enum):
    """The format a summary is written in."""

    MARKDOWN = "Markdown"
    """Markdown, citing its claims with `[n]` markers. The default."""
    HTML = "Html"
    """HTML, citing its claims with `[n]` markers."""
    TEXT = "Text"
    """Plain text, citing its claims with `[n]` markers."""
    JSON = "Json"
    """JSON, optionally following a JSON Schema, citing each field by its JSON Pointer."""


class SummarizationStatus(str, Enum):
    """The statuses a Summarize run reports that the SDK acts on.

    A run reports other statuses while it runs (for example `Queued` or
    `Running`); the SDK treats every status not listed here as still running.
    """

    SUCCESSFUL = "Successful"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    CANCELED = "Canceled"


FINISHED_STATUSES = frozenset(status.value for status in SummarizationStatus)


class SummarizationRun(BaseModel):
    """A Summarize run, as ECS reports it while it runs or once it has finished.

    A run keeps going on the server after the SDK stops waiting for it, so a
    run that is still running is read again with its `run_id`, never started
    again.
    """

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    run_id: str = Field(alias="runId")
    status: str = Field(default="Unknown")
    failure_reason: Optional[str] = Field(default=None, alias="failureReason")
    completed_date: Optional[str] = Field(default=None, alias="completedDate")
    attachment_id: Optional[str] = Field(
        default=None,
        alias="attachmentId",
        description="The Orchestrator attachment the run summarizes, when this SDK uploaded it.",
    )
    odata_type: Optional[str] = Field(
        default=None,
        alias="@odata.type",
        description="The kind of run, as ECS names it.",
    )
    digitizer_bucket_id: Optional[str] = Field(
        default=None,
        alias="digitizerBucketId",
        description="Where a Summarize run recorded the document's digitization, which the judge and drafter read.",
    )

    @property
    def is_finished(self) -> bool:
        """Whether ECS has finished the run, successfully or not."""
        return self.completed_date is not None or self.status in FINISHED_STATUSES

    @property
    def is_successful(self) -> bool:
        """Whether the run finished with a summary to read."""
        return self.status == SummarizationStatus.SUCCESSFUL.value


class SummarySource(BaseModel):
    """A passage of the document that a cited claim comes from."""

    model_config = ConfigDict(populate_by_name=True)

    attachment_id: Optional[str] = Field(default=None, alias="attachmentId")
    page: Optional[int] = Field(
        default=None, alias="pageNumber", description="The page, counted from 1."
    )
    page_width: Optional[float] = Field(default=None, alias="pageWidth")
    page_height: Optional[float] = Field(default=None, alias="pageHeight")
    references: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The passages on the page: their kind, bounding box and OCR confidence, as ECS returns them.",
    )


class SummaryCitation(BaseModel):
    """One cited claim of a summary and the passages behind it.

    A Markdown, HTML or text summary cites a claim by its `[n]` marker, so
    `marker` is set. A JSON summary cites each field by its JSON Pointer (for
    example `/line_items/0/amount`), so `path` is set.
    """

    marker: Optional[int] = None
    path: Optional[str] = None
    pages: List[int] = Field(
        default_factory=list, description="The pages its sources are on, in order."
    )
    sources: List[SummarySource] = Field(default_factory=list)


class Summary(BaseModel):
    """The summary a successful Summarize run wrote, with its citations."""

    run_id: str
    status: str
    mime_type: Optional[str] = Field(
        default=None,
        description="`text/markdown` for Markdown, `application/json` for JSON.",
    )
    summary: Any = Field(
        default=None,
        description="The summary: a string, or the JSON value for `SummaryFormat.JSON`.",
    )
    citations: List[SummaryCitation] = Field(
        default_factory=list,
        description="Marker citations in marker order, then JSON Pointer citations in the order ECS gave them.",
    )


SectionPath = List[str]
"""A section of a summary, as the path of prompt headings above it (`["Amounts", "Totals"]`)."""


class ChecklistKeyFact(BaseModel):
    """A fact a good summary of the document states."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    text: str
    importance: Literal["mustHave", "niceToHave"]
    detail: Optional[str] = Field(
        default=None,
        description=(
            "What the fact is about, when the drafter says more than its text."
            " The judge uses it to tell which statement of the summary is the fact."
        ),
    )
    pages: Optional[List[int]] = Field(
        default=None, description="Pages the drafter found it on. The judge ignores it."
    )
    summary_section: Optional[SectionPath] = Field(
        default=None,
        alias="summarySection",
        description="The prompt section it belongs under. The judge ignores it.",
    )
    item: Optional[str] = Field(
        default=None,
        description="The prompt checklist item (`Checklist.items`) it fills. The judge ignores it.",
    )


class ChecklistItem(BaseModel):
    """One item of a prompt checklist: something every summary written to the prompt reports.

    Every document's checklist fills the same items, so documents can be
    compared item by item. Pass a draft's `items` to the next
    `draft_checklist(items=...)` to keep them.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str
    text: str
    summary_section: Optional[SectionPath] = Field(default=None, alias="summarySection")
    new: Optional[bool] = Field(
        default=None,
        description="The draft proposed it: none of the items it was given covered it.",
    )
    required: Optional[bool] = Field(
        default=None,
        description=(
            "For a new item: whether the prompt asks for it in every summary, or only"
            " when the document has it. Must-have stays on each key fact."
        ),
    )


class ChecklistForbiddenClaim(BaseModel):
    """A claim a good summary of the document never makes."""

    id: str
    text: str


class ChecklistRubricRule(BaseModel):
    """A rule for how the summary is written."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    text: str
    kind: Literal["must", "mustNot"]
    summary_section: Optional[SectionPath] = Field(default=None, alias="summarySection")


class Checklist(BaseModel):
    """What a good summary of a document says, never says, and how it is written.

    The judge scores a summary against it and reports items back by `id`, so
    ids are unique within each list. Draft one with `draft_checklist`, have a
    person review it and add forbidden claims, then pass it to `judge`.
    """

    model_config = ConfigDict(populate_by_name=True)

    key_facts: List[ChecklistKeyFact] = Field(alias="keyFacts")
    forbidden_claims: List[ChecklistForbiddenClaim] = Field(
        default_factory=list, alias="forbiddenClaims"
    )
    rubric: List[ChecklistRubricRule] = Field(default_factory=list)
    items: Optional[List[ChecklistItem]] = Field(
        default=None,
        description="The prompt checklist a draft filled, each key fact naming its item. The judge ignores it.",
    )


class JudgementScores(BaseModel):
    """The judge's scores, each from 0 to 1."""

    coverage: Optional[float] = None
    faithfulness: Optional[float] = None
    adherence: Optional[float] = None
    structure: Optional[float] = None
    citation_accuracy: Optional[float] = None


class Judgement(BaseModel):
    """How a summary scored against a checklist."""

    run_id: str
    status: str
    passed: bool = Field(
        description="Whether the summary passed, as the judge decided."
    )
    scores: JudgementScores = Field(default_factory=JudgementScores)
    must_have_missed: List[str] = Field(
        default_factory=list,
        description="Ids of must-have key facts the summary left out.",
    )
    unsupported_claims: List[str] = Field(
        default_factory=list,
        description="Ids of the summary's claims the document doesn't support.",
    )
    contradicted_claims: List[str] = Field(
        default_factory=list,
        description="Ids of the summary's claims the document contradicts.",
    )
    forbidden_asserted: List[str] = Field(
        default_factory=list, description="Ids of forbidden claims the summary makes."
    )
    miscited_claims: List[str] = Field(
        default_factory=list,
        description="Ids of claims whose citations point at the wrong passages.",
    )
    partial_citations: List[str] = Field(
        default_factory=list,
        description="Ids of claims whose citations support them only in part.",
    )
    judgement: Any = Field(
        default=None,
        description="The judge's output as written: its verdicts, evidence and reasons.",
    )


class ChecklistCut(BaseModel):
    """How many statements and facts the drafter's caps left out."""

    statements: int = 0
    facts: int = 0


class ChecklistDraft(BaseModel):
    """A checklist drafted from Summarize runs, for a person to review before judging."""

    run_id: str
    status: str
    checklist: Checklist
    cut: Optional[ChecklistCut] = None


class SummarizeArguments(TypedDict, total=False):
    """The arguments of `SummarizationService.start`, which `summarize` takes too.

    See `start` for what each one means.
    """

    prompt: Required[str]
    source_path: Optional[str]
    attachment_id: Optional[Union[str, uuid.UUID]]
    output_format: SummaryFormat
    output_schema: Union[str, Mapping[str, Any], None]
    variables: Optional[Mapping[str, str]]
    model: Optional[str]
    page_range: Optional[str]
    folder_key: Optional[str]
    folder_path: Optional[str]


class JudgeArguments(TypedDict, total=False):
    """The arguments of `SummarizationService.start_judgement` after the run id, which `judge` takes too.

    See `start_judgement` for what each one means.
    """

    checklist: Required[Union[Checklist, Mapping[str, Any]]]
    prompt: Optional[str]
    output_schema: Union[str, Mapping[str, Any], None]
    coverage_threshold: Optional[float]
    faithfulness_threshold: Optional[float]
    model: Optional[str]
    folder_key: Optional[str]
    folder_path: Optional[str]


class DraftChecklistArguments(TypedDict, total=False):
    """The arguments of `SummarizationService.start_checklist_draft` after the run ids, which `draft_checklist` takes too.

    See `start_checklist_draft` for what each one means.
    """

    prompt: Optional[str]
    model: Optional[str]
    items: Optional[Sequence[Union[ChecklistItem, Mapping[str, Any]]]]
    max_facts_per_slot: Optional[int]
    folder_key: Optional[str]
    folder_path: Optional[str]
