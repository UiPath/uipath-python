import os
from functools import cached_property
from typing import Optional

from pydantic import ValidationError

from uipath.platform.automation_tracker import AutomationTrackerService

from .action_center import TasksService
from .agenthub._agenthub_service import AgentHubService
from .agenthub._remote_a2a_service import RemoteA2aService
from .automation_ops import AutomationOpsService
from .business_rules import BusinessRulesService
from .chat import ConversationsService, UiPathLlmChatService, UiPathOpenAIService
from .common import (
    ApiClient,
    UiPathApiConfig,
    UiPathExecutionContext,
)
from .common.auth import resolve_config_from_env
from .connections import ConnectionsService
from .constants import ENV_JOB_KEY
from .context_grounding import ContextGroundingService
from .documents import DocumentsService, DocumentsServiceV2
from .entities import EntitiesService
from .errors import BaseUrlMissingError, SecretMissingError
from .external_applications import ExternalApplicationService
from .governance import GovernanceService
from .guardrails import GuardrailsService
from .memory import MemoryService
from .ontology import OntologyService
from .orchestrator import (
    AssetsService,
    AttachmentsService,
    BucketsService,
    FolderService,
    JobsService,
    McpService,
    OrchestratorSetupService,
    ProcessesService,
    QueuesService,
)
from .pii_detection import PiiDetectionService
from .resource_catalog import ResourceCatalogService
from .semantic_proxy import SemanticProxyService
from .skills import SkillsService
from .summarization import SummarizationService


def _has_valid_client_credentials(
    client_id: str | None, client_secret: str | None, client_assertion: str | None
) -> bool:
    if client_secret and client_assertion:
        raise ValueError("Provide either client_secret or client_assertion, not both.")
    if bool(client_id) != bool(client_secret or client_assertion):
        raise ValueError(
            "client_id must be provided together with client_secret or client_assertion."
        )
    return bool(client_id)


class UiPath:
    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        secret: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        client_assertion: str | None = None,
        scope: Optional[str] = None,
        debug: bool = False,
    ) -> None:
        # A secret read from the environment is re-read on every request.
        secret_from_environment = False
        try:
            if _has_valid_client_credentials(
                client_id, client_secret, client_assertion
            ):
                assert client_id
                service = ExternalApplicationService(base_url)
                token_data = service.get_token_data(
                    client_id, client_secret, scope, client_assertion=client_assertion
                )
                base_url, secret = service._base_url, token_data.access_token
            else:
                secret_from_environment = not secret
                base_url, secret = resolve_config_from_env(base_url, secret)

            self._config = UiPathApiConfig(
                base_url=base_url,
                secret=secret,
                secret_from_environment=secret_from_environment,
                environment_job_key=os.environ.get(ENV_JOB_KEY),
            )
        except ValidationError as e:
            for error in e.errors():
                if error["loc"][0] == "base_url":
                    raise BaseUrlMissingError() from e
                elif error["loc"][0] == "secret":
                    raise SecretMissingError() from e
        self._execution_context = UiPathExecutionContext()

    @property
    def api_client(self) -> ApiClient:
        return ApiClient(self._config, self._execution_context)

    @property
    def assets(self) -> AssetsService:
        return AssetsService(self._config, self._execution_context)

    @cached_property
    def attachments(self) -> AttachmentsService:
        return AttachmentsService(self._config, self._execution_context)

    @property
    def processes(self) -> ProcessesService:
        return ProcessesService(self._config, self._execution_context, self.attachments)

    @property
    def tasks(self) -> TasksService:
        return TasksService(self._config, self._execution_context)

    @cached_property
    def buckets(self) -> BucketsService:
        return BucketsService(self._config, self._execution_context)

    @cached_property
    def connections(self) -> ConnectionsService:
        return ConnectionsService(self._config, self._execution_context, self.folders)

    @property
    def context_grounding(self) -> ContextGroundingService:
        return ContextGroundingService(
            self._config,
            self._execution_context,
            self.folders,
            self.buckets,
        )

    @property
    def memory(self) -> MemoryService:
        return MemoryService(self._config, self._execution_context, self.folders)

    @property
    def documents(self) -> DocumentsService:
        return DocumentsService(self._config, self._execution_context)

    @property
    def documents_v2(self) -> DocumentsServiceV2:
        return DocumentsServiceV2(
            self._config, self._execution_context, folders_service=self.folders
        )

    @property
    def summarization(self) -> SummarizationService:
        return SummarizationService(
            self._config,
            self._execution_context,
            folders_service=self.folders,
            attachments_service=self.attachments,
        )

    @property
    def queues(self) -> QueuesService:
        return QueuesService(self._config, self._execution_context)

    @property
    def jobs(self) -> JobsService:
        return JobsService(self._config, self._execution_context)

    @cached_property
    def folders(self) -> FolderService:
        return FolderService(self._config, self._execution_context)

    @property
    def llm_openai(self) -> UiPathOpenAIService:
        return UiPathOpenAIService(self._config, self._execution_context)

    @property
    def llm(self) -> UiPathLlmChatService:
        return UiPathLlmChatService(self._config, self._execution_context)

    @property
    def entities(self) -> EntitiesService:
        return EntitiesService(
            self._config, self._execution_context, folders_service=self.folders
        )

    @cached_property
    def ontology(self) -> OntologyService:
        return OntologyService(self._config, self._execution_context)

    @cached_property
    def resource_catalog(self) -> ResourceCatalogService:
        return ResourceCatalogService(
            self._config, self._execution_context, self.folders
        )

    @property
    def conversational(self) -> ConversationsService:
        return ConversationsService(self._config, self._execution_context)

    @property
    def mcp(self) -> McpService:
        return McpService(self._config, self._execution_context, self.folders)

    @property
    def guardrails(self) -> GuardrailsService:
        return GuardrailsService(self._config, self._execution_context)

    @cached_property
    def governance(self) -> GovernanceService:
        return GovernanceService(self._config, self._execution_context)

    @property
    def agenthub(self) -> AgentHubService:
        return AgentHubService(self._config, self._execution_context, self.folders)

    @property
    def remote_a2a(self) -> RemoteA2aService:
        return RemoteA2aService(self._config, self._execution_context, self.folders)

    @property
    def orchestrator_setup(self) -> OrchestratorSetupService:
        return OrchestratorSetupService(self._config, self._execution_context)

    @property
    def automation_ops(self) -> AutomationOpsService:
        return AutomationOpsService(self._config, self._execution_context)

    @property
    def business_rules(self) -> BusinessRulesService:
        return BusinessRulesService(self._config, self._execution_context, self.folders)

    @property
    def pii_detection(self) -> PiiDetectionService:
        return PiiDetectionService(self._config, self._execution_context)

    @property
    def semantic_proxy(self) -> SemanticProxyService:
        return SemanticProxyService(self._config, self._execution_context)

    @cached_property
    def skills(self) -> SkillsService:
        return SkillsService(self._config, self._execution_context)

    @property
    def automation_tracker(self) -> AutomationTrackerService:
        return AutomationTrackerService(self._config, self._execution_context)
