"""Problems the UiPath Documents API (`documents_`) answers with."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ._extractors._helpers import extract_service_prefix

if TYPE_CHECKING:
    from ._enriched_exception import EnrichedException


class DocumentsProblem(BaseModel):
    """An RFC 9457 problem from the Documents API, as an HTTP error or a failed run's `Error`.

    Branch on `code` (an open set, for example `settings-invalid`,
    `run-not-found`, or `capability-disabled-for-tenant`) and `retry`, which
    says what to do next: `FixInput` (change the request and retry), `Later`
    (send the same request again after a while), or `Never` (retrying does not
    help).
    """

    model_config = ConfigDict(populate_by_name=True, frozen=True, extra="allow")

    code: str = Field(alias="Code")
    title: Optional[str] = Field(default=None, alias="Title")
    detail: Optional[str] = Field(default=None, alias="Detail")
    status: Optional[int] = Field(default=None, alias="Status")
    retry: Optional[str] = Field(default=None, alias="Retry")
    pointer: Optional[str] = Field(
        default=None,
        alias="Pointer",
        description="A JSON Pointer to the request field at fault, such as `/Config/OutputSchema`.",
    )
    allowed: Optional[List[str]] = Field(
        default=None,
        alias="Allowed",
        description="The values the field at `pointer` accepts, when it takes one from a fixed set.",
    )
    type: Optional[str] = Field(default=None, alias="Type")

    @property
    def message(self) -> str:
        """The code with the detail (or title), for an error message."""
        reason = self.detail or self.title
        return f"{self.code}: {reason}" if reason else self.code

    @staticmethod
    def from_body(body: Any) -> Optional[DocumentsProblem]:
        """Read a problem from a parsed response body; None unless it has a `Code`."""
        if not isinstance(body, dict) or not isinstance(body.get("Code"), str):
            return None
        try:
            return DocumentsProblem.model_validate(body)
        except ValidationError:
            return None

    @staticmethod
    def from_exception(exc: BaseException) -> Optional[DocumentsProblem]:
        """Read the problem from a failed Documents API call; None for any other error."""
        from ._enriched_exception import EnrichedException as _EnrichedException

        if not isinstance(exc, _EnrichedException):
            return None
        return DocumentsProblem._from_enriched(exc)

    @staticmethod
    def _from_enriched(exc: EnrichedException) -> Optional[DocumentsProblem]:
        if extract_service_prefix(exc.url) != "documents_":
            return None
        body = exc._response_body
        if not body:
            return None
        try:
            return DocumentsProblem.from_body(json.loads(body))
        except ValueError:
            return None
