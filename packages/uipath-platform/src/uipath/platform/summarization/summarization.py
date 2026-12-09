"""Models for Summarize runs on the Enterprise Context Service (ECS)."""

import uuid
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Union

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
