"""Implementation of UiPath resume trigger protocols."""

import json
import os
import uuid
from functools import cache
from typing import Any

from uipath.core.errors import (
    ErrorCategory,
    UiPathFaultedTriggerError,
    UiPathPendingTriggerError,
)
from uipath.core.serialization import serialize_object
from uipath.core.triggers import (
    UiPathApiTrigger,
    UiPathIntegrationTrigger,
    UiPathResumeTrigger,
    UiPathResumeTriggerName,
    UiPathResumeTriggerType,
)

from uipath.platform import UiPath
from uipath.platform.action_center import Task
from uipath.platform.action_center.tasks import TaskStatus
from uipath.platform.common._config import UiPathConfig
from uipath.platform.common.interrupt_models import (
    CreateBatchTransform,
    CreateDeepRag,
    CreateDeepRagRaw,
    CreateEphemeralIndex,
    CreateEphemeralIndexRaw,
    CreateEscalation,
    CreateTask,
    DocumentExtraction,
    DocumentExtractionValidation,
    InvokeProcess,
    InvokeProcessRaw,
    InvokeSystemAgent,
    WaitBatchTransform,
    WaitDeepRag,
    WaitDeepRagRaw,
    WaitDocumentExtraction,
    WaitDocumentExtractionValidation,
    WaitEphemeralIndex,
    WaitEphemeralIndexRaw,
    WaitEscalation,
    WaitIntegrationEvent,
    WaitJob,
    WaitJobRaw,
    WaitSystemAgent,
    WaitTask,
    WaitUntil,
)
from uipath.platform.connections import EventArguments
from uipath.platform.context_grounding import DeepRagStatus, IndexStatus
from uipath.platform.context_grounding.context_grounding_index import (
    ContextGroundingIndex,
)
from uipath.platform.documents import DocumentsService, DocumentsServiceV2
from uipath.platform.errors import (
    BatchTransformFailedException,
    BatchTransformNotCompleteException,
    ContextGroundingIndexNotFoundError,
    EnrichedException,
    OperationNotCompleteException,
)
from uipath.platform.orchestrator.job import JobState
from uipath.platform.resume_triggers._enums import (
    ExternalTrigger,
    ExternalTriggerType,
    PropertyName,
    TriggerMarker,
)


def _documents_service(
    uipath: UiPath, api_version: str | None
) -> DocumentsService | DocumentsServiceV2:
    """Returns the documents service for a DU Framework API version.

    Triggers created before API v2 support have no version: they ran on API v1.1.
    """
    if api_version is None or api_version == "1.1":
        return uipath.documents
    if api_version == "2.0":
        return uipath.documents_v2
    raise UiPathFaultedTriggerError(
        ErrorCategory.SYSTEM,
        f"Unsupported DU Framework API version: {api_version}",
    )


# Auth (job token), timeouts, conflicts and throttling are not the caller's fault.
_SYSTEM_CLIENT_STATUSES = frozenset({401, 408, 409, 429})


def _trigger_creation_category(error: Exception) -> ErrorCategory:
    if (
        isinstance(error, EnrichedException)
        and 400 <= error.status_code < 500
        and error.status_code not in _SYSTEM_CLIENT_STATUSES
    ):
        return ErrorCategory.USER
    return ErrorCategory.SYSTEM


def _try_convert_to_json_format(value: str | None) -> Any:
    """Attempts to parse a string as JSON and returns the parsed object or original string.

    Args:
        value: The string value to attempt JSON parsing on.

    Returns:
        The parsed JSON object if successful, otherwise the original string value.
    """
    try:
        if not value:
            return None
        return json.loads(value)
    except json.decoder.JSONDecodeError:
        return value


