"""Memory Spaces service.

Memory space CRUD (create/list) goes through ECS v2.
Search and escalation memory operations go through LLMOps, which
enriches traces/feedback before forwarding to ECS.
Notes and run history are read from LLMOps directly.
"""

import builtins
from typing import Any, Optional
from urllib.parse import quote

from uipath.core.tracing import traced

from ..common._base_service import BaseService
from ..common._bindings import resource_override
from ..common._config import UiPathApiConfig, resolve_execution_type
from ..common._execution_context import UiPathExecutionContext
from ..common._folder_context import FolderContext, header_folder
from ..common._models import Endpoint, RequestSpec
from ..orchestrator._folder_service import FolderService
from .memory import (
    EscalationMemoryIngestRequest,
    EscalationMemorySearchResponse,
    MemoryHistorySearchResponse,
    MemoryHistoryStep,
    MemoryNote,
    MemoryNoteSearchResponse,
    MemorySearchRequest,
    MemorySearchResponse,
    MemorySpace,
    MemorySpaceCreateRequest,
    MemorySpaceListResponse,
)

_MEMORY_SPACES_BASE = "/ecs_/v2/episodicmemories"
_LLMOPS_AGENT_BASE = "/llmopstenant_/api/Agent/memory"
# vNext search: one route for both memory types, told apart by memoryType. It is
# the only search route that takes executionType.
_LLMOPS_MEMORY_BASE = "/llmopstenant_/api/Memory"
_LLMOPS_NOTES_BASE = "/llmopstenant_/api/AgentMemoryNotes"
_LLMOPS_HISTORY_BASE = "/llmopstenant_/api/AgentMemoryHistory"
_LLMOPS_SPANS_BY_IDS = "/llmopstenant_/api/Traces/v3/spans/byIds"

# LLMOps MemoryType, which the search route binds as an integer.
_MEMORY_TYPE_EPISODIC = 0
_MEMORY_TYPE_ESCALATION = 1


def _search_body(request: MemorySearchRequest, memory_type: int) -> dict[str, Any]:
    """Build the vNext search body for one memory type.

    ``executionType`` defaults to the run's own value, so every search tells
    LLMOps whether a debug or a deployed run is asking.
    """
    body = request.model_dump(by_alias=True, exclude_none=True)
    body["memoryType"] = memory_type
    body.setdefault("executionType", resolve_execution_type())
    return body


def _history_steps(response: dict[str, Any]) -> list[MemoryHistoryStep]:
    """Read the steps, whether or not the service capitalized its keys."""
    spans = response.get("spans") or response.get("Spans") or []
    return [MemoryHistoryStep.model_validate(span) for span in spans]


