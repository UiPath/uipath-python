"""Models for reading an ontology's records: the Records API's requests and answers.

A read names one object and what it wants of it. A join is a field path
(``placedBy.customerName``): in ``select`` it returns the related record's field, in
``filter`` it keeps the records with a related record that matches, so one request
replaces a read per object. A relationship itself takes ``eq``/``in`` (the related
record) or ``isEmpty`` (whether anything is related).
"""

import json
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..errors import EnrichedException


class FilterOperator(str, Enum):
    """The comparisons a condition takes; the graph lists which a field takes."""

    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    IN = "in"
    NIN = "nin"
    CONTAINS = "contains"
    STARTS_WITH = "startsWith"
    ENDS_WITH = "endsWith"
    IS_NULL = "isNull"
    IS_EMPTY = "isEmpty"
    """A relationship only: true when nothing is related through it."""

    @classmethod
    def names(cls) -> FrozenSet[str]:
        """Every operator as the service spells it."""
        return frozenset(operator.value for operator in cls)


TEXT_MATCHES: FrozenSet[str] = frozenset(
    {
        FilterOperator.EQ.value,
        FilterOperator.CONTAINS.value,
        FilterOperator.STARTS_WITH.value,
        FilterOperator.ENDS_WITH.value,
    }
)
"""The operators that compare a text field's value."""

Conditions = Dict[str, Dict[str, Any]]
"""Field or field path to ``{operator: value}``; every condition must hold."""


class _Request(BaseModel):
    """A request body, serialized as the service reads it."""

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="forbid"
    )

    def body(self) -> Dict[str, Any]:
        """The JSON body: by alias, empty parts left out."""
        return self.model_dump(by_alias=True, exclude_none=True, exclude_defaults=True)


class RecordsPage(_Request):
    """How many records to take, and the cursor of a later page."""

    limit: Optional[int] = None
    after: Optional[str] = None


class RecordsExpansion(_Request):
    """A to-many relationship's records as a list, with its own fields and bound."""

    select: List[str] = Field(default_factory=list)
    filter: Conditions = Field(default_factory=dict)
    page: Optional[RecordsPage] = None


class RecordsQuery(_Request):
    """One read of one object's records, its joins written as field paths.

    ``any_of`` holds alternatives: a record is kept when any one of those condition
    sets holds, beside every condition in ``filter``.
    """

    select: List[str] = Field(default_factory=list)
    filter: Conditions = Field(default_factory=dict)
    any_of: List[Conditions] = Field(default_factory=list, alias="anyOf")
    expand: Dict[str, RecordsExpansion] = Field(default_factory=dict)
    sort: List[str] = Field(default_factory=list)
    page: Optional[RecordsPage] = None

    def conditions(self) -> List[Conditions]:
        """Every condition set the read applies: ``filter`` and each alternative."""
        return [self.filter, *self.any_of]


class RecordsCountQuery(_Request):
    """How many records of one object match."""

    filter: Conditions = Field(default_factory=dict)
    any_of: List[Conditions] = Field(default_factory=list, alias="anyOf")

    def conditions(self) -> List[Conditions]:
        """Every condition set the count applies."""
        return [self.filter, *self.any_of]


class RecordsAggregateQuery(_Request):
    """Totals and groups of one object's records.

    ``measures`` maps each output name to one aggregate of one field
    (``{"total": {"sum": "netAmount"}}``); groups and measures follow to-one paths.
    """

    group_by: List[str] = Field(default_factory=list, alias="groupBy")
    measures: Dict[str, Dict[str, str]]
    filter: Conditions = Field(default_factory=dict)
    any_of: List[Conditions] = Field(default_factory=list, alias="anyOf")
    page: Optional[RecordsPage] = None

    def conditions(self) -> List[Conditions]:
        """Every condition set the aggregate applies."""
        return [self.filter, *self.any_of]


class _Answer(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )


class OntologyRecord(_Answer):
    """One record: its identity and type, then its fields.

    A to-one related record comes back nested as a record-shaped object, a to-many
    relationship as a list of them.
    """

    id: str = Field(alias="$id")
    type: Optional[str] = Field(default=None, alias="$type")

    @property
    def key(self) -> str:
        """The record's key: its ``$id`` without the object name."""
        return self.id.split("/", 1)[-1]

    def fields(self) -> Dict[str, Any]:
        """The record's fields and related records, as the service wrote them."""
        return dict(self.model_extra or {})


class RecordsPageInfo(_Answer):
    """What a page holds and whether more records match."""

    limit: Optional[int] = None
    returned: Optional[int] = None
    has_more: bool = Field(default=False, alias="hasMore")
    next: Optional[str] = None


class RecordsResult(_Answer):
    """The answer to one read: its records, its page, and the run trace when asked."""

    data: List[OntologyRecord] = Field(default_factory=list)
    page: Optional[RecordsPageInfo] = None
    trace_id: Optional[str] = Field(default=None, alias="traceId")
    trace: Optional[Dict[str, Any]] = None

    def statements(self) -> List[str]:
        """The SQL the runtime sent the source, when the read asked for its trace."""
        events = (self.trace or {}).get("events", [])
        return [
            event["detail"]["sql"]
            for event in events
            if event.get("kind") == "statement" and "sql" in event.get("detail", {})
        ]


class RecordsCount(_Answer):
    """How many records matched."""

    count: int


class OntologyProblemField(_Answer):
    """One fault of a refused request: where it is and what to write instead."""

    message: Optional[str] = None
    pointer: Optional[str] = None
    did_you_mean: List[str] = Field(default_factory=list, alias="didYouMean")
    fix: Optional[str] = None


class OntologyProblem(_Answer):
    """Why the service refused a request: a stable code, a message, and each fault.

    ``retriable`` is true only when a dependency failed or was busy; otherwise the
    request itself must change, as ``errors`` say.
    """

    detail: Optional[str] = None
    code: Optional[str] = None
    status: Optional[int] = None
    retriable: bool = False
    errors: List[OntologyProblemField] = Field(default_factory=list)

    @classmethod
    def of(cls, error: EnrichedException) -> "OntologyProblem":
        """The problem a refused call answered, or its status alone when unreadable."""
        body = error._response_body or ""
        try:
            parsed = json.loads(body) if body else {}
        except json.JSONDecodeError:
            parsed = {"detail": body}
        if not isinstance(parsed, dict):
            parsed = {"detail": body}
        parsed.setdefault("status", error.status_code)
        return cls.model_validate(parsed)