class UiPathResumeTriggerReader:
    """Handles reading and retrieving Human-In-The-Loop (HITL) data from UiPath services.

    Implements UiPathResumeTriggerReaderProtocol.
    """

    def _extract_field(self, field_name: str, payload: Any) -> str | None:
        """Extracts a field from the payload and returns it if it exists."""
        if not payload:
            return payload

        if isinstance(payload, dict):
            return payload.get(field_name)

        # 2.3.0 remove
        try:
            payload_dict = json.loads(payload)
            return payload_dict.get(field_name)
        except json.decoder.JSONDecodeError:
            return None

    async def read_trigger(self, trigger: UiPathResumeTrigger) -> Any | None:
        """Read a resume trigger and convert it to runtime-compatible input.

        This method retrieves data from UiPath services (Actions, Jobs, API)
        based on the trigger type and returns it in a format that the
        runtime can use to resume execution.

        Args:
            trigger: The resume trigger to read

        Returns:
            The data retrieved from UiPath services, ready to be used
            as resume input. Format depends on trigger type:
            - TASK: Task data (possibly with escalation processing)
            - JOB: Job output data
            - API: API payload
            Returns None if no data is available.

        Raises:
            UiPathRuntimeError: If reading fails, job failed, API connection failed,
                trigger type is unknown, or HITL feedback retrieval failed.
        """

        @cache
        def get_uipath() -> UiPath:
            return UiPath()

        match trigger.trigger_type:
            case UiPathResumeTriggerType.TIMER:
                return {"resumeTime": serialize_object(trigger.resume_time)}

            case UiPathResumeTriggerType.TASK:
                if trigger.item_key:
                    task: Task = await get_uipath().tasks.retrieve_async(
                        trigger.item_key,
                        app_folder_key=trigger.folder_key,
                        app_folder_path=trigger.folder_path,
                        app_name=self._extract_field("app_name", trigger.payload),
                    )
                    pending_status = TaskStatus.PENDING.value
                    unassigned_status = TaskStatus.UNASSIGNED.value

                    if (
                        task.status in (pending_status, unassigned_status)
                        and not task.is_deleted
                    ):
                        # 2.3.0 remove (task.status will already be the enum)
                        current_status = (
                            TaskStatus(task.status).name
                            if isinstance(task.status, int)
                            else "Unknown"
                        )
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"Task is not completed yet. Current status: {current_status}",
                        )

                    if trigger.trigger_name == UiPathResumeTriggerName.ESCALATION:
                        return task

                    # if task is deleted, raise error only for Task models
                    # for escalations we return the task object to allow graceful handling down the stream
                    if task.is_deleted:
                        raise UiPathFaultedTriggerError(
                            ErrorCategory.USER,
                            f"The {task.title} task was deleted",
                        )

                    trigger_response = task.data
                    if not bool(trigger_response):
                        # 2.3.0 change to task.status.name
                        assert isinstance(task.status, int)
                        trigger_response = {
                            "status": TaskStatus(task.status).name.lower(),
                            PropertyName.INTERNAL.value: TriggerMarker.NO_CONTENT.value,
                        }

                    return trigger_response

            case UiPathResumeTriggerType.JOB:
                if trigger.item_key:
                    job = await get_uipath().jobs.retrieve_async(
                        trigger.item_key,
                        folder_key=trigger.folder_key,
                        folder_path=trigger.folder_path,
                        process_name=self._extract_field("name", trigger.payload),
                    )

                    job_state = (job.state or "").lower()
                    successful_state = JobState.SUCCESSFUL.value
                    faulted_state = JobState.FAULTED.value
                    running_state = JobState.RUNNING.value
                    pending_state = JobState.PENDING.value
                    resumed_state = JobState.RESUMED.value
                    suspended_state = JobState.SUSPENDED.value

                    if job_state in (
                        pending_state,
                        running_state,
                        suspended_state,
                        resumed_state,
                    ):
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"Job is not finished yet. Current state: {job_state}",
                        )

                    if trigger.trigger_name == UiPathResumeTriggerName.JOB_RAW:
                        return job

                    if job_state != successful_state:
                        job_error = (
                            _try_convert_to_json_format(str(job.job_error or job.info))
                            or "Job error unavailable."
                            if job_state == faulted_state
                            else f"Job {job.key} is {job_state}."
                        )
                        raise UiPathFaultedTriggerError(
                            ErrorCategory.USER,
                            f"Process did not finish successfully. Error: {job_error}",
                        )

                    output_data = await get_uipath().jobs.extract_output_async(job)
                    trigger_response = _try_convert_to_json_format(output_data)

                    # if response is an empty dictionary, use job state as placeholder value
                    if isinstance(trigger_response, dict) and not bool(
                        trigger_response
                    ):
                        # 2.3.0 change to job_state.value
                        trigger_response = {
                            "state": job_state,
                            PropertyName.INTERNAL.value: TriggerMarker.NO_CONTENT.value,
                        }

                    return trigger_response
            case UiPathResumeTriggerType.DEEP_RAG:
                if trigger.item_key:
                    deep_rag = (
                        await get_uipath().context_grounding.retrieve_deep_rag_async(
                            trigger.item_key,
                            index_name=self._extract_field(
                                "index_name", trigger.payload
                            ),
                        )
                    )
                    deep_rag_status = deep_rag.last_deep_rag_status

                    if deep_rag_status in (
                        DeepRagStatus.QUEUED,
                        DeepRagStatus.IN_PROGRESS,
                    ):
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"DeepRag is not finished yet. Current status: {deep_rag_status}",
                        )

                    if trigger.trigger_name == UiPathResumeTriggerName.DEEP_RAG_RAW:
                        return deep_rag

                    if deep_rag_status != DeepRagStatus.SUCCESSFUL:
                        raise UiPathFaultedTriggerError(
                            ErrorCategory.SYSTEM,
                            f"DeepRag '{deep_rag.name}' did not finish successfully.",
                            deep_rag.failure_reason or "",
                        )

                    trigger_response = deep_rag.content

                    # if response is an empty dictionary, use Deep Rag state as placeholder value
                    if not trigger_response:
                        trigger_response = {
                            "status": deep_rag_status,
                            PropertyName.INTERNAL.value: TriggerMarker.NO_CONTENT.value,
                        }
                    else:
                        trigger_response = trigger_response.model_dump()
                        trigger_response["deepRagId"] = trigger.item_key

                    return trigger_response

            case UiPathResumeTriggerType.INDEX_INGESTION:
                if trigger.item_key:
                    index = await get_uipath().context_grounding.retrieve_by_id_async(
                        trigger.item_key
                    )

                    ephemeral_index = ContextGroundingIndex(**index)

                    ephemeral_index_status = ephemeral_index.last_ingestion_status

                    if ephemeral_index_status in (
                        IndexStatus.QUEUED,
                        IndexStatus.IN_PROGRESS,
                    ):
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"Index ingestion is not finished yet. Current status: {ephemeral_index_status}",
                        )

                    if (
                        trigger.trigger_name
                        == UiPathResumeTriggerName.INDEX_INGESTION_RAW
                    ):
                        return ephemeral_index

                    if ephemeral_index_status != IndexStatus.SUCCESSFUL:
                        raise UiPathFaultedTriggerError(
                            ErrorCategory.SYSTEM,
                            f"Index ingestion '{ephemeral_index.name}' did not finish successfully.",
                        )

                    trigger_response = ephemeral_index.model_dump()

                    return trigger_response

            case UiPathResumeTriggerType.BATCH_RAG:
                if trigger.item_key:
                    destination_path = self._extract_field(
                        "destination_path", trigger.payload
                    )
                    assert destination_path is not None
                    try:
                        await get_uipath().context_grounding.download_batch_transform_result_async(
                            trigger.item_key,
                            destination_path,
                            validate_status=True,
                            index_name=self._extract_field(
                                "index_name", trigger.payload
                            ),
                        )
                    except BatchTransformFailedException as e:
                        raise UiPathFaultedTriggerError(
                            ErrorCategory.SYSTEM,
                            f"{e.message}",
                        ) from e
                    except BatchTransformNotCompleteException as e:
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"{e.message}",
                        ) from e

                    return f"Batch transform completed. Modified file available at {os.path.abspath(destination_path)}"

            case UiPathResumeTriggerType.IXP_EXTRACTION:
                if trigger.item_key:
                    project_id = self._extract_field("project_id", trigger.payload)
                    tag = self._extract_field("tag", trigger.payload)

                    assert project_id is not None
                    assert tag is not None

                    documents = _documents_service(
                        get_uipath(),
                        self._extract_field("api_version", trigger.payload),
                    )
                    try:
                        extraction_response = (
                            await documents.retrieve_ixp_extraction_result_async(
                                project_id, tag, trigger.item_key
                            )
                        )
                    except OperationNotCompleteException as e:
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"{e.message}",
                        ) from e

                    return extraction_response.model_dump()

            case UiPathResumeTriggerType.IXP_VS_ESCALATION:
                if trigger.item_key:
                    project_id = self._extract_field("project_id", trigger.payload)
                    tag = self._extract_field("tag", trigger.payload)

                    assert project_id is not None
                    assert tag is not None
                    documents = _documents_service(
                        get_uipath(),
                        self._extract_field("api_version", trigger.payload),
                    )
                    try:
                        escalation_response = await documents.retrieve_ixp_extraction_validation_result_async(
                            project_id, tag, trigger.item_key
                        )
                    except OperationNotCompleteException as e:
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"{e.message}",
                        ) from e

                    pending_status_name = TaskStatus.PENDING.name.lower()
                    unassigned_status_name = TaskStatus.UNASSIGNED.name.lower()

                    current_status = escalation_response.action_data["status"].lower()
                    if current_status in (pending_status_name, unassigned_status_name):
                        raise UiPathPendingTriggerError(
                            ErrorCategory.SYSTEM,
                            f"Document extraction escalation task is not completed yet. Current status: {current_status}",
                        )

                    return escalation_response.model_dump()

            case UiPathResumeTriggerType.API:
                if trigger.api_resume and trigger.api_resume.inbox_id:
                    try:
                        return await get_uipath().jobs.retrieve_api_payload_async(
                            trigger.api_resume.inbox_id
                        )
                    except Exception as e:
                        raise UiPathFaultedTriggerError(
                            ErrorCategory.SYSTEM,
                            f"Failed to get trigger payload"
                            f"Error fetching API trigger payload for inbox {trigger.api_resume.inbox_id}: {str(e)}",
                        ) from e

            case UiPathResumeTriggerType.INBOX:
                if trigger.integration_resume and trigger.integration_resume.inbox_id:
                    try:
                        inbox_payload = (
                            await get_uipath().jobs.retrieve_inbox_payload_async(
                                trigger.integration_resume.inbox_id
                            )
                        )
                        event_args = EventArguments.model_validate(inbox_payload)
                        return (
                            await get_uipath().connections.retrieve_event_payload_async(
                                event_args
                            )
                        )
                    except Exception as e:
                        raise UiPathFaultedTriggerError(
                            ErrorCategory.SYSTEM,
                            f"Failed to get trigger payload"
                            f"Error fetching Inbox trigger payload for inbox {trigger.integration_resume.inbox_id}: {str(e)}",
                        ) from e

            case _:
                raise UiPathFaultedTriggerError(
                    ErrorCategory.SYSTEM,
                    f"Unexpected trigger type received"
                    f"Trigger type :{type(trigger.trigger_type)} is invalid",
                )

        raise UiPathFaultedTriggerError(
            ErrorCategory.SYSTEM, "Failed to receive payload from HITL action"
        )