class MemoryService(FolderContext, BaseService):
    """Service for Agent Memory Spaces.

    Agent Memory allows agents to persist context across jobs using dynamic
    few-shot retrieval. Memory spaces are folder-scoped and managed via ECS.
    Search is routed through LLMOps, which handles trace/feedback enrichment
    and system prompt injection. Escalation memory enables agents to recall
    previously resolved escalation outcomes.

    Notes hold what was learned across a folder's earlier runs, and run history
    is the record of the runs themselves. Both are read through LLMOps.
    """

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: FolderService,
    ) -> None:
        super().__init__(config=config, execution_context=execution_context)
        self._folders_service = folders_service

    # ── Memory space operations (ECS) ──────────────────────────────────

    @resource_override(resource_type="memorySpace")
    @traced(name="memory_create", run_type="uipath")
    def create(
        self,
        name: str,
        description: Optional[str] = None,
        is_encrypted: Optional[bool] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemorySpace:
        """Create a new memory space.

        Args:
            name: The name of the memory space (max 128 chars).
            description: Optional description (max 1024 chars).
            is_encrypted: Whether the memory space should be encrypted.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemorySpace: The created memory space.
        """
        spec = self._create_spec(
            name, description, is_encrypted, folder_key, folder_path
        )
        response = self.request(
            spec.method,
            spec.endpoint,
            json=spec.json,
            headers=spec.headers,
        ).json()
        return MemorySpace.model_validate(response)

    @resource_override(resource_type="memorySpace")
    @traced(name="memory_create", run_type="uipath")
    async def create_async(
        self,
        name: str,
        description: Optional[str] = None,
        is_encrypted: Optional[bool] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemorySpace:
        """Asynchronously create a new memory space.

        Args:
            name: The name of the memory space (max 128 chars).
            description: Optional description (max 1024 chars).
            is_encrypted: Whether the memory space should be encrypted.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemorySpace: The created memory space.
        """
        spec = self._create_spec(
            name, description, is_encrypted, folder_key, folder_path
        )
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                json=spec.json,
                headers=spec.headers,
            )
        ).json()
        return MemorySpace.model_validate(response)

    @traced(name="memory_list", run_type="uipath")
    def list(
        self,
        filter: Optional[str] = None,
        orderby: Optional[str] = None,
        top: Optional[int] = None,
        skip: Optional[int] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemorySpaceListResponse:
        """List memory spaces with optional OData query parameters.

        Args:
            filter: OData $filter expression.
            orderby: OData $orderby expression.
            top: Maximum number of results.
            skip: Number of results to skip.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemorySpaceListResponse: The list of memory spaces.
        """
        spec = self._list_spec(filter, orderby, top, skip, folder_key, folder_path)
        response = self.request(
            spec.method,
            spec.endpoint,
            params=spec.params,
            headers=spec.headers,
        ).json()
        return MemorySpaceListResponse.model_validate(response)

    @traced(name="memory_list", run_type="uipath")
    async def list_async(
        self,
        filter: Optional[str] = None,
        orderby: Optional[str] = None,
        top: Optional[int] = None,
        skip: Optional[int] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemorySpaceListResponse:
        """Asynchronously list memory spaces.

        Args:
            filter: OData $filter expression.
            orderby: OData $orderby expression.
            top: Maximum number of results.
            skip: Number of results to skip.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemorySpaceListResponse: The list of memory spaces.
        """
        spec = self._list_spec(filter, orderby, top, skip, folder_key, folder_path)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                params=spec.params,
                headers=spec.headers,
            )
        ).json()
        return MemorySpaceListResponse.model_validate(response)

    # ── Search (LLMOps) ───────────────────────────────────────────────

    @traced(name="memory_search", run_type="uipath")
    def search(
        self,
        memory_space_id: str,
        request: MemorySearchRequest,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemorySearchResponse:
        """Search a memory space via LLMOps.

        Returns search results with scores and a systemPromptInjection
        string ready for the agent loop.

        Args:
            memory_space_id: The GUID of the memory space.
            request: The search request payload.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemorySearchResponse: Results, metadata, and system prompt injection.
        """
        spec = self._search_spec(memory_space_id, folder_key, folder_path)
        response = self.request(
            spec.method,
            spec.endpoint,
            json=_search_body(request, _MEMORY_TYPE_EPISODIC),
            headers=spec.headers,
        ).json()
        return MemorySearchResponse.model_validate(response)

    @traced(name="memory_search", run_type="uipath")
    async def search_async(
        self,
        memory_space_id: str,
        request: MemorySearchRequest,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemorySearchResponse:
        """Asynchronously search a memory space via LLMOps.

        Returns search results with scores and a systemPromptInjection
        string ready for the agent loop.

        Args:
            memory_space_id: The GUID of the memory space.
            request: The search request payload.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemorySearchResponse: Results, metadata, and system prompt injection.
        """
        spec = self._search_spec(memory_space_id, folder_key, folder_path)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                json=_search_body(request, _MEMORY_TYPE_EPISODIC),
                headers=spec.headers,
            )
        ).json()
        return MemorySearchResponse.model_validate(response)

    # ── Escalation memory (LLMOps) ────────────────────────────────────

    @traced(name="memory_escalation_search", run_type="uipath")
    def escalation_search(
        self,
        memory_space_id: str,
        request: MemorySearchRequest,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> EscalationMemorySearchResponse:
        """Search escalation memory for previously resolved outcomes.

        Allows agents to recall past escalation resolutions to avoid
        re-escalating for similar situations.

        Args:
            memory_space_id: The GUID of the memory space.
            request: The search request payload (same as regular search).
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            EscalationMemorySearchResponse: Matched escalation outcomes.
        """
        spec = self._escalation_search_spec(memory_space_id, folder_key, folder_path)
        response = self.request(
            spec.method,
            spec.endpoint,
            json=_search_body(request, _MEMORY_TYPE_ESCALATION),
            headers=spec.headers,
        ).json()
        return EscalationMemorySearchResponse.model_validate(response)

    @traced(name="memory_escalation_search", run_type="uipath")
    async def escalation_search_async(
        self,
        memory_space_id: str,
        request: MemorySearchRequest,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> EscalationMemorySearchResponse:
        """Asynchronously search escalation memory for previously resolved outcomes.

        Allows agents to recall past escalation resolutions to avoid
        re-escalating for similar situations.

        Args:
            memory_space_id: The GUID of the memory space.
            request: The search request payload (same as regular search).
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            EscalationMemorySearchResponse: Matched escalation outcomes.
        """
        spec = self._escalation_search_spec(memory_space_id, folder_key, folder_path)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                json=_search_body(request, _MEMORY_TYPE_ESCALATION),
                headers=spec.headers,
            )
        ).json()
        return EscalationMemorySearchResponse.model_validate(response)

    @traced(name="memory_escalation_ingest", run_type="uipath")
    def escalation_ingest(
        self,
        memory_space_id: str,
        request: EscalationMemoryIngestRequest,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> None:
        """Ingest a resolved escalation outcome into memory.

        Persists the outcome so future agent runs can recall it
        without re-escalating.

        Args:
            memory_space_id: The GUID of the memory space.
            request: The escalation ingest payload.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.
        """
        spec = self._escalation_ingest_spec(memory_space_id, folder_key, folder_path)
        self.request(
            spec.method,
            spec.endpoint,
            json=request.model_dump(by_alias=True, exclude_none=True),
            headers=spec.headers,
        )

    @traced(name="memory_escalation_ingest", run_type="uipath")
    async def escalation_ingest_async(
        self,
        memory_space_id: str,
        request: EscalationMemoryIngestRequest,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> None:
        """Asynchronously ingest a resolved escalation outcome into memory.

        Persists the outcome so future agent runs can recall it
        without re-escalating.

        Args:
            memory_space_id: The GUID of the memory space.
            request: The escalation ingest payload.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.
        """
        spec = self._escalation_ingest_spec(memory_space_id, folder_key, folder_path)
        await self.request_async(
            spec.method,
            spec.endpoint,
            json=request.model_dump(by_alias=True, exclude_none=True),
            headers=spec.headers,
        )

    # ── Agent memory: notes and run history (LLMOps) ───────────────────

    @traced(name="memory_search_notes", run_type="uipath")
    def search_notes(
        self,
        query: Optional[str] = None,
        top: int = 10,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemoryNoteSearchResponse:
        """Search the notes kept for a folder's agents.

        This method is experimental and subject to change. It requires agent
        memory notes to be enabled for the tenant; the service answers 404 when
        they are not.

        Args:
            query: The words to look for (max 1000 chars). Leave it out to list
                the newest notes.
            top: The most notes to return (1 to 50).
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemoryNoteSearchResponse: The matching notes, best first, without their full text.
        """
        spec = self._search_notes_spec(query, top, folder_key, folder_path)
        response = self.request(
            spec.method,
            spec.endpoint,
            json=spec.json,
            headers=spec.headers,
        ).json()
        return MemoryNoteSearchResponse.model_validate(response)

    @traced(name="memory_search_notes", run_type="uipath")
    async def search_notes_async(
        self,
        query: Optional[str] = None,
        top: int = 10,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemoryNoteSearchResponse:
        """Search the notes kept for a folder's agents asynchronously.

        This method is experimental and subject to change. It requires agent
        memory notes to be enabled for the tenant; the service answers 404 when
        they are not.

        Args:
            query: The words to look for (max 1000 chars). Leave it out to list
                the newest notes.
            top: The most notes to return (1 to 50).
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemoryNoteSearchResponse: The matching notes, best first, without their full text.
        """
        spec = self._search_notes_spec(query, top, folder_key, folder_path)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                json=spec.json,
                headers=spec.headers,
            )
        ).json()
        return MemoryNoteSearchResponse.model_validate(response)

    @traced(name="memory_retrieve_note", run_type="uipath")
    def retrieve_note(
        self,
        key: str,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemoryNote:
        """Read one note in full.

        This method is experimental and subject to change.

        Args:
            key: The note's key, as returned by ``search_notes``.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemoryNote: The note, with the runs it was written from.
        """
        spec = self._retrieve_note_spec(key, folder_key, folder_path)
        response = self.request(
            spec.method,
            spec.endpoint,
            headers=spec.headers,
        ).json()
        return MemoryNote.model_validate(response)

    @traced(name="memory_retrieve_note", run_type="uipath")
    async def retrieve_note_async(
        self,
        key: str,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemoryNote:
        """Read one note in full asynchronously.

        This method is experimental and subject to change.

        Args:
            key: The note's key, as returned by ``search_notes``.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemoryNote: The note, with the runs it was written from.
        """
        spec = self._retrieve_note_spec(key, folder_key, folder_path)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                headers=spec.headers,
            )
        ).json()
        return MemoryNote.model_validate(response)

    @traced(name="memory_search_history", run_type="uipath", hide_output=True)
    def search_history(
        self,
        query: str,
        top: int = 8,
        days: int = 30,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemoryHistorySearchResponse:
        """Search what a folder's agents did in earlier runs.

        This method is experimental and subject to change. It requires agent
        memory history to be enabled for the tenant; the service answers 404
        when it is not. The results are left out of this call's own trace, so
        that a search does not become a match for the next one.

        Args:
            query: The words to look for (max 1000 chars). Put "double quotes"
                around a phrase to keep it together.
            top: The most steps to return (1 to 20).
            days: How many days back to look (1 to 90).
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemoryHistorySearchResponse: The matching steps, best first.
        """
        spec = self._search_history_spec(query, top, days, folder_key, folder_path)
        response = self.request(
            spec.method,
            spec.endpoint,
            json=spec.json,
            headers=spec.headers,
        ).json()
        return MemoryHistorySearchResponse.model_validate(response)

    @traced(name="memory_search_history", run_type="uipath", hide_output=True)
    async def search_history_async(
        self,
        query: str,
        top: int = 8,
        days: int = 30,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> MemoryHistorySearchResponse:
        """Search what a folder's agents did in earlier runs asynchronously.

        This method is experimental and subject to change. It requires agent
        memory history to be enabled for the tenant; the service answers 404
        when it is not. The results are left out of this call's own trace, so
        that a search does not become a match for the next one.

        Args:
            query: The words to look for (max 1000 chars). Put "double quotes"
                around a phrase to keep it together.
            top: The most steps to return (1 to 20).
            days: How many days back to look (1 to 90).
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            MemoryHistorySearchResponse: The matching steps, best first.
        """
        spec = self._search_history_spec(query, top, days, folder_key, folder_path)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                json=spec.json,
                headers=spec.headers,
            )
        ).json()
        return MemoryHistorySearchResponse.model_validate(response)

    @traced(name="memory_retrieve_history", run_type="uipath", hide_output=True)
    def retrieve_history(
        self,
        trace_id: str,
        span_ids: builtins.list[str],
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> builtins.list[MemoryHistoryStep]:
        """Read recorded steps of one earlier run in full.

        This method is experimental and subject to change.

        Args:
            trace_id: The run's trace ID, as returned by ``search_history``.
            span_ids: The IDs of the steps to read.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            list[MemoryHistoryStep]: The steps that were found. A missing step is left out.
                A step the caller may not see has no ``attributes``.
        """
        spec = self._retrieve_history_spec(trace_id, span_ids, folder_key, folder_path)
        response = self.request(
            spec.method,
            spec.endpoint,
            params=spec.params,
            json=spec.json,
            headers=spec.headers,
        ).json()
        return _history_steps(response)

    @traced(name="memory_retrieve_history", run_type="uipath", hide_output=True)
    async def retrieve_history_async(
        self,
        trace_id: str,
        span_ids: builtins.list[str],
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> builtins.list[MemoryHistoryStep]:
        """Read recorded steps of one earlier run in full asynchronously.

        This method is experimental and subject to change.

        Args:
            trace_id: The run's trace ID, as returned by ``search_history``.
            span_ids: The IDs of the steps to read.
            folder_key: The folder key for the operation.
            folder_path: The folder path for the operation.

        Returns:
            list[MemoryHistoryStep]: The steps that were found. A missing step is left out.
                A step the caller may not see has no ``attributes``.
        """
        spec = self._retrieve_history_spec(trace_id, span_ids, folder_key, folder_path)
        response = (
            await self.request_async(
                spec.method,
                spec.endpoint,
                params=spec.params,
                json=spec.json,
                headers=spec.headers,
            )
        ).json()
        return _history_steps(response)

    # ── Private spec builders ─────────────────────────────────────────

    def _resolve_folder(
        self,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve the folder key, supporting folder_path lookup for serverless.

        Priority:
        1. Explicit folder_key argument
        2. Explicit folder_path argument → resolve via FolderService
        3. UIPATH_FOLDER_KEY env var (via FolderContext._folder_key)
        4. UIPATH_FOLDER_PATH env var → resolve via FolderService
        """
        if folder_key is None and folder_path is not None:
            folder_key = self._folders_service.retrieve_key(folder_path=folder_path)

        if folder_key is None and folder_path is None:
            folder_key = self._folder_key or (
                self._folders_service.retrieve_key(folder_path=self._folder_path)
                if self._folder_path
                else None
            )

        return folder_key

    # -- ECS specs --

    def _create_spec(
        self,
        name: str,
        description: Optional[str],
        is_encrypted: Optional[bool],
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        body = MemorySpaceCreateRequest(
            name=name,
            description=description,
            is_encrypted=is_encrypted,
        )
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(f"{_MEMORY_SPACES_BASE}/create"),
            json=body.model_dump(by_alias=True, exclude_none=True),
            headers={**header_folder(folder_key, None)},
        )

    def _list_spec(
        self,
        filter: Optional[str],
        orderby: Optional[str],
        top: Optional[int],
        skip: Optional[int],
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        params: dict[str, Any] = {}
        if filter is not None:
            params["$filter"] = filter
        if orderby is not None:
            params["$orderby"] = orderby
        if top is not None:
            params["$top"] = top
        if skip is not None:
            params["$skip"] = skip
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(_MEMORY_SPACES_BASE),
            params=params,
            headers={**header_folder(folder_key, None)},
        )

    # -- LLMOps specs --

    def _search_spec(
        self,
        memory_space_id: str,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(f"{_LLMOPS_MEMORY_BASE}/{memory_space_id}/search"),
            headers={**header_folder(folder_key, None)},
        )

    def _escalation_search_spec(
        self,
        memory_space_id: str,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(f"{_LLMOPS_MEMORY_BASE}/{memory_space_id}/search"),
            headers={**header_folder(folder_key, None)},
        )

    def _escalation_ingest_spec(
        self,
        memory_space_id: str,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(
                f"{_LLMOPS_AGENT_BASE}/{memory_space_id}/escalation/ingest"
            ),
            headers={**header_folder(folder_key, None)},
        )

    def _search_notes_spec(
        self,
        query: Optional[str],
        top: int,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        body: dict[str, Any] = {"top": top}
        if query is not None:
            body["query"] = query
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(f"{_LLMOPS_NOTES_BASE}/search"),
            json=body,
            headers={**header_folder(folder_key, None)},
        )

    def _retrieve_note_spec(
        self,
        key: str,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        return RequestSpec(
            method="GET",
            endpoint=Endpoint(f"{_LLMOPS_NOTES_BASE}/{quote(key, safe='')}"),
            headers={**header_folder(folder_key, None)},
        )

    def _search_history_spec(
        self,
        query: str,
        top: int,
        days: int,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(f"{_LLMOPS_HISTORY_BASE}/search"),
            json={"query": query, "top": top, "days": days},
            headers={**header_folder(folder_key, None)},
        )

    def _retrieve_history_spec(
        self,
        trace_id: str,
        span_ids: builtins.list[str],
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> RequestSpec:
        folder_key = self._resolve_folder(folder_key, folder_path)
        return RequestSpec(
            method="POST",
            endpoint=Endpoint(_LLMOPS_SPANS_BY_IDS),
            params={"traceId": trace_id},
            json=span_ids,
            headers={**header_folder(folder_key, None)},
        )
