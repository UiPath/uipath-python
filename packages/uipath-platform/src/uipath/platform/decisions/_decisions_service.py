"""Decisions service.

Records and reads the Decisions API's Decision Object Model, served by
LLMOps at ``/llmopstenant_/api/Decisions``.
"""

from datetime import datetime
from typing import Any, List, Optional

from uipath.core.tracing import traced

from ..common._base_service import BaseService
from ..common._config import UiPathApiConfig
from ..common._execution_context import UiPathExecutionContext
from ..common._folder_context import header_folder
from ..common._models import Endpoint, RequestSpec
from .decisions import (
    Decision,
    DecisionActorKind,
    DecisionIngestAck,
    DecisionPlatform,
    DecisionResponse,
    DecisionsPage,
    DecisionSortField,
    validate_decision_id,
    validate_trace_id,
)

_DECISIONS_BASE = "/llmopstenant_/api/Decisions"

# The query body binds these enums as integers; create uses the string names.
_PLATFORM_WIRE = {
    DecisionPlatform.ACTION_CENTER: 0,
    DecisionPlatform.CODED_APP: 1,
    DecisionPlatform.VERTICAL_UI: 2,
}
_ACTOR_KIND_WIRE = {
    DecisionActorKind.AUTOMATION: 0,
    DecisionActorKind.HUMAN: 1,
    DecisionActorKind.RULE: 2,
    DecisionActorKind.AGENT: 3,
}
_SORT_WIRE = {DecisionSortField.UPDATED_AT: 0, DecisionSortField.CREATED_AT: 1}


def _iso(value: datetime) -> str:
    return value.isoformat()


