"""Models for an ontology's compiled graph, as ``GET /ontology/{id}/graph`` answers it.

Every object with its properties — their codes, the filter operators, measures and
grouping each takes — and every relationship with its cardinality and inverse. No
physical names: those stay in the runtime.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

TO_ONE_CARDINALITIES = frozenset({"ONE", "ZERO_OR_ONE"})
"""The cardinalities that reach at most one related record."""


class _View(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )


class OntologyPropertyView(_View):
    """One property of an object, with what a read may do with it."""

    name: str
    label: Optional[str] = None
    range: Optional[str] = None
    kind: Optional[str] = None
    description: Optional[str] = None
    synonyms: List[str] = Field(default_factory=list)
    aggregations: List[str] = Field(default_factory=list)
    codes: Dict[str, str] = Field(default_factory=dict)
    filter: List[str] = Field(default_factory=list)
    measures: List[str] = Field(default_factory=list)
    group_by: bool = Field(default=False, alias="groupBy")


class OntologyObjectView(_View):
    """One object: its key, its business names and its properties."""

    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    key: Optional[str] = None
    domain: Optional[str] = None
    synonyms: List[str] = Field(default_factory=list)
    properties: List[OntologyPropertyView] = Field(default_factory=list)

    def property(self, name: str) -> Optional[OntologyPropertyView]:
        """The property named ``name``, if the object has one."""
        return next((p for p in self.properties if p.name == name), None)


class OntologyRelationshipView(_View):
    """One relationship, read in its own direction from ``source`` to ``target``."""

    name: str
    label: Optional[str] = None
    source: str = Field(alias="from")
    target: str = Field(alias="to")
    cardinality: Optional[str] = None
    inverse_of: Optional[str] = Field(default=None, alias="inverseOf")
    description: Optional[str] = None

    @property
    def to_one(self) -> bool:
        """Whether it reaches at most one record."""
        return (self.cardinality or "") in TO_ONE_CARDINALITIES


class OntologyGraphView(_View):
    """An ontology's compiled graph, and the version it was read at.

    ``etag`` is the version the service answered with; sent back as
    ``if_none_match``, it lets the service answer that nothing changed.
    """

    namespace: Optional[str] = None
    objects: List[OntologyObjectView] = Field(default_factory=list)
    relationships: List[OntologyRelationshipView] = Field(default_factory=list)
    operations: List[Dict[str, Any]] = Field(default_factory=list)
    etag: Optional[str] = None

    def object(self, name: str) -> Optional[OntologyObjectView]:
        """The object named ``name``, if the graph has one."""
        return next((o for o in self.objects if o.name == name), None)
