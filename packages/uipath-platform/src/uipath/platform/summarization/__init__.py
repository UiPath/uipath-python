"""UiPath Summarize.

Summaries of documents, with every claim cited to the pages and passages it
comes from, run through the UiPath Documents API; checklists drafted from
them, and judgements of a summary against a checklist.
"""

from ._evals import sections_from_prompt
from ._summarization_service import SummarizationService
from .summarization import (
    Checklist,
    ChecklistCut,
    ChecklistDraft,
    ChecklistForbiddenClaim,
    ChecklistItem,
    ChecklistKeyFact,
    ChecklistRubricRule,
    DraftChecklistArguments,
    JudgeArguments,
    Judgement,
    JudgementScores,
    SectionPath,
    SummarizationRun,
    SummarizationStatus,
    SummarizeArguments,
    Summary,
    SummaryAttribution,
    SummaryBox,
    SummaryCitation,
    SummaryFormat,
    UploadedDocument,
)

__all__ = [
    "Checklist",
    "ChecklistCut",
    "ChecklistDraft",
    "ChecklistForbiddenClaim",
    "ChecklistItem",
    "ChecklistKeyFact",
    "ChecklistRubricRule",
    "DraftChecklistArguments",
    "JudgeArguments",
    "Judgement",
    "JudgementScores",
    "SectionPath",
    "sections_from_prompt",
    "SummarizationService",
    "SummarizationRun",
    "SummarizationStatus",
    "SummarizeArguments",
    "Summary",
    "SummaryAttribution",
    "SummaryBox",
    "SummaryCitation",
    "SummaryFormat",
    "UploadedDocument",
]