class DecisionsService(BaseService):
    """Service for recording and reading decisions on a trace.

    Decisions are folder-scoped on write. Reads take an optional folder key;
    without one the read covers the tenant.
    """

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
    ) -> None:
        super().__init__(config=config, execution_context=execution_context)

    @traced(name="decisions_create", run_type="uipath")
    def create(
        self, trace_id: str, decisions: List[Decision], folder_key: str
    ) -> List[DecisionIngestAck]:
        """Write (upsert) decisions to a trace.

        Args:
            trace_id: The trace, 32 hex characters.
            decisions: The decisions to write; each ``decision_id`` is 16 hex
                characters (an OTEL span id).
            folder_key: The folder the decisions are written to.

        Returns:
            List[DecisionIngestAck]: One acknowledgement per decision, in input order.

        Raises:
            ValueError: If an id is malformed, the folder key is empty or no
                decisions are given.
        """
        spec = self._create_spec(trace_id, decisions, folder_key)
        response = self.request(
            spec.method,
            spec.endpoint,
            params=spec.params,
            json=spec.json,
            headers=spec.headers,
        ).json()
        return [DecisionIngestAck.model_validate(item) for item in response]

    @traced(name="decisions_create", run_type="uipath")
    async def create_async(
        self, trace_id: str, decisions: List[Decision], folder_key: str
    ) -> List[DecisionIngestAck]:
        """Asynchronously write (upsert) decisions to a trace.

        Args:
            trace_id: The trace, 32 hex characters.
            decisions: The decisions to write; each ``decision_id`` is 16 hex
                characters (an OTEL span id).
            folder_key: The folder the decisions are written to.

        Returns:
            List[DecisionIngestAck]: One acknowledgement per decision, in input order.

        Raises:
            ValueError: If an id is malformed, the folder key is empty or no
                decisions are given.
        """
        spec = self._create_spec(trace_id, decisions, folder_key)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                params=spec.params,
                json=spec.json,
                headers=spec.headers,
            )
        ).json()
        return [DecisionIngestAck.model_validate(item) for item in response]

    @traced(name="decisions_retrieve", run_type="uipath")
    def retrieve(
        self,
        decision_id: str,
        folder_key: Optional[str] = None,
        include_spans: Optional[bool] = None,
    ) -> DecisionResponse:
        """Get one decision by its decision id.

        Args:
            decision_id: The decision id, 16 hex characters.
            folder_key: Scope the read to this folder; tenant-wide without it.
            include_spans: Include the OTEL span. Defaults to true server-side.

        Returns:
            DecisionResponse: The decision.
        """
        spec = self._retrieve_spec(decision_id, folder_key, include_spans)
        response = self.request(
            spec.method, spec.endpoint, params=spec.params, headers=spec.headers
        ).json()
        return DecisionResponse.model_validate(response)

    @traced(name="decisions_retrieve", run_type="uipath")
    async def retrieve_async(
        self,
        decision_id: str,
        folder_key: Optional[str] = None,
        include_spans: Optional[bool] = None,
    ) -> DecisionResponse:
        """Asynchronously get one decision by its decision id.

        Args:
            decision_id: The decision id, 16 hex characters.
            folder_key: Scope the read to this folder; tenant-wide without it.
            include_spans: Include the OTEL span. Defaults to true server-side.

        Returns:
            DecisionResponse: The decision.
        """
        spec = self._retrieve_spec(decision_id, folder_key, include_spans)
        response = (
            await self.request_async(
                spec.method, spec.endpoint, params=spec.params, headers=spec.headers
            )
        ).json()
        return DecisionResponse.model_validate(response)

    @traced(name="decisions_list", run_type="uipath")
    def list(
        self,
        trace_id: Optional[str] = None,
        process_key: Optional[str] = None,
        process_name: Optional[str] = None,
        from_time: Optional[datetime] = None,
        to_time: Optional[datetime] = None,
        skip: Optional[int] = None,
        take: Optional[int] = None,
        include_spans: Optional[bool] = None,
        folder_key: Optional[str] = None,
    ) -> DecisionsPage:
        """List one page of decisions.

        Args:
            trace_id: Only decisions on this trace.
            process_key: Only decisions recorded against this process key.
            process_name: Only decisions recorded against this process name.
            from_time: Only decisions updated at or after this time.
            to_time: Only decisions updated at or before this time.
            skip: Row offset. Defaults to 0 server-side.
            take: Page size. Defaults to 50 server-side.
            include_spans: Include the OTEL span on each item. Defaults to false.
            folder_key: Scope the read to this folder; tenant-wide without it.

        Returns:
            DecisionsPage: The items and the total count.
        """
        spec = self._list_spec(
            trace_id,
            process_key,
            process_name,
            from_time,
            to_time,
            skip,
            take,
            include_spans,
            folder_key,
        )
        response = self.request(
            spec.method, spec.endpoint, params=spec.params, headers=spec.headers
        ).json()
        return DecisionsPage.model_validate(response)

    @traced(name="decisions_list", run_type="uipath")
    async def list_async(
        self,
        trace_id: Optional[str] = None,
        process_key: Optional[str] = None,
        process_name: Optional[str] = None,
        from_time: Optional[datetime] = None,
        to_time: Optional[datetime] = None,
        skip: Optional[int] = None,
        take: Optional[int] = None,
        include_spans: Optional[bool] = None,
        folder_key: Optional[str] = None,
    ) -> DecisionsPage:
        """Asynchronously list one page of decisions.

        Args:
            trace_id: Only decisions on this trace.
            process_key: Only decisions recorded against this process key.
            process_name: Only decisions recorded against this process name.
            from_time: Only decisions updated at or after this time.
            to_time: Only decisions updated at or before this time.
            skip: Row offset. Defaults to 0 server-side.
            take: Page size. Defaults to 50 server-side.
            include_spans: Include the OTEL span on each item. Defaults to false.
            folder_key: Scope the read to this folder; tenant-wide without it.

        Returns:
            DecisionsPage: The items and the total count.
        """
        spec = self._list_spec(
            trace_id,
            process_key,
            process_name,
            from_time,
            to_time,
            skip,
            take,
            include_spans,
            folder_key,
        )
        response = (
            await self.request_async(
                spec.method, spec.endpoint, params=spec.params, headers=spec.headers
            )
        ).json()
        return DecisionsPage.model_validate(response)

    @traced(name="decisions_query", run_type="uipath")
    def query(
        self,
        folder_key: Optional[str] = None,
        trace_id: Optional[str] = None,
        decision_id: Optional[str] = None,
        process_key: Optional[str] = None,
        process_name: Optional[str] = None,
        process_version: Optional[str] = None,
        instance_id: Optional[str] = None,
        element_id: Optional[str] = None,
        platform: Optional[DecisionPlatform] = None,
        actor_identity: Optional[str] = None,
        actor_kind: Optional[DecisionActorKind] = None,
        accepted_outcome: Optional[str] = None,
        origin: Optional[str] = None,
        has_overrides: Optional[bool] = None,
        from_time: Optional[datetime] = None,
        to_time: Optional[datetime] = None,
        skip: Optional[int] = None,
        take: Optional[int] = None,
        sort_by: Optional[DecisionSortField] = None,
        descending: Optional[bool] = None,
        include_spans: Optional[bool] = None,
    ) -> DecisionsPage:
        """Query decisions by identity and content.

        Every filter is optional. Content filters bound the window to the most
        recent 90 days server-side; ``effective_from`` on the page reports it.

        Args:
            folder_key: Scope the read to this folder; tenant-wide without it.
            trace_id: Only decisions on this trace.
            decision_id: Only this decision.
            process_key: Process key.
            process_name: Exact process name, case-insensitive.
            process_version: Process version.
            instance_id: Process instance id.
            element_id: Process element id.
            platform: Platform the decision was captured from.
            actor_identity: Identity of the actor.
            actor_kind: Kind of the actor.
            accepted_outcome: The accepted outcome.
            origin: Where the decision was ingested from.
            has_overrides: True for decisions where a proposal was rejected or
                rewritten, false for decisions where every proposal was kept.
            from_time: Only decisions updated at or after this time.
            to_time: Only decisions updated at or before this time.
            skip: Row offset. Defaults to 0.
            take: Page size, 1 to 200. Defaults to 50 server-side.
            sort_by: Defaults to ``UPDATED_AT`` server-side.
            descending: Defaults to true server-side.
            include_spans: Include the OTEL span on each item. Defaults to true.

        Returns:
            DecisionsPage: The items, total count and effective window start.
        """
        spec = self._query_spec(locals())
        response = self.request(
            spec.method, spec.endpoint, json=spec.json, headers=spec.headers
        ).json()
        return DecisionsPage.model_validate(response)

    @traced(name="decisions_query", run_type="uipath")
    async def query_async(
        self,
        folder_key: Optional[str] = None,
        trace_id: Optional[str] = None,
        decision_id: Optional[str] = None,
        process_key: Optional[str] = None,
        process_name: Optional[str] = None,
        process_version: Optional[str] = None,
        instance_id: Optional[str] = None,
        element_id: Optional[str] = None,
        platform: Optional[DecisionPlatform] = None,
        actor_identity: Optional[str] = None,
        actor_kind: Optional[DecisionActorKind] = None,
        accepted_outcome: Optional[str] = None,
        origin: Optional[str] = None,
        has_overrides: Optional[bool] = None,
        from_time: Optional[datetime] = None,
        to_time: Optional[datetime] = None,
        skip: Optional[int] = None,
        take: Optional[int] = None,
        sort_by: Optional[DecisionSortField] = None,
        descending: Optional[bool] = None,
        include_spans: Optional[bool] = None,
    ) -> DecisionsPage:
        """Asynchronously query decisions by identity and content.

        Takes the same filters as ``query``.

        Args:
            folder_key: Scope the read to this folder; tenant-wide without it.
            trace_id: Only decisions on this trace.
            decision_id: Only this decision.
            process_key: Process key.
            process_name: Exact process name, case-insensitive.
            process_version: Process version.
            instance_id: Process instance id.
            element_id: Process element id.
            platform: Platform the decision was captured from.
            actor_identity: Identity of the actor.
            actor_kind: Kind of the actor.
            accepted_outcome: The accepted outcome.
            origin: Where the decision was ingested from.
            has_overrides: True for decisions where a proposal was rejected or
                rewritten, false for decisions where every proposal was kept.
            from_time: Only decisions updated at or after this time.
            to_time: Only decisions updated at or before this time.
            skip: Row offset. Defaults to 0.
            take: Page size, 1 to 200. Defaults to 50 server-side.
            sort_by: Defaults to ``UPDATED_AT`` server-side.
            descending: Defaults to true server-side.
            include_spans: Include the OTEL span on each item. Defaults to true.

        Returns:
            DecisionsPage: The items, total count and effective window start.
        """
        spec = self._query_spec(locals())
        response = (
            await self.request_async(
                spec.method, spec.endpoint, json=spec.json, headers=spec.headers
            )
        ).json()
        return DecisionsPage.model_validate(response)

    def _create_spec(
        self, trace_id: str, decisions: List[Decision], folder_key: str
    ) -> RequestSpec:
        validate_trace_id(trace_id)
        if not folder_key:
            raise ValueError("folder_key is required for create")
        if not decisions:
            raise ValueError("decisions must be a non-empty list for create")
        for decision in decisions:
            validate_decision_id(decision.decision_id)
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(_DECISIONS_BASE),
            params={"traceId": trace_id},
            json=[
                decision.model_dump(mode="json", by_alias=True, exclude_none=True)
                for decision in decisions
            ],
            headers=header_folder(folder_key, None),
        )

    def _retrieve_spec(
        self,
        decision_id: str,
        folder_key: Optional[str],
        include_spans: Optional[bool],
    ) -> RequestSpec:
        validate_decision_id(decision_id)
        params: dict[str, Any] = {}
        if include_spans is not None:
            params["includeSpans"] = include_spans
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(f"{_DECISIONS_BASE}/{decision_id}"),
            params=params,
            headers=header_folder(folder_key, None),
        )

    def _list_spec(
        self,
        trace_id: Optional[str],
        process_key: Optional[str],
        process_name: Optional[str],
        from_time: Optional[datetime],
        to_time: Optional[datetime],
        skip: Optional[int],
        take: Optional[int],
        include_spans: Optional[bool],
        folder_key: Optional[str],
    ) -> RequestSpec:
        candidates: dict[str, Any] = {
            "traceId": trace_id,
            "processKey": process_key,
            "processName": process_name,
            "from": _iso(from_time) if from_time is not None else None,
            "to": _iso(to_time) if to_time is not None else None,
            "skip": skip,
            "take": take,
            "includeSpans": include_spans,
        }
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(_DECISIONS_BASE),
            params={k: v for k, v in candidates.items() if v is not None},
            headers=header_folder(folder_key, None),
        )

    def _query_spec(self, args: dict[str, Any]) -> RequestSpec:
        body: dict[str, Any] = {
            "traceId": args["trace_id"],
            "decisionId": args["decision_id"],
            "processKey": args["process_key"],
            "processName": args["process_name"],
            "processVersion": args["process_version"],
            "instanceId": args["instance_id"],
            "elementId": args["element_id"],
            "actorIdentity": args["actor_identity"],
            "acceptedOutcome": args["accepted_outcome"],
            "origin": args["origin"],
            "hasOverrides": args["has_overrides"],
            "skip": args["skip"],
            "take": args["take"],
            "descending": args["descending"],
            "includeSpans": args["include_spans"],
        }
        if args["platform"] is not None:
            body["platform"] = _PLATFORM_WIRE[DecisionPlatform(args["platform"])]
        if args["actor_kind"] is not None:
            body["actorKind"] = _ACTOR_KIND_WIRE[DecisionActorKind(args["actor_kind"])]
        if args["sort_by"] is not None:
            body["sortBy"] = _SORT_WIRE[DecisionSortField(args["sort_by"])]
        if args["from_time"] is not None:
            body["from"] = _iso(args["from_time"])
        if args["to_time"] is not None:
            body["to"] = _iso(args["to_time"])
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(f"{_DECISIONS_BASE}/query"),
            json={k: v for k, v in body.items() if v is not None},
            headers=header_folder(args["folder_key"], None),
        )