class UiPathResumeTriggerCreator:
    """Creates resume triggers from suspend values.

    Implements UiPathResumeTriggerCreatorProtocol.
    """

    async def create_triggers(self, suspend_value: Any) -> list[UiPathResumeTrigger]:
        """Create resume triggers from a suspend value.

        Most values create a single trigger. A list or tuple creates sibling
        triggers for the same interrupt; whichever one fires first resumes it.
        """
        if isinstance(suspend_value, (list, tuple)):
            if not suspend_value:
                raise ValueError("At least one interrupt model is required.")
            return [
                await self.create_trigger(child_suspend_value)
                for child_suspend_value in suspend_value
            ]

        resume_trigger = await self.create_trigger(suspend_value)
        return [resume_trigger]

    async def create_trigger(self, suspend_value: Any) -> UiPathResumeTrigger:
        """Create a resume trigger from a suspend value.

        This method processes the input value and creates an appropriate resume trigger
        for HITL scenarios. It handles different input types:
        - Tasks: Creates or references UiPath tasks with folder information
        - Jobs: Invokes processes or references existing jobs with folder information
        - API: Creates API triggers with generated inbox IDs

        Args:
            suspend_value: The value that caused the suspension.
                Can be UiPath models (CreateTask, InvokeProcess, etc.),
                strings, or any other value that needs HITL processing.

        Returns:
            UiPathResumeTrigger ready to be persisted

        Raises:
            UiPathRuntimeError: If action/job creation fails, escalation fails, or an
                unknown model type is encountered.
            Exception: If any underlying UiPath service calls fail.
        """
        trigger_type: UiPathResumeTriggerType | None = None
        try:
            trigger_type = self._determine_trigger_type(suspend_value)
            trigger_name = self._determine_trigger_name(suspend_value)

            resume_trigger = UiPathResumeTrigger(
                trigger_type=trigger_type,
                trigger_name=trigger_name,
                payload=serialize_object(suspend_value),
            )

            match trigger_type:
                case UiPathResumeTriggerType.TASK:
                    await self._handle_task_trigger(suspend_value, resume_trigger)

                case UiPathResumeTriggerType.JOB:
                    await self._handle_job_trigger(suspend_value, resume_trigger)

                case UiPathResumeTriggerType.API:
                    self._handle_api_trigger(suspend_value, resume_trigger)

                case UiPathResumeTriggerType.INBOX:
                    await self._handle_inbox_trigger(suspend_value, resume_trigger)

                case UiPathResumeTriggerType.TIMER:
                    self._handle_time_trigger(suspend_value, resume_trigger)

                case UiPathResumeTriggerType.DEEP_RAG:
                    await self._handle_deep_rag_job_trigger(
                        suspend_value, resume_trigger
                    )
                case UiPathResumeTriggerType.INDEX_INGESTION:
                    await self._handle_ephemeral_index_job_trigger(
                        suspend_value, resume_trigger
                    )
                case UiPathResumeTriggerType.BATCH_RAG:
                    await self._handle_batch_rag_job_trigger(
                        suspend_value, resume_trigger
                    )
                case UiPathResumeTriggerType.IXP_EXTRACTION:
                    await self._handle_ixp_extraction_trigger(
                        suspend_value, resume_trigger
                    )
                case UiPathResumeTriggerType.IXP_VS_ESCALATION:
                    await self._handle_ixp_vs_escalation_trigger(
                        suspend_value, resume_trigger
                    )
                case _:
                    raise UiPathFaultedTriggerError(
                        ErrorCategory.SYSTEM,
                        f"Unexpected model received"
                        f"{type(suspend_value)} is not a valid Human-In-The-Loop model",
                    )
        except UiPathFaultedTriggerError:
            raise
        except Exception as e:
            message = (
                f"Failed to create resume trigger of type {trigger_type.value}"
                if trigger_type is not None
                else "Failed to create resume trigger"
            )
            raise UiPathFaultedTriggerError(
                _trigger_creation_category(e), message, str(e)
            ) from e
        return resume_trigger

    async def _create_external_trigger(self, external_trigger: ExternalTrigger):
        """Creates an external trigger in orchestrator."""
        # only create external trigger entities for non-debug runs
        if not UiPathConfig.job_key:
            return

        uipath = UiPath()
        try:
            await uipath.api_client.request_async(
                method="POST",
                url="orchestrator_/api/JobTriggers/SaveExternalTrigger",
                json=external_trigger.model_dump(by_alias=True),
            )
        except Exception as e:
            # Our own call: a 4xx here is not the caller's fault.
            raise UiPathFaultedTriggerError(
                ErrorCategory.SYSTEM,
                "Failed to register the resume trigger with Orchestrator",
                str(e),
            ) from e

    def _determine_trigger_type(self, value: Any) -> UiPathResumeTriggerType:
        """Determines the resume trigger type based on the input value.

        Args:
            value: The suspend value to analyze

        Returns:
            The appropriate UiPathResumeTriggerType based on the input value type.
        """
        if isinstance(value, (CreateTask, WaitTask, CreateEscalation, WaitEscalation)):
            return UiPathResumeTriggerType.TASK
        if isinstance(
            value,
            (
                InvokeProcess,
                InvokeProcessRaw,
                WaitJob,
                WaitJobRaw,
                InvokeSystemAgent,
                WaitSystemAgent,
            ),
        ):
            return UiPathResumeTriggerType.JOB
        if isinstance(
            value, (CreateDeepRag, CreateDeepRagRaw, WaitDeepRag, WaitDeepRagRaw)
        ):
            return UiPathResumeTriggerType.DEEP_RAG
        if isinstance(value, (CreateEphemeralIndex, WaitEphemeralIndex)):
            return UiPathResumeTriggerType.INDEX_INGESTION
        if isinstance(value, (CreateBatchTransform, WaitBatchTransform)):
            return UiPathResumeTriggerType.BATCH_RAG
        if isinstance(value, (DocumentExtraction, WaitDocumentExtraction)):
            return UiPathResumeTriggerType.IXP_EXTRACTION
        if isinstance(
            value, (DocumentExtractionValidation, WaitDocumentExtractionValidation)
        ):
            return UiPathResumeTriggerType.IXP_VS_ESCALATION
        if isinstance(value, WaitIntegrationEvent):
            return UiPathResumeTriggerType.INBOX
        if isinstance(value, WaitUntil):
            return UiPathResumeTriggerType.TIMER
        # default to API trigger
        return UiPathResumeTriggerType.API

    def _determine_trigger_name(self, value: Any) -> UiPathResumeTriggerName:
        """Determines the resume trigger name based on the input value.

        Args:
            value: The suspend value to analyze

        Returns:
            The appropriate UiPathResumeTriggerName based on the input value type.
        """
        if isinstance(value, (CreateEscalation, WaitEscalation)):
            return UiPathResumeTriggerName.ESCALATION
        if isinstance(value, (CreateTask, WaitTask)):
            return UiPathResumeTriggerName.TASK
        if isinstance(value, (InvokeProcessRaw, WaitJobRaw)):
            return UiPathResumeTriggerName.JOB_RAW
        if isinstance(
            value, (InvokeProcess, WaitJob, InvokeSystemAgent, WaitSystemAgent)
        ):
            return UiPathResumeTriggerName.JOB
        if isinstance(value, (CreateDeepRagRaw, WaitDeepRagRaw)):
            return UiPathResumeTriggerName.DEEP_RAG_RAW
        if isinstance(value, (CreateDeepRag, WaitDeepRag)):
            return UiPathResumeTriggerName.DEEP_RAG
        if isinstance(value, (CreateEphemeralIndexRaw, WaitEphemeralIndexRaw)):
            return UiPathResumeTriggerName.INDEX_INGESTION_RAW
        if isinstance(value, (CreateEphemeralIndex, WaitEphemeralIndex)):
            return UiPathResumeTriggerName.INDEX_INGESTION
        if isinstance(value, (CreateBatchTransform, WaitBatchTransform)):
            return UiPathResumeTriggerName.BATCH_RAG
        if isinstance(value, (DocumentExtraction, WaitDocumentExtraction)):
            return UiPathResumeTriggerName.EXTRACTION
        if isinstance(value, WaitIntegrationEvent):
            return UiPathResumeTriggerName.INBOX
        if isinstance(value, WaitUntil):
            return UiPathResumeTriggerName.TIMER
        # default to API trigger
        return UiPathResumeTriggerName.API

    async def _handle_task_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle task-type resume triggers.

        Args:
            value: The suspend value (CreateTask or WaitTask)
            resume_trigger: The resume trigger to populate
        """
        resume_trigger.folder_path = value.app_folder_path
        resume_trigger.folder_key = value.app_folder_key

        if isinstance(value, (WaitTask, WaitEscalation)):
            resume_trigger.item_key = value.action.key
        elif isinstance(value, (CreateTask, CreateEscalation)):
            uipath = UiPath()
            action = await uipath.tasks.create_async(
                title=value.title,
                app_name=value.app_name if value.app_name else "",
                app_folder_path=value.app_folder_path or None,
                app_folder_key=value.app_folder_key or None,
                app_key=value.app_key if value.app_key else "",
                assignee=value.assignee if value.assignee else "",
                recipient=value.recipient if value.recipient else "",
                data=value.data,
                priority=value.priority,
                labels=value.labels,
                is_actionable_message_enabled=value.is_actionable_message_enabled,
                actionable_message_metadata=value.actionable_message_metadata,
                task_source_metadata=value.task_source_metadata,
                source_name=value.source_name,
            )
            if not action:
                raise Exception("Failed to create action")
            resume_trigger.item_key = action.key

    async def _handle_deep_rag_job_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle Deep RAG resume triggers.

        Args:
            value: The suspend value (CreateDeepRag or WaitDeepRag)
            resume_trigger: The resume trigger to populate
        """
        resume_trigger.folder_path = value.index_folder_path
        resume_trigger.folder_key = value.index_folder_key
        if isinstance(value, WaitDeepRag):
            resume_trigger.item_key = value.deep_rag.id
        elif isinstance(value, CreateDeepRag):
            uipath = UiPath()
            try:
                if value.attachments is not None:
                    deep_rag = await uipath.context_grounding.start_deep_rag_from_attachments_async(
                        name=value.name,
                        prompt=value.prompt,
                        attachments=value.attachments,
                        citation_mode=value.citation_mode,
                        folder_path=value.index_folder_path,
                        folder_key=value.index_folder_key,
                    )
                elif value.is_ephemeral_index:
                    deep_rag = (
                        await uipath.context_grounding.start_deep_rag_ephemeral_async(
                            name=value.name,
                            index_id=value.index_id,
                            prompt=value.prompt,
                            glob_pattern=value.glob_pattern,
                            citation_mode=value.citation_mode,
                        )
                    )
                else:
                    deep_rag = await uipath.context_grounding.start_deep_rag_async(
                        name=value.name,
                        index_name=value.index_name,
                        index_id=value.index_id,
                        prompt=value.prompt,
                        glob_pattern=value.glob_pattern,
                        citation_mode=value.citation_mode,
                        folder_path=value.index_folder_path,
                        folder_key=value.index_folder_key,
                    )
            except ContextGroundingIndexNotFoundError as e:
                raise UiPathFaultedTriggerError(
                    ErrorCategory.DEPLOYMENT,
                    "Context grounding index not found. Check that the index is "
                    "deployed and available in the configured folder.",
                    str(e),
                ) from e
            if not deep_rag:
                raise Exception("Failed to start deep rag")

            resume_trigger.item_key = deep_rag.id

        assert resume_trigger.item_key
        await self._create_external_trigger(
            ExternalTrigger(
                type=ExternalTriggerType.DEEP_RAG, external_id=resume_trigger.item_key
            )
        )

    async def _handle_ephemeral_index_job_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle ephemeral index.

        Args:
            value: The suspend value (CreateEphemeralIndex or WaitEphemeralIndex)
            resume_trigger: The resume trigger to populate

        """
        if isinstance(value, WaitEphemeralIndex):
            resume_trigger.item_key = value.index.id
        elif isinstance(value, CreateEphemeralIndex):
            uipath = UiPath()
            ephemeral_index = (
                await uipath.context_grounding.create_ephemeral_index_async(
                    usage=value.usage,
                    attachments=value.attachments,
                )
            )
            if not ephemeral_index:
                raise Exception("Failed to create ephemeral index")
            resume_trigger.item_key = ephemeral_index.id

        assert resume_trigger.item_key
        await self._create_external_trigger(
            ExternalTrigger(
                type=ExternalTriggerType.INDEX_INGESTION,
                external_id=resume_trigger.item_key,
            )
        )

    async def _handle_batch_rag_job_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle batch transform resume triggers.

        Args:
            value: The suspend value (CreateBatchTransform or WaitBatchTransform)
            resume_trigger: The resume trigger to populate
        """
        resume_trigger.folder_path = value.index_folder_path
        resume_trigger.folder_key = value.index_folder_key
        if isinstance(value, WaitBatchTransform):
            resume_trigger.item_key = value.batch_transform.id
        elif isinstance(value, CreateBatchTransform):
            uipath = UiPath()
            try:
                if value.attachment is not None:
                    batch_transform = await uipath.context_grounding.start_batch_transform_from_attachment_async(
                        name=value.name,
                        prompt=value.prompt,
                        output_columns=value.output_columns,
                        attachment=value.attachment,
                        enable_web_search_grounding=value.enable_web_search_grounding,
                        folder_path=value.index_folder_path,
                        folder_key=value.index_folder_key,
                    )
                elif value.is_ephemeral_index:
                    batch_transform = await uipath.context_grounding.start_batch_transform_ephemeral_async(
                        name=value.name,
                        index_id=value.index_id,
                        prompt=value.prompt,
                        output_columns=value.output_columns,
                        storage_bucket_folder_path_prefix=value.storage_bucket_folder_path_prefix,
                        enable_web_search_grounding=value.enable_web_search_grounding,
                    )
                else:
                    batch_transform = await uipath.context_grounding.start_batch_transform_async(
                        name=value.name,
                        index_name=value.index_name,
                        index_id=value.index_id,
                        prompt=value.prompt,
                        output_columns=value.output_columns,
                        storage_bucket_folder_path_prefix=value.storage_bucket_folder_path_prefix,
                        enable_web_search_grounding=value.enable_web_search_grounding,
                        folder_path=value.index_folder_path,
                        folder_key=value.index_folder_key,
                    )
            except ContextGroundingIndexNotFoundError as e:
                raise UiPathFaultedTriggerError(
                    ErrorCategory.DEPLOYMENT,
                    "Context grounding index not found. Check that the index is "
                    "deployed and available in the configured folder.",
                    str(e),
                ) from e
            if not batch_transform:
                raise Exception("Failed to start batch transform")

            resume_trigger.item_key = batch_transform.id

        assert resume_trigger.item_key
        await self._create_external_trigger(
            ExternalTrigger(
                type=ExternalTriggerType.BATCH_RAG,
                external_id=resume_trigger.item_key,
            )
        )

    async def _handle_ixp_extraction_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle IXP Extraction resume triggers.

        Args:
            value: The suspend value (DocumentExtraction or WaitDocumentExtraction)
            resume_trigger: The resume trigger to populate
        """
        resume_trigger.folder_path = resume_trigger.folder_key = None
        if isinstance(value, WaitDocumentExtraction):
            resume_trigger.item_key = value.extraction.operation_id
            # add project_id and tag to the payload dict (needed when reading the trigger)
            assert isinstance(resume_trigger.payload, dict)
            resume_trigger.payload.setdefault("project_id", value.extraction.project_id)
            resume_trigger.payload.setdefault("tag", value.extraction.tag)
            resume_trigger.payload.setdefault(
                "api_version", value.extraction.api_version
            )
        elif isinstance(value, DocumentExtraction):
            documents = _documents_service(UiPath(), value.api_version)
            document_extraction = await documents.start_ixp_extraction_async(
                project_name=value.project_name,
                tag=value.tag,
                file=value.file,
                file_path=value.file_path,
            )
            if not document_extraction:
                raise Exception("Failed to start document extraction")

            resume_trigger.item_key = document_extraction.operation_id

            # add project_id and tag to the payload dict (needed when reading the trigger)
            assert isinstance(resume_trigger.payload, dict)
            resume_trigger.payload.setdefault(
                "project_id", document_extraction.project_id
            )
            resume_trigger.payload.setdefault("tag", document_extraction.tag)
            resume_trigger.payload.setdefault(
                "api_version", document_extraction.api_version
            )

        assert resume_trigger.item_key
        await self._create_external_trigger(
            ExternalTrigger(
                type=ExternalTriggerType.IXP_EXTRACTION,
                external_id=resume_trigger.item_key,
            )
        )

    async def _handle_ixp_vs_escalation_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle IXP VS Escalation resume triggers.

        Args:
            value: The suspend value (DocumentExtractionValidation or WaitDocumentExtractionValidation)
            resume_trigger: The resume trigger to populate
        """
        resume_trigger.folder_path = resume_trigger.folder_key = None

        if isinstance(value, WaitDocumentExtractionValidation):
            resume_trigger.item_key = value.extraction_validation.operation_id

            # add project_id and tag to the payload dict (needed when reading the trigger)
            assert isinstance(resume_trigger.payload, dict)
            resume_trigger.payload.setdefault(
                "project_id", value.extraction_validation.project_id
            )
            resume_trigger.payload.setdefault("tag", value.extraction_validation.tag)
            resume_trigger.payload.setdefault(
                "api_version", value.extraction_validation.api_version
            )
        elif isinstance(value, DocumentExtractionValidation):
            documents = _documents_service(
                UiPath(), value.extraction_response.api_version
            )
            extraction_validation = (
                await documents.start_ixp_extraction_validation_async(
                    extraction_response=value.extraction_response,
                    action_title=value.action_title,
                    action_priority=value.action_priority,
                    action_folder=value.action_folder,
                    storage_bucket_name=value.storage_bucket_name,
                    storage_bucket_directory_path=value.storage_bucket_directory_path,
                )
            )
            if not extraction_validation:
                raise Exception("Failed to start extraction validation")

            resume_trigger.item_key = extraction_validation.operation_id

            # add project_id and tag to the payload dict (needed when reading the trigger)
            assert isinstance(resume_trigger.payload, dict)
            resume_trigger.payload.setdefault(
                "project_id", extraction_validation.project_id
            )
            resume_trigger.payload.setdefault("tag", extraction_validation.tag)
            resume_trigger.payload.setdefault(
                "api_version", extraction_validation.api_version
            )

        assert resume_trigger.item_key
        await self._create_external_trigger(
            ExternalTrigger(
                type=ExternalTriggerType.IXP_VS_ESCALATION,
                external_id=resume_trigger.item_key,
            )
        )

    async def _handle_job_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle job-type resume triggers.

        Args:
            value: The suspend value (InvokeProcess, WaitJob, InvokeSystemAgent, WaitSystemAgent)
            resume_trigger: The resume trigger to populate
        """
        if isinstance(value, InvokeSystemAgent):
            resume_trigger.folder_path = value.folder_path
            resume_trigger.folder_key = value.folder_key
        else:
            resume_trigger.folder_path = value.process_folder_path
            resume_trigger.folder_key = value.process_folder_key

        if isinstance(value, WaitJob):
            resume_trigger.item_key = value.job.key
        elif isinstance(value, WaitSystemAgent):
            resume_trigger.item_key = value.job_key
        elif isinstance(value, InvokeProcess):
            uipath = UiPath()
            job = await uipath.processes.invoke_async(
                name=value.name,
                input_arguments=value.input_arguments,
                attachments=value.attachments,
                folder_path=value.process_folder_path,
                folder_key=value.process_folder_key,
                entry_point_path=value.entry_point_path,
            )
            if not job:
                raise Exception("Failed to invoke process")
            resume_trigger.item_key = job.key
        elif isinstance(value, InvokeSystemAgent):
            uipath = UiPath()
            job_key = await uipath.agenthub.invoke_system_agent_async(
                agent_name=value.agent_name,
                entrypoint=value.entrypoint,
                input_arguments=value.input_arguments,
                folder_path=value.folder_path,
                folder_key=value.folder_key,
            )
            if not job_key:
                raise Exception("Failed to invoke system agent")
            resume_trigger.item_key = job_key

    def _handle_api_trigger(
        self, value: Any, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle API-type resume triggers.

        Args:
            value: The suspend value
            resume_trigger: The resume trigger to populate
        """
        resume_trigger.api_resume = UiPathApiTrigger(
            inbox_id=str(uuid.uuid4()), request=serialize_object(value)
        )

    async def _handle_inbox_trigger(
        self, value: WaitIntegrationEvent, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle Inbox-type resume triggers.

        Resolves `connection_name` (scoped to `connection_folder_path` when
        provided) to a connection id via the Connections service, populates
        `integration_resume` with the Integration Services configuration plus a
        freshly generated `inbox_id`. The Connections-service registration is
        performed server-side by Orchestrator's `CreateResumeTriggerTaskHandler`
        once the job suspends.

        Args:
            value: The suspend value (WaitIntegrationEvent)
            resume_trigger: The resume trigger to populate

        Raises:
            Exception: If no connection matches `connection_name`, or if more
                than one exact match is found.
        """
        uipath = UiPath()
        connections = await uipath.connections.list_async(
            name=value.connection_name,
            folder_path=value.connection_folder_path,
            connector_key=value.connector,
        )
        connection = next(
            (c for c in connections if c.name == value.connection_name), None
        )
        if connection is None:
            raise Exception(
                f"No connection named '{value.connection_name}' "
                f"for connector '{value.connector}' found"
                + (
                    f" in folder '{value.connection_folder_path}'"
                    if value.connection_folder_path
                    else ""
                )
            )
        assert connection.id is not None

        resume_trigger.integration_resume = UiPathIntegrationTrigger(
            connector=value.connector,
            connection_id=connection.id,
            operation=value.operation,
            object_name=value.object_name,
            filter_expression=value.filter_expression,
            parameters=value.parameters,
            inbox_id=str(uuid.uuid4()),
        )

    def _handle_time_trigger(
        self, value: WaitUntil, resume_trigger: UiPathResumeTrigger
    ) -> None:
        """Handle Timer-type resume triggers.

        Orchestrator expects timer resume triggers as a top-level
        `resumeTime` value on the resume trigger DTO.

        Args:
            value: The suspend value (WaitUntil)
            resume_trigger: The resume trigger to populate
        """
        resume_trigger.resume_time = value.resume_time


class UiPathResumeTriggerHandler:
    """Combined handler for creating and reading resume triggers.

    Implements UiPathResumeTriggerProtocol by composing the creator and reader.
    """

    def __init__(self):
        """Initialize the handler with creator and reader instances."""
        self._creator = UiPathResumeTriggerCreator()
        self._reader = UiPathResumeTriggerReader()

    async def create_trigger(self, suspend_value: Any) -> UiPathResumeTrigger:
        """Create a resume trigger from a suspend value.

        Args:
            suspend_value: The value that caused the suspension.

        Returns:
            UiPathResumeTrigger ready to be persisted

        Raises:
            UiPathRuntimeError: If trigger creation fails
        """
        return await self._creator.create_trigger(suspend_value)

    async def create_triggers(self, suspend_value: Any) -> list[UiPathResumeTrigger]:
        """Create resume triggers from a suspend value."""
        return await self._creator.create_triggers(suspend_value)

    async def read_trigger(self, trigger: UiPathResumeTrigger) -> Any | None:
        """Read a resume trigger and convert it to runtime-compatible input.

        Args:
            trigger: The resume trigger to read

        Returns:
            The data retrieved from UiPath services, or None if no data is available.

        Raises:
            UiPathRuntimeError: If reading fails or job failed
        """
        return await self._reader.read_trigger(trigger)
