"""Ontology service package.

Provides the ``OntologyService`` client for reading a deployed ontology by id,
downloading the artifact files it was installed from, reading its graph, reading
its records (joins as field paths, counts, aggregates) and running SQL over its
objects, plus the Pydantic models for those requests and answers.
"""

from ._ontology_service import (
    DEFAULT_MAX_ARTIFACT_BYTES,
    OntologyService,
)
from .graph import (
    OntologyGraphView,
    OntologyObjectView,
    OntologyPropertyView,
    OntologyRelationshipView,
)
from .ontology import (
    ONTOLOGY_DEPLOYED_STATE,
    ArtifactDownload,
    OntologyArtifact,
    OntologyArtifactContent,
    OntologyArtifactIntegrityError,
    OntologyDetails,
    SkippedArtifact,
    SqlColumn,
    SqlResult,
)
from .records import (
    TEXT_MATCHES,
    Conditions,
    FilterOperator,
    OntologyProblem,
    OntologyProblemField,
    OntologyRecord,
    RecordsAggregateQuery,
    RecordsCount,
    RecordsCountQuery,
    RecordsExpansion,
    RecordsPage,
    RecordsPageInfo,
    RecordsQuery,
    RecordsResult,
)

__all__ = [
    "ArtifactDownload",
    "Conditions",
    "FilterOperator",
    "OntologyGraphView",
    "OntologyObjectView",
    "OntologyProblem",
    "OntologyProblemField",
    "OntologyPropertyView",
    "OntologyRecord",
    "OntologyRelationshipView",
    "RecordsAggregateQuery",
    "RecordsCount",
    "RecordsCountQuery",
    "RecordsExpansion",
    "RecordsPage",
    "RecordsPageInfo",
    "RecordsQuery",
    "RecordsResult",
    "TEXT_MATCHES",
    "DEFAULT_MAX_ARTIFACT_BYTES",
    "ONTOLOGY_DEPLOYED_STATE",
    "OntologyArtifact",
    "OntologyArtifactContent",
    "OntologyArtifactIntegrityError",
    "OntologyDetails",
    "OntologyService",
    "SkippedArtifact",
    "SqlColumn",
    "SqlResult",
]
