"""Pure helpers for judging summaries and drafting checklists.

They follow `uip documents summarization judge` and `checklist draft`, so
the SDK and the CLI send the Documents API (`POST /judge-summary` and
`POST /draft-summary-checklist`) the same requests and read the same results.
"""

import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

from .summarization import (
    Checklist,
    ChecklistCut,
    ChecklistDraft,
    ChecklistItem,
    Judgement,
    JudgementScores,
    SectionPath,
    SummarizationRun,
)

JUDGE_CAPABILITY = "JudgeSummary"
DRAFT_CAPABILITY = "DraftSummaryChecklist"

# The API refuses more runs than this.
MAX_DRAFTING_RUNS = 5
# The most facts a draft can keep for each item (vdbs SummarizationLimits.MaxFactsPerSlot).
MAX_FACTS_PER_SLOT = 10


def facts_per_slot(value: Optional[int]) -> Optional[int]:
    """Check a draft's facts-per-item setting: a whole number from 1 to 10, or None."""
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= MAX_FACTS_PER_SLOT
    ):
        raise ValueError(
            f"max_facts_per_slot takes a whole number from 1 to {MAX_FACTS_PER_SLOT}; got {value!r}."
        )
    return value


# The drafter reads at most this many prompt checklist items.
MAX_CHECKLIST_ITEMS = 60

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ \t]*(```|~~~)")


def sections_from_prompt(prompt: str) -> List[SectionPath]:
    """The sections a Summarize prompt lays out, from its Markdown headings.

    Each section is the path of headings above it: `## Totals` under
    `# Amounts` is `["Amounts", "Totals"]`. Headings in fenced code are
    skipped. The summary follows these headings, so the judge checks its
    structure against them and the drafter places each fact under one.

    Args:
        prompt (str): The prompt the summary was written from.

    Returns:
        List[SectionPath]: The sections, in the prompt's order.
    """
    sections: List[SectionPath] = []
    stack: List[tuple[int, str]] = []
    in_fence = False
    for line in re.split(r"\r?\n", prompt):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _HEADING.match(line)
        if not match:
            continue
        level, title = len(match.group(1)), match.group(2).strip()
        if not title:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        sections.append([entry[1] for entry in stack])
    return sections


def sections_body(sections: List[SectionPath]) -> List[Dict[str, List[str]]]:
    return [{"Path": list(path)} for path in sections]


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def checklist_problem(value: Any) -> Optional[str]:
    """Why the judge cannot read a checklist, or None when it can.

    It needs an object with at least one key fact, and every item an object
    with a non-empty `id` and `text`, ids unique within each list. The judge
    checks the rest (importance and kind values) itself.
    """
    if not isinstance(value, Mapping):
        return "is not an object with keyFacts, forbiddenClaims and rubric"
    for key, noun in (
        ("keyFacts", "key fact"),
        ("forbiddenClaims", "forbidden claim"),
        ("rubric", "rubric rule"),
    ):
        items = value.get(key)
        if items is None:
            continue
        if not isinstance(items, list):
            return f"has a '{key}' that is not a list"
        seen: set[str] = set()
        for item in items:
            if (
                not isinstance(item, Mapping)
                or not _text(item.get("id"))
                or not _text(item.get("text"))
            ):
                return f"has a {noun} without an id and text"
            item_id = _text(item["id"])
            if item_id in seen:
                return f"repeats the {noun} id '{item_id}'"
            seen.add(item_id)
    if not value.get("keyFacts"):
        return "has no key facts"
    return None


def checklist_body(checklist: Union[Checklist, Mapping[str, Any]]) -> Dict[str, Any]:
    """The checklist as the judge reads it, or ValueError if it cannot.

    Takes a drafting run's raw result, `{"Checklist": {...}}`, too, as the
    CLI does.
    """
    body: Any = (
        checklist.model_dump(by_alias=True, exclude_none=True)
        if isinstance(checklist, Checklist)
        else checklist
    )
    if (
        isinstance(body, Mapping)
        and "keyFacts" not in body
        and isinstance(body.get("Checklist"), Mapping)
    ):
        body = body["Checklist"]
    problem = checklist_problem(body)
    if problem is not None:
        raise ValueError(f"The checklist {problem}.")
    return dict(body)


def judge_schema(
    output_schema: Union[str, Mapping[str, Any], None],
) -> Optional[Dict[str, Any]]:
    """The output schema as the judge reads it: a JSON object, or None. ValueError if it is not one."""
    if output_schema is None:
        return None
    value: Any = output_schema
    if isinstance(output_schema, str):
        if not output_schema.strip():
            return None
        try:
            value = json.loads(output_schema)
        except ValueError as error:
            raise ValueError("The output schema is not JSON.") from error
    if not isinstance(value, Mapping):
        raise ValueError("The output schema is not a JSON object.")
    return dict(value)


def drafting_run_ids(run_ids: List[str]) -> List[str]:
    """The distinct run ids to draft from, in order, or ValueError.

    TypeError for a single run id: a string would be read one character at a time.
    """
    if isinstance(run_ids, str):
        raise TypeError("run_ids takes a list of run ids, such as [summary.run_id].")
    unique = list(dict.fromkeys(run_id.strip() for run_id in run_ids if run_id.strip()))
    if not unique:
        raise ValueError("Pass at least one Summarize run id to draft from.")
    if len(unique) > MAX_DRAFTING_RUNS:
        raise ValueError(
            f"Draft from at most {MAX_DRAFTING_RUNS} Summarize runs; got {len(unique)}."
        )
    return unique


def items_body(
    items: Sequence[Union[ChecklistItem, Mapping[str, Any]]],
) -> List[Dict[str, Any]]:
    """Prompt checklist items as the drafter takes them (`Config.Items`), or ValueError.

    Each needs an id and text, ids unique; at most 60.
    """
    if len(items) > MAX_CHECKLIST_ITEMS:
        raise ValueError(
            f"Pass at most {MAX_CHECKLIST_ITEMS} checklist items; got {len(items)}."
        )
    body: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw in items:
        item = (
            raw if isinstance(raw, ChecklistItem) else ChecklistItem.model_validate(raw)
        )
        item_id, text = item.id.strip(), item.text.strip()
        if not item_id or not text:
            raise ValueError("Every checklist item needs an id and text.")
        if item_id in seen:
            raise ValueError(f"Checklist item id '{item_id}' is given twice.")
        seen.add(item_id)
        entry: Dict[str, Any] = {"Id": item_id, "Text": text}
        if item.summary_section:
            entry["SummarySection"] = list(item.summary_section)
        body.append(entry)
    return body


def check_capability(run: SummarizationRun, capability: str, run_name: str) -> None:
    """Refuse a run another route started, whose result has another shape."""
    if run.capability is not None and run.capability != capability:
        raise ValueError(
            f"Run '{run.run_id}' is a {run.capability} run, not a {run_name}."
        )


def _ids(value: Any) -> List[str]:
    return (
        [item for item in value if isinstance(item, str)]
        if isinstance(value, list)
        else []
    )


_SCORE_KEYS = {
    "coverage": "Coverage",
    "faithfulness": "Faithfulness",
    "adherence": "Adherence",
    "structure": "Structure",
    "citation_accuracy": "CitationAccuracy",
}


def to_judgement(run: SummarizationRun) -> Judgement:
    """Map a succeeded judge run's `Result` (a `JudgeSummaryResult`) onto a `Judgement`."""
    body = run.result if isinstance(run.result, dict) else {}
    scores = body.get("Scores") if isinstance(body.get("Scores"), dict) else {}
    assert isinstance(scores, dict)
    values = {
        name: scores[key]
        for name, key in _SCORE_KEYS.items()
        if isinstance(scores.get(key), (int, float))
        and not isinstance(scores.get(key), bool)
    }
    return Judgement(
        run_id=run.run_id,
        status=run.status,
        passed=body.get("Passed") is True,
        scores=JudgementScores(**values),
        must_have_missed=_ids(body.get("MustHaveMissed")),
        unsupported_claims=_ids(body.get("UnsupportedClaims")),
        contradicted_claims=_ids(body.get("ContradictedClaims")),
        forbidden_asserted=_ids(body.get("ForbiddenAsserted")),
        miscited_claims=_ids(body.get("MiscitedClaims")),
        partial_citations=_ids(body.get("PartialCitations")),
        judgement=body.get("Report"),
    )


def _section(value: Any) -> Optional[SectionPath]:
    if isinstance(value, list) and value and all(isinstance(p, str) for p in value):
        return list(value)
    return None


def _pages(raw: Mapping[str, Any]) -> Optional[List[int]]:
    def page(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    listed = (
        [p for p in raw.get("pages") or [] if page(p)]
        if isinstance(raw.get("pages"), list)
        else []
    )
    if listed:
        return listed
    return [raw["page"]] if page(raw.get("page")) else None


def checklist_from_draft(output: Any) -> Checklist:
    """The drafter's output as a checklist the judge reads.

    Flow's evals map it the same way (the CLI prints the API's raw draft,
    which the judge also reads): the drafter's own ids and drafter block are
    dropped, an item with no text or an unknown importance
    or kind is skipped, and items get fresh ids (`f1`, `r1`) in the drafter's
    order. The drafter writes no forbidden claims; that list is left empty
    for the reviewer. Its slots become `items`, each by the id of the item it
    was given (`itemId`) or a new one marked `new`, and each fact names the
    item it fills.
    """
    body = output if isinstance(output, dict) else {}
    slot_items: Dict[str, Dict[str, Any]] = {}
    for raw in body.get("slots") or []:
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("id"), str)
            or not raw["id"]
        ):
            continue
        text = _text(raw.get("text"))
        if not text:
            continue
        item_id = _text(raw.get("itemId"))
        entry: Dict[str, Any] = {"id": item_id or f"item-{raw['id']}", "text": text}
        section = _section(raw.get("summarySection"))
        if section:
            entry["summarySection"] = section
        if not item_id:
            entry["new"] = True
            if isinstance(raw.get("required"), bool):
                entry["required"] = raw["required"]
        slot_items[raw["id"]] = entry
    key_facts: List[Dict[str, Any]] = []
    for raw in body.get("keyFacts") or []:
        if not isinstance(raw, dict):
            continue
        text, importance = _text(raw.get("text")), raw.get("importance")
        if not text or importance not in ("mustHave", "niceToHave"):
            continue
        fact: Dict[str, Any] = {
            "id": f"f{len(key_facts) + 1}",
            "text": text,
            "importance": importance,
        }
        detail = _text(raw.get("detail"))
        if detail and detail != text:
            fact["detail"] = detail
        pages, section = _pages(raw), _section(raw.get("summarySection"))
        if pages:
            fact["pages"] = pages
        if section:
            fact["summarySection"] = section
        slot = raw.get("slot")
        if isinstance(slot, str) and slot in slot_items:
            fact["item"] = slot_items[slot]["id"]
        key_facts.append(fact)
    rubric: List[Dict[str, Any]] = []
    for raw in body.get("rubric") or []:
        if not isinstance(raw, dict):
            continue
        text, kind = _text(raw.get("text")), raw.get("kind")
        if not text or kind not in ("must", "mustNot"):
            continue
        rule: Dict[str, Any] = {"id": f"r{len(rubric) + 1}", "text": text, "kind": kind}
        section = _section(raw.get("summarySection"))
        if section:
            rule["summarySection"] = section
        rubric.append(rule)
    checklist: Dict[str, Any] = {
        "keyFacts": key_facts,
        "forbiddenClaims": [],
        "rubric": rubric,
    }
    if slot_items:
        checklist["items"] = list(slot_items.values())
    return Checklist.model_validate(checklist)


def _count(value: Any) -> int:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
        else 0
    )


def to_checklist_draft(run: SummarizationRun) -> ChecklistDraft:
    """Map a succeeded drafting run's `Result.Checklist`, the drafter's output, onto a `ChecklistDraft`."""
    result = run.result if isinstance(run.result, dict) else {}
    output = result.get("Checklist")
    body = output if isinstance(output, dict) else {}
    cut = body.get("cut") if isinstance(body.get("cut"), dict) else {}
    assert isinstance(cut, dict)
    statements, facts = _count(cut.get("statements")), _count(cut.get("facts"))
    return ChecklistDraft(
        run_id=run.run_id,
        status=run.status,
        checklist=checklist_from_draft(output),
        cut=ChecklistCut(statements=statements, facts=facts)
        if statements or facts
        else None,
    )
