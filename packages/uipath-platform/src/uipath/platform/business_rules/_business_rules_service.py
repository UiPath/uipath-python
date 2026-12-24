"""Business Rules service for UiPath Platform.

Runs business rules: a rule deployed to Orchestrator, or, inside a debug
session, the undeployed rule from the Studio project being debugged.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from uuid import UUID, uuid4

import httpx
from opentelemetry.instrumentation.utils import suppress_http_instrumentation

from ..common._base_service import BaseService
from ..common._bindings import resource_override
from ..common._config import UiPathApiConfig, UiPathConfig
from ..common._execution_context import UiPathExecutionContext
from ..common._folder_context import FolderContext
from ..common._http_config import get_httpx_client_kwargs
from ..common._job_context import header_job_key
from ..common._models import Endpoint, RequestSpec
from ..common.paging import PagedResult
from ..common.validation import validate_pagination_params
from ..constants import HEADER_FOLDER_KEY, HEADER_TRACEPARENT_ID
from ..orchestrator._folder_service import FolderService
from .business_rules import (
    BusinessRule,
    BusinessRuleCaller,
    BusinessRuleDecision,
    BusinessRuleDownload,
    BusinessRuleError,
    BusinessRuleEvaluationJob,
    BusinessRuleExecution,
    BusinessRuleExecutionSummary,
    BusinessRuleJobFile,
    BusinessRuleJobInput,
    BusinessRuleJobOutput,
    BusinessRuleJobResultLine,
    BusinessRuleRunResult,
    BusinessRuleStatus,
    BusinessRuleTraceContext,
    BusinessRuleValidationResult,
    BusinessRuleVersion,
    _WireExecutionPage,
    _WireExecutionSummary,
    _WireResponse,
    _WireResultsPage,
    _WireRuleList,
    _WireVersionList,
)

_EVALUATE_ENDPOINT = Endpoint("businessrules_/v1/business-rules/evaluate")
_DEBUG_EVALUATE_ENDPOINT = Endpoint("businessrules_/v1/business-rules/debug/evaluate")
_RULES_ENDPOINT = Endpoint("businessrules_/api/v1/rules")
_RULES_FROM_DMN_ENDPOINT = Endpoint("businessrules_/api/v1/rules/from-dmn")
_RULE_ENDPOINT = Endpoint("businessrules_/api/v1/rules/{rule_key}")
_VALIDATE_ENDPOINT = Endpoint("businessrules_/v1/business-rules/validate")
_DOWNLOAD_BY_NAME_ENDPOINT = Endpoint("businessrules_/api/v1/rules/download")
_EXECUTION_SUMMARY_ENDPOINT = Endpoint("businessrules_/api/v1/rules/summary")
_EXECUTIONS_ENDPOINT = Endpoint("businessrules_/api/v1/rules/instances")
_EVALUATION_JOBS_ENDPOINT = Endpoint("businessrules_/v1/business-rules/evaluation/jobs")
_INLINE_EVALUATION_JOBS_ENDPOINT = Endpoint(
    "businessrules_/v1/business-rules/evaluation/jobs/inline"
)

_MAX_BUSINESS_RULE_NAME_LENGTH = 256
_MAX_LIST_PAGE_SIZE = 100
_MAX_LIST_SKIP = 10000
_MAX_EXECUTIONS_PAGE_SIZE = 500


@dataclass(frozen=True)
class _RunTarget:
    """Where a run goes, settled before anything is sent.

    A debug run sets ``is_debug`` and carries no folder. A deployed run carries
    exactly one of ``folder_key`` and ``folder_path``: a key ready to send, or a
    path still to look up.
    """

    business_rule_name: str
    folder_key: Optional[str] = None
    folder_path: Optional[str] = None
    is_debug: bool = False


class BusinessRulesService(FolderContext, BaseService):
    """Service for running UiPath Business Rules.

    Each call runs one input against a business rule, named like any other
    resource, and returns the decisions it produced. The service picks the
    endpoint from the run itself, so the caller never chooses one: inside a debug
    session the undeployed rule from the project being debugged runs, and
    otherwise the rule deployed to Orchestrator runs.
    """

    def __init__(
        self,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: FolderService,
    ) -> None:
        super().__init__(config=config, execution_context=execution_context)
        self._folders_service = folders_service

    # Not @traced: the service records the run's decision spans under the
    # caller's span, so a client span would only wrap them; the .NET client
    # opens none either.
    def run(
        self,
        name: str,
        input_arguments: Dict[str, Any],
        *,
        version: Optional[str] = None,
        decision_names: Optional[List[str]] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
        caller: Optional[BusinessRuleCaller] = None,
        trace_context: Optional[BusinessRuleTraceContext] = None,
    ) -> BusinessRuleRunResult:
        """Run a business rule against one input.

        Args:
            name: The name of the business rule.
            input_arguments: The input to run, keyed by the rule's input names. Declared
                inputs absent from it bind to null.
            version: The rule version to run; defaults to the active version.
                Ignored on a debug run.
            decision_names: The decisions to evaluate; defaults to the whole model.
            folder_key: The key of the folder the rule is deployed in.
            folder_path: The path of the folder the rule is deployed in. Looked up
                and sent as its key.
            caller: Who is running the rule, for the deployed run's audit.
                Fields left unset default to the current job's values. Ignored
                on a debug run.
            trace_context: The trace to file the run's spans under. Defaults to
                the ambient trace: ``UIPATH_TRACE_ID`` and the current span.

        Which rule runs is decided in this order, first match winning:

        1. ``folder_key`` or ``folder_path`` given: the rule deployed in that
           folder.
        2. Inside a debug session (``UIPATH_PROJECT_ID`` is set, or the job is
           rooted to a debug job) with a job key in ``UIPATH_JOB_KEY``: the
           undeployed rule from the project being debugged. The service finds the
           project and its folders from the job's lineage.
        3. Otherwise: the rule deployed in ``UIPATH_FOLDER_KEY``, or else
           ``UIPATH_FOLDER_PATH``.

        A deployed run needs a folder key: ``folder_key`` is sent as is, and
        ``folder_path`` is looked up and sent as its key; the two are exclusive.
        A ``businessRule`` binding can remap ``name`` and the folder per
        environment; its folder then replaces ``folder_key`` or ``folder_path``.

        Returns:
            BusinessRuleRunResult: The decisions produced for the input.

        Raises:
            ValueError: If the request is invalid or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: If the service rejects the request.

        Examples:
            ```python
            from uipath.platform import UiPath

            client = UiPath()

            # In a debug session this runs the rule from the project being
            # debugged; deployed, the rule in the job's folder.
            result = client.business_rules.run(
                "Loan Pricing", {"creditScore": 740, "age": 34}
            )
            for decision in result.decisions:
                print(decision.decision_name, decision.outputs)

            # Always the rule deployed in a given folder
            result = client.business_rules.run(
                "Loan Pricing", {"creditScore": 740}, folder_path="Finance"
            )
            ```
        """
        run_target = self._prepare_run(name, input_arguments, folder_key, folder_path)
        if run_target.is_debug:
            request_spec = self._debug_evaluate_spec(
                run_target.business_rule_name,
                input_arguments,
                decision_names=decision_names,
            )
        else:
            request_spec = self._evaluate_spec(
                run_target.business_rule_name,
                input_arguments,
                folder_key=self._resolve_folder_key(run_target),
                version=version,
                decision_names=decision_names,
                caller=caller,
            )
        # Called here, not in a helper: BaseService names the user agent after
        # the method that calls request(), which must be the public run().
        response = self.request(
            request_spec.method, **_request_options(request_spec, trace_context)
        )
        return _to_run_result(response.json())

    async def run_async(
        self,
        name: str,
        input_arguments: Dict[str, Any],
        *,
        version: Optional[str] = None,
        decision_names: Optional[List[str]] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
        caller: Optional[BusinessRuleCaller] = None,
        trace_context: Optional[BusinessRuleTraceContext] = None,
    ) -> BusinessRuleRunResult:
        """Asynchronously run a business rule against one input.

        Args:
            name: The name of the business rule.
            input_arguments: The input to run, keyed by the rule's input names. Declared
                inputs absent from it bind to null.
            version: The rule version to run; defaults to the active version.
                Ignored on a debug run.
            decision_names: The decisions to evaluate; defaults to the whole model.
            folder_key: The key of the folder the rule is deployed in.
            folder_path: The path of the folder the rule is deployed in. Looked up
                and sent as its key.
            caller: Who is running the rule, for the deployed run's audit.
                Fields left unset default to the current job's values. Ignored
                on a debug run.
            trace_context: The trace to file the run's spans under. Defaults to
                the ambient trace: ``UIPATH_TRACE_ID`` and the current span.

        Returns:
            BusinessRuleRunResult: The decisions produced for the input.

        Raises:
            ValueError: If the request is invalid or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: If the service rejects the request.
        """
        run_target = self._prepare_run(name, input_arguments, folder_key, folder_path)
        if run_target.is_debug:
            request_spec = self._debug_evaluate_spec(
                run_target.business_rule_name,
                input_arguments,
                decision_names=decision_names,
            )
        else:
            request_spec = self._evaluate_spec(
                run_target.business_rule_name,
                input_arguments,
                folder_key=await self._resolve_folder_key_async(run_target),
                version=version,
                decision_names=decision_names,
                caller=caller,
            )
        response = await self.request_async(
            request_spec.method, **_request_options(request_spec, trace_context)
        )
        return _to_run_result(response.json())

    def create_or_upgrade(
        self,
        name: str,
        *,
        file: Optional[Union[str, Path, bytes]] = None,
        dmn_xml: Optional[str] = None,
        description: Optional[str] = None,
        fail_if_exists: bool = False,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Create a rule, or upload a new version of one, named by its name.

        Send exactly one of ``file`` and ``dmn_xml``. A ``.uirule`` archive
        goes up as it is; a ``.dmn`` file or inline DMN text is packed into an
        archive by the service. The service decides what happens and says so
        in the result's ``change`` field:

        - The name is free: the rule is created at version 1.0.0
          (``change`` is ``CREATED``).
        - The name is taken: the upload is stored as a new version above the
          rule's highest, and unversioned callers get it from then on
          (``change`` is ``NEW_VERSION``).
        - The rule already stores these bytes: nothing changes, so a retry is
          a safe no-op (``change`` is ``EXISTING_VERSION``).

        Callers never send version numbers; the service picks them.

        Args:
            name: The rule's name, unique in its folder without regard to case.
            file: A ``.uirule`` archive or ``.dmn`` document: a path to read,
                or the archive's bytes.
            dmn_xml: The DMN document inline, as text; an alternative to ``file``.
            description: Stored only when the rule is created; an upgrade
                keeps the rule's own. Edit it with ``update()``.
            fail_if_exists: True makes the call create-only: a taken name is
                refused with 409 ``RULE_NAME_CONFLICT`` and nothing is written.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRule: The rule as the grid reads it, plus ``change``.

        Raises:
            ValueError: If the request is invalid or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: If the service refuses the upload. Notably
                409 ``RULE_NAME_CONFLICT`` (with ``fail_if_exists``),
                409 ``RULE_SOLUTION_MANAGED`` (a solution installed the rule),
                400 ``ARTEFACT_INVALID`` or ``DMN_INVALID`` (the engine's
                issues are in ``error.details.issues``), and
                424 ``VALIDATION_UNAVAILABLE`` (retryable: the engine gave no
                verdict).

        Examples:
            ```python
            from uipath.platform import UiPath

            client = UiPath()

            rule = client.business_rules.create_or_upgrade(
                "Loan Pricing", file="rules/loan-pricing.uirule", folder_path="Finance"
            )
            print(rule.change, rule.default_version.version)
            ```
        """
        upload = _prepare_upload(name, file, dmn_xml)
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        response = self.request(
            "POST",
            url=upload.endpoint,
            data=_upload_fields(name, description, fail_if_exists),
            files=upload.files,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return BusinessRule.model_validate(response.json())

    async def create_or_upgrade_async(
        self,
        name: str,
        *,
        file: Optional[Union[str, Path, bytes]] = None,
        dmn_xml: Optional[str] = None,
        description: Optional[str] = None,
        fail_if_exists: bool = False,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Asynchronously create a rule, or upload a new version of one.

        See ``create_or_upgrade()`` for the arguments and the outcomes.
        """
        upload = await asyncio.to_thread(_prepare_upload, name, file, dmn_xml)
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            "POST",
            url=upload.endpoint,
            data=_upload_fields(name, description, fail_if_exists),
            files=upload.files,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return BusinessRule.model_validate(response.json())

    def list(
        self,
        *,
        search: Optional[str] = None,
        skip: int = 0,
        top: int = 25,
        order_by: Optional[str] = None,
        order: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> PagedResult[BusinessRule]:
        """List one page of a folder's rules.

        Args:
            search: Infix match on the rule name or its description, ignoring case.
            skip: Rows before this page; defaults to 0, at most 10000.
            top: Page size; defaults to 25, at most 100.
            order_by: ``NAME`` or ``CREATION_TIME``; the service defaults to ``NAME``.
            order: ``ASC`` or ``DESC``; the service defaults to ``ASC``.
            folder_key: The key of the folder whose rules are listed.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            PagedResult[BusinessRule]: The page, with ``has_more`` saying
            whether another follows.

        Raises:
            ValueError: If the paging arguments are out of range or a required
                folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: If the service rejects the request.
        """
        validate_pagination_params(
            skip, top, max_skip=_MAX_LIST_SKIP, max_top=_MAX_LIST_PAGE_SIZE
        )
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        spec = _list_spec(search, skip, top, order_by, order, resolved_folder_key)
        response = self.request(
            spec.method,
            url=spec.endpoint,
            params=spec.params,
            headers=spec.headers,
            scoped="tenant",
        )
        return _to_rule_page(response.json(), skip, top)

    async def list_async(
        self,
        *,
        search: Optional[str] = None,
        skip: int = 0,
        top: int = 25,
        order_by: Optional[str] = None,
        order: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> PagedResult[BusinessRule]:
        """Asynchronously list one page of a folder's rules.

        See ``list()`` for the arguments.
        """
        validate_pagination_params(
            skip, top, max_skip=_MAX_LIST_SKIP, max_top=_MAX_LIST_PAGE_SIZE
        )
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        spec = _list_spec(search, skip, top, order_by, order, resolved_folder_key)
        response = await self.request_async(
            spec.method,
            url=spec.endpoint,
            params=spec.params,
            headers=spec.headers,
            scoped="tenant",
        )
        return _to_rule_page(response.json(), skip, top)

    def retrieve(
        self,
        rule_key: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Retrieve one rule by its key.

        Args:
            rule_key: The rule's key, a GUID.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRule: The rule as the grid reads it.

        Raises:
            ValueError: If ``rule_key`` is not a GUID or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: 404 ``RULE_NOT_FOUND`` alike for an unknown key,
                a deleted rule, and a rule that lives in another folder.
        """
        endpoint = _rule_endpoint(rule_key)
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        response = self.request(
            "GET",
            url=endpoint,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return BusinessRule.model_validate(response.json())

    async def retrieve_async(
        self,
        rule_key: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Asynchronously retrieve one rule by its key.

        See ``retrieve()`` for the arguments.
        """
        endpoint = _rule_endpoint(rule_key)
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            "GET",
            url=endpoint,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return BusinessRule.model_validate(response.json())

    def retrieve_by_name(
        self,
        name: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Retrieve one rule by its name, as the folder knows it.

        The rules list is searched for the name and the row matching it
        exactly, ignoring case, is returned.

        A ``businessRule`` binding remaps ``name`` and the folder, as it does
        for ``run()``, so both find the same rule.

        Args:
            name: The rule's name.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRule: The rule as the grid reads it.

        Raises:
            ValueError: If ``name`` is blank, a required folder is missing, or
                the folder holds more matches than the list can page through,
                so whether the rule exists cannot be told.
            LookupError: If the folder holds no rule with the name.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: If the service rejects the request.
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        _validate_business_rule_name(name)
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        skip = 0
        while True:
            spec = _list_spec(
                name.strip(), skip, _MAX_LIST_PAGE_SIZE, None, None, resolved_folder_key
            )
            response = self.request(
                spec.method,
                url=spec.endpoint,
                params=spec.params,
                headers=spec.headers,
                scoped="tenant",
            )
            rule_page = _WireRuleList.model_validate(response.json())
            match = _rule_named(rule_page.items, name)
            if match is not None:
                return match
            skip += _MAX_LIST_PAGE_SIZE
            if skip >= rule_page.total_count:
                raise LookupError(f"Business rule with name '{name}' not found")
            if skip > _MAX_LIST_SKIP:
                raise _search_limit_error(name, skip)

    async def retrieve_by_name_async(
        self,
        name: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Asynchronously retrieve one rule by its name.

        See ``retrieve_by_name()`` for the arguments.
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        _validate_business_rule_name(name)
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        skip = 0
        while True:
            spec = _list_spec(
                name.strip(), skip, _MAX_LIST_PAGE_SIZE, None, None, resolved_folder_key
            )
            response = await self.request_async(
                spec.method,
                url=spec.endpoint,
                params=spec.params,
                headers=spec.headers,
                scoped="tenant",
            )
            rule_page = _WireRuleList.model_validate(response.json())
            match = _rule_named(rule_page.items, name)
            if match is not None:
                return match
            skip += _MAX_LIST_PAGE_SIZE
            if skip >= rule_page.total_count:
                raise LookupError(f"Business rule with name '{name}' not found")
            if skip > _MAX_LIST_SKIP:
                raise _search_limit_error(name, skip)

    def update(
        self,
        rule_key: str,
        *,
        name: str,
        description: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Edit a rule's name and description.

        A full replace of the two fields: a ``description`` left out is a
        description cleared, never one quietly kept. The rule's folder, its
        versions and its default version cannot be changed here.

        Args:
            rule_key: The rule's key, a GUID.
            name: The rule's new name, unique in its folder without regard to case.
            description: The rule's new description; omitted or blank clears it.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRule: The rule as the grid reads it after the edit.

        Raises:
            ValueError: If the request is invalid or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: 409 ``RULE_NAME_CONFLICT`` when another rule in
                the folder already carries the name, and 404 ``RULE_NOT_FOUND``
                alike for an unknown key, a deleted rule, and a rule that
                lives in another folder.
        """
        endpoint = _rule_endpoint(rule_key)
        _validate_business_rule_name(name)
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        response = self.request(
            "PUT",
            url=endpoint,
            json={"name": name, "description": description},
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return BusinessRule.model_validate(response.json())

    async def update_async(
        self,
        rule_key: str,
        *,
        name: str,
        description: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRule:
        """Asynchronously edit a rule's name and description.

        See ``update()`` for the arguments and the full-replace semantics.
        """
        endpoint = _rule_endpoint(rule_key)
        _validate_business_rule_name(name)
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            "PUT",
            url=endpoint,
            json={"name": name, "description": description},
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return BusinessRule.model_validate(response.json())

    def delete(
        self,
        rule_key: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> None:
        """Delete a rule and every version it has.

        The rule is soft-deleted: nothing is recoverable through the API
        afterwards, the name is free from this moment, and every read of the
        rule answers 404 from here on — deleting it again included.

        Args:
            rule_key: The rule's key, a GUID.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Raises:
            ValueError: If ``rule_key`` is not a GUID or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: 404 ``RULE_NOT_FOUND`` alike for an unknown key,
                an already deleted rule, and a rule that lives in another folder.
        """
        endpoint = _rule_endpoint(rule_key)
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        self.request(
            "DELETE",
            url=endpoint,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )

    async def delete_async(
        self,
        rule_key: str,
        *,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> None:
        """Asynchronously delete a rule and every version it has.

        See ``delete()`` for the arguments.
        """
        endpoint = _rule_endpoint(rule_key)
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        await self.request_async(
            "DELETE",
            url=endpoint,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )

    def validate(
        self,
        *,
        file: Optional[Union[str, Path, bytes]] = None,
        dmn_xml: Optional[str] = None,
    ) -> BusinessRuleValidationResult:
        """Check a DMN without evaluating or storing it, and list every problem.

        Send exactly one of ``file`` and ``dmn_xml``. The service runs the same
        checks an upload runs, so a DMN reported valid here is one
        ``create_or_upgrade()`` accepts. No folder is involved.

        Args:
            file: A ``.dmn`` document: a path to read, or its bytes.
            dmn_xml: The DMN document inline, as text; an alternative to ``file``.

        Returns:
            BusinessRuleValidationResult: ``is_valid`` and the ``issues`` found;
            an invalid DMN is a result, not an error.

        Raises:
            ValueError: If neither or both of ``file`` and ``dmn_xml`` are given,
                or ``dmn_xml`` is blank.
            EnrichedException: When there was nothing to examine: 400
                ``INVALID_REQUEST`` or ``NOT_A_DMN_FILE``, 413
                ``PAYLOAD_TOO_LARGE`` (over 5 MB), 503
                ``EVALUATION_CAPACITY_EXHAUSTED`` (retryable) or 504
                ``REQUEST_TIMEOUT``.

        Examples:
            ```python
            from uipath.platform import UiPath

            client = UiPath()

            result = client.business_rules.validate(file="rules/loan-pricing.dmn")
            for issue in result.issues:
                print(issue.code, issue.element_id, issue.message)
            ```
        """
        body = _validation_body(file, dmn_xml)
        response = self.request("POST", url=_VALIDATE_ENDPOINT, **body, scoped="tenant")
        return BusinessRuleValidationResult.model_validate(response.json())

    async def validate_async(
        self,
        *,
        file: Optional[Union[str, Path, bytes]] = None,
        dmn_xml: Optional[str] = None,
    ) -> BusinessRuleValidationResult:
        """Asynchronously check a DMN without evaluating or storing it.

        See ``validate()`` for the arguments.
        """
        body = await asyncio.to_thread(_validation_body, file, dmn_xml)
        response = await self.request_async(
            "POST", url=_VALIDATE_ENDPOINT, **body, scoped="tenant"
        )
        return BusinessRuleValidationResult.model_validate(response.json())

    def list_versions(
        self,
        rule_key: str,
        *,
        is_default: Optional[bool] = None,
        skip: int = 0,
        top: int = 25,
        order_by: Optional[str] = None,
        order: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> PagedResult[BusinessRuleVersion]:
        """List one page of a rule's version history.

        Args:
            rule_key: The rule's key, a GUID.
            is_default: True lists the default version alone, False every other
                one; omitted lists all.
            skip: Rows before this page; defaults to 0, at most 10000.
            top: Page size; defaults to 25, at most 100.
            order_by: ``VERSION`` or ``CREATION_TIME``; the service defaults to
                ``VERSION``.
            order: ``ASC`` or ``DESC``; the service defaults to ``DESC``, the
                newest version first.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            PagedResult[BusinessRuleVersion]: The page, with ``has_more`` saying
            whether another follows.

        Raises:
            ValueError: If ``rule_key`` is not a GUID, the paging arguments are
                out of range, or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: 404 ``RULE_NOT_FOUND`` alike for an unknown key,
                a deleted rule, and a rule that lives in another folder.
        """
        spec = _versions_spec(rule_key, is_default, skip, top, order_by, order)
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        response = self.request(
            spec.method,
            url=spec.endpoint,
            params=spec.params,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return _to_version_page(response.json(), skip, top)

    async def list_versions_async(
        self,
        rule_key: str,
        *,
        is_default: Optional[bool] = None,
        skip: int = 0,
        top: int = 25,
        order_by: Optional[str] = None,
        order: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> PagedResult[BusinessRuleVersion]:
        """Asynchronously list one page of a rule's version history.

        See ``list_versions()`` for the arguments.
        """
        spec = _versions_spec(rule_key, is_default, skip, top, order_by, order)
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            spec.method,
            url=spec.endpoint,
            params=spec.params,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return _to_version_page(response.json(), skip, top)

    def download(
        self,
        rule_key: str,
        destination_path: Union[str, Path],
        *,
        version: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleDownload:
        """Download a rule version's ``.uirule`` archive to a local file.

        Only rules in the Business Rules store have keys. A tenant whose rules
        are still served from Orchestrator answers 404 for every key; use
        ``download_by_name()`` there.

        Args:
            rule_key: The rule's key, a GUID.
            destination_path: The local file to write the archive to.
            version: The version to download; defaults to the rule's default
                version.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRuleDownload: The version that was downloaded.

        Raises:
            ValueError: If ``rule_key`` is not a GUID or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: 404 ``RULE_NOT_FOUND`` (unknown key, or the
                tenant's rules are not in the store yet) or
                ``RULE_VERSION_NOT_FOUND``.
            RuntimeError: If fetching the archive from the signed link fails.

        Examples:
            ```python
            from uipath.platform import UiPath

            client = UiPath()

            link = client.business_rules.download(
                rule.key, "loan-pricing.uirule", folder_path="Finance"
            )
            print(link.version)
            ```
        """
        endpoint = Endpoint(_rule_endpoint(rule_key) + "/download")
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        response = self.request(
            "GET",
            url=endpoint,
            params=_version_param(version),
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        link = BusinessRuleDownload.model_validate(response.json())
        Path(destination_path).write_bytes(self._fetch_artefact(link))
        return link

    async def download_async(
        self,
        rule_key: str,
        destination_path: Union[str, Path],
        *,
        version: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleDownload:
        """Asynchronously download a rule version's ``.uirule`` archive.

        See ``download()`` for the arguments.
        """
        endpoint = Endpoint(_rule_endpoint(rule_key) + "/download")
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            "GET",
            url=endpoint,
            params=_version_param(version),
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        link = BusinessRuleDownload.model_validate(response.json())
        content = await self._fetch_artefact_async(link)
        await asyncio.to_thread(Path(destination_path).write_bytes, content)
        return link

    def download_by_name(
        self,
        name: str,
        destination_path: Union[str, Path],
        *,
        version: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleDownload:
        """Download the file of the rule a folder knows by name.

        Works whether the rule is in the Business Rules store or still served
        from Orchestrator. A store rule's file is a ``.uirule`` archive; one
        Orchestrator serves may be the DMN document itself, and its result may
        carry no ``rule_key`` and no ``expires_at``.

        A ``businessRule`` binding remaps ``name`` and the folder, as it does
        for ``run()``.

        Args:
            name: The rule's name, compared ignoring case.
            destination_path: The local file to write the rule's file to.
            version: The version to download; defaults to the rule's default
                version.
            folder_key: The key of the folder the rule lives in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRuleDownload: The version that was downloaded.

        Raises:
            ValueError: If ``name`` is blank or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: 404 ``RULE_NOT_FOUND`` or ``RULE_VERSION_NOT_FOUND``.
            RuntimeError: If fetching the archive from the signed link fails.
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        _validate_business_rule_name(name)
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        response = self.request(
            "GET",
            url=_DOWNLOAD_BY_NAME_ENDPOINT,
            params={"name": name, **_version_param(version)},
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        link = BusinessRuleDownload.model_validate(response.json())
        Path(destination_path).write_bytes(self._fetch_artefact(link))
        return link

    async def download_by_name_async(
        self,
        name: str,
        destination_path: Union[str, Path],
        *,
        version: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleDownload:
        """Asynchronously download the file of the rule a folder knows by name.

        See ``download_by_name()`` for the arguments.
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        _validate_business_rule_name(name)
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            "GET",
            url=_DOWNLOAD_BY_NAME_ENDPOINT,
            params={"name": name, **_version_param(version)},
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        link = BusinessRuleDownload.model_validate(response.json())
        content = await self._fetch_artefact_async(link)
        await asyncio.to_thread(Path(destination_path).write_bytes, content)
        return link

    def list_execution_summary(
        self, *, search: Optional[str] = None
    ) -> List[BusinessRuleExecutionSummary]:
        """List every rule that has run, once per folder it ran in, with counts.

        Covers the folders where the caller may view business rules, so no
        folder is sent. Unpaginated. Not available to an external application
        acting as itself (S2S): the service needs a user.

        Args:
            search: Infix match on the rule name, ignoring case and accents.

        Returns:
            List[BusinessRuleExecutionSummary]: One row per rule and folder;
            empty when the caller may view none.

        Raises:
            EnrichedException: If the service rejects the request.
        """
        response = self.request(
            "GET",
            url=_EXECUTION_SUMMARY_ENDPOINT,
            params=_search_param(search),
            scoped="tenant",
        )
        return _WireExecutionSummary.model_validate(response.json()).rules

    async def list_execution_summary_async(
        self, *, search: Optional[str] = None
    ) -> List[BusinessRuleExecutionSummary]:
        """Asynchronously list every rule that has run, with counts.

        See ``list_execution_summary()`` for the arguments.
        """
        response = await self.request_async(
            "GET",
            url=_EXECUTION_SUMMARY_ENDPOINT,
            params=_search_param(search),
            scoped="tenant",
        )
        return _WireExecutionSummary.model_validate(response.json()).rules

    def list_executions(
        self,
        rule_key: str,
        *,
        page_size: Optional[int] = None,
        continuation_token: Optional[str] = None,
        rule_version: Optional[str] = None,
        results: Optional[Union[str, List[str]]] = None,
        started_from: Optional[Union[str, datetime]] = None,
        started_to: Optional[Union[str, datetime]] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> PagedResult[BusinessRuleExecution]:
        """List one page of a rule's executions in one folder, newest first.

        Not available to an external application acting as itself (S2S): the
        service needs a user.

        Args:
            rule_key: The rule's key, a GUID.
            page_size: Rows per page; the service defaults to 200, at most 500.
            continuation_token: The previous page's ``continuation_token``, for
                the page after it; omit for the first page.
            rule_version: Only executions of this version, matched exactly.
            results: Only executions with one of these results: ``Success``,
                ``NoMatch`` or ``Error``; one result or a list.
            started_from: Only executions started at or after this instant. A
                string is ISO 8601 with an offset or ``Z``.
            started_to: Only executions started at or before this instant.
            folder_key: The key of the folder the rule ran in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            PagedResult[BusinessRuleExecution]: The page, with
            ``continuation_token`` set while another follows.

        Raises:
            ValueError: If ``rule_key`` is not a GUID, ``page_size`` is out of
                range, a datetime has no timezone, or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: 403 ``FOLDER_FORBIDDEN`` when the caller may not
                view business rules in the folder.

        Examples:
            ```python
            from uipath.platform import UiPath

            client = UiPath()

            token = None
            while True:
                page = client.business_rules.list_executions(
                    rule.key, results=["Error"], continuation_token=token
                )
                for execution in page.items:
                    print(execution.started_time_utc, execution.error_code)
                token = page.continuation_token
                if not token:
                    break
            ```
        """
        params = _executions_params(
            rule_key,
            page_size,
            continuation_token,
            rule_version,
            results,
            started_from,
            started_to,
        )
        resolved_folder_key = self._management_folder_key(folder_key, folder_path)
        response = self.request(
            "GET",
            url=_EXECUTIONS_ENDPOINT,
            params=params,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return _to_execution_page(response.json())

    async def list_executions_async(
        self,
        rule_key: str,
        *,
        page_size: Optional[int] = None,
        continuation_token: Optional[str] = None,
        rule_version: Optional[str] = None,
        results: Optional[Union[str, List[str]]] = None,
        started_from: Optional[Union[str, datetime]] = None,
        started_to: Optional[Union[str, datetime]] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> PagedResult[BusinessRuleExecution]:
        """Asynchronously list one page of a rule's executions in one folder.

        See ``list_executions()`` for the arguments.
        """
        params = _executions_params(
            rule_key,
            page_size,
            continuation_token,
            rule_version,
            results,
            started_from,
            started_to,
        )
        resolved_folder_key = await self._management_folder_key_async(
            folder_key, folder_path
        )
        response = await self.request_async(
            "GET",
            url=_EXECUTIONS_ENDPOINT,
            params=params,
            headers={HEADER_FOLDER_KEY: resolved_folder_key},
            scoped="tenant",
        )
        return _to_execution_page(response.json())

    def submit_evaluation_job(
        self,
        name: str,
        input_file: BusinessRuleJobFile,
        *,
        output_location: Optional[BusinessRuleJobOutput] = None,
        version: Optional[str] = None,
        decision_names: Optional[List[str]] = None,
        caller: Optional[BusinessRuleCaller] = None,
        idempotency_key: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleEvaluationJob:
        """Start a bulk evaluation of a JSON Lines file in a storage bucket.

        Each line of the file is one evaluation, carrying the rule's inputs by
        name. The job runs asynchronously: poll ``retrieve_evaluation_job()``
        until ``completed_at`` is set, then read the result files from the
        output bucket. A ``businessRule`` binding remaps ``name`` and the
        folder, as it does for ``run()``.

        Args:
            name: The name of the deployed rule to run.
            input_file: The input bucket's key (its GUID, not its id) and the
                file's path in it, no leading slash.
            output_location: Where the results go: ``bucket_key`` defaults to
                the input's bucket, ``path`` (a folder in it) to
                ``business-rules/jobs/``, and ``layout`` to ``perChunk``, one
                file per chunk; ``single`` asks for one file.
            version: The rule version to run; defaults to the active version.
            decision_names: The decisions to evaluate; defaults to the whole model.
            caller: Who is submitting, for the execution audit. Fields left
                unset default to the current job's values.
            idempotency_key: Sending the same key with the same request returns
                the existing job instead of starting another. Defaults to a new
                key per call, so a retried request never starts two jobs.
            folder_key: The key of the folder the job runs in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRuleEvaluationJob: The job's id, status and creation time.

        Raises:
            ValueError: If ``name`` is blank, ``input_file`` lacks a bucket key or
                a path, or a required folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: If the service refuses the job; notably 422
                ``IDEMPOTENCY_KEY_REUSED`` for a key sent with a different request.

        Examples:
            ```python
            from uipath.platform import UiPath
            from uipath.platform.business_rules import BusinessRuleJobFile

            client = UiPath()

            job = client.business_rules.submit_evaluation_job(
                "Loan Pricing",
                BusinessRuleJobFile(
                    bucket_key="8f14e45f-ceea-4e7a-9b1f-2c3d4e5f6a70",
                    path="loans/2026-12.jsonl",
                ),
                folder_path="Finance",
            )
            ```
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        body = _bucket_job_body(
            name, input_file, output_location, version, decision_names, caller
        )
        headers = _job_submit_headers(
            self._management_folder_key(folder_key, folder_path), idempotency_key
        )
        response = self.request(
            "POST",
            url=_EVALUATION_JOBS_ENDPOINT,
            json=body,
            headers=headers,
            scoped="tenant",
        )
        return BusinessRuleEvaluationJob.model_validate(response.json())

    async def submit_evaluation_job_async(
        self,
        name: str,
        input_file: BusinessRuleJobFile,
        *,
        output_location: Optional[BusinessRuleJobOutput] = None,
        version: Optional[str] = None,
        decision_names: Optional[List[str]] = None,
        caller: Optional[BusinessRuleCaller] = None,
        idempotency_key: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleEvaluationJob:
        """Asynchronously start a bulk evaluation of a file in a storage bucket.

        See ``submit_evaluation_job()`` for the arguments.
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        body = _bucket_job_body(
            name, input_file, output_location, version, decision_names, caller
        )
        headers = _job_submit_headers(
            await self._management_folder_key_async(folder_key, folder_path),
            idempotency_key,
        )
        response = await self.request_async(
            "POST",
            url=_EVALUATION_JOBS_ENDPOINT,
            json=body,
            headers=headers,
            scoped="tenant",
        )
        return BusinessRuleEvaluationJob.model_validate(response.json())

    def submit_inline_evaluation_job(
        self,
        name: str,
        inputs: Sequence[Union[BusinessRuleJobInput, Dict[str, Any]]],
        *,
        version: Optional[str] = None,
        decision_names: Optional[List[str]] = None,
        caller: Optional[BusinessRuleCaller] = None,
        idempotency_key: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleEvaluationJob:
        """Start a bulk evaluation of inputs sent in the request.

        No bucket is involved. The job runs asynchronously: poll
        ``retrieve_evaluation_job()`` until ``completed_at`` is set; its
        ``results.items`` then holds the result lines when they are few
        enough to carry there. A ``businessRule`` binding remaps ``name`` and
        the folder, as it does for ``run()``.

        Args:
            name: The name of the deployed rule to run.
            inputs: At least one input. A dict is the rule's inputs by name;
                a ``BusinessRuleJobInput`` adds an id echoed on its result.
                An invalid input fails alone when the job runs.
            version: The rule version to run; defaults to the active version.
            decision_names: The decisions to evaluate; defaults to the whole model.
            caller: Who is submitting, for the execution audit. Fields left
                unset default to the current job's values.
            idempotency_key: Sending the same key with the same request returns
                the existing job instead of starting another. Defaults to a new
                key per call, so a retried request never starts two jobs.
            folder_key: The key of the folder the rule is deployed in.
            folder_path: The path of the folder, looked up and sent as its key.

        Returns:
            BusinessRuleEvaluationJob: The job's id, status, creation time and
            ``inputs_total``.

        Raises:
            ValueError: If ``name`` is blank, ``inputs`` is empty, or a required
                folder is missing.
            FolderNotFoundException: If no folder matches ``folder_path``.
            EnrichedException: If the service refuses the job.

        Examples:
            ```python
            from uipath.platform import UiPath
            from uipath.platform.business_rules import BusinessRuleJobInput

            client = UiPath()

            job = client.business_rules.submit_inline_evaluation_job(
                "Loan Pricing",
                [{"amount": 500}, BusinessRuleJobInput(id="loan-2", input={"amount": 5000})],
                folder_path="Finance",
            )
            ```
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        body = _inline_job_body(name, inputs, version, decision_names, caller)
        headers = _job_submit_headers(
            self._management_folder_key(folder_key, folder_path), idempotency_key
        )
        response = self.request(
            "POST",
            url=_INLINE_EVALUATION_JOBS_ENDPOINT,
            json=body,
            headers=headers,
            scoped="tenant",
        )
        return BusinessRuleEvaluationJob.model_validate(response.json())

    async def submit_inline_evaluation_job_async(
        self,
        name: str,
        inputs: Sequence[Union[BusinessRuleJobInput, Dict[str, Any]]],
        *,
        version: Optional[str] = None,
        decision_names: Optional[List[str]] = None,
        caller: Optional[BusinessRuleCaller] = None,
        idempotency_key: Optional[str] = None,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> BusinessRuleEvaluationJob:
        """Asynchronously start a bulk evaluation of inputs sent in the request.

        See ``submit_inline_evaluation_job()`` for the arguments.
        """
        name, folder_key, folder_path = self._overridden_resource(
            name, folder_key=folder_key, folder_path=folder_path
        )
        body = _inline_job_body(name, inputs, version, decision_names, caller)
        headers = _job_submit_headers(
            await self._management_folder_key_async(folder_key, folder_path),
            idempotency_key,
        )
        response = await self.request_async(
            "POST",
            url=_INLINE_EVALUATION_JOBS_ENDPOINT,
            json=body,
            headers=headers,
            scoped="tenant",
        )
        return BusinessRuleEvaluationJob.model_validate(response.json())

    def retrieve_evaluation_job(self, job_id: str) -> BusinessRuleEvaluationJob:
        """Retrieve a bulk evaluation job's status, and its results once finished.

        No folder is sent: the job carries its own.

        Args:
            job_id: The job's id, as the submit returned it.

        Returns:
            BusinessRuleEvaluationJob: ``progress`` while it runs; ``stats``
            and ``results`` once ``completed_at`` is set; ``error`` if it failed.

        Raises:
            ValueError: If ``job_id`` is not a GUID.
            EnrichedException: 404 ``JOB_NOT_FOUND`` alike for an unknown job,
                one past retention, and one the caller may not see.
        """
        response = self.request("GET", url=_job_endpoint(job_id), scoped="tenant")
        return BusinessRuleEvaluationJob.model_validate(response.json())

    async def retrieve_evaluation_job_async(
        self, job_id: str
    ) -> BusinessRuleEvaluationJob:
        """Asynchronously retrieve a bulk evaluation job.

        See ``retrieve_evaluation_job()`` for the arguments.
        """
        response = await self.request_async(
            "GET", url=_job_endpoint(job_id), scoped="tenant"
        )
        return BusinessRuleEvaluationJob.model_validate(response.json())

    def cancel_evaluation_job(self, job_id: str) -> BusinessRuleEvaluationJob:
        """Stop a bulk evaluation job.

        The service answers at once with the job still ``running``; it stops
        shortly after, and its status then reads ``cancelled``. Cancelling a
        cancelled job again returns it unchanged.

        Args:
            job_id: The job's id, as the submit returned it.

        Returns:
            BusinessRuleEvaluationJob: The job's status as the cancel left it.

        Raises:
            ValueError: If ``job_id`` is not a GUID.
            EnrichedException: 404 ``JOB_NOT_FOUND`` for a job the caller may
                not see; 409 ``JOB_NOT_CANCELLABLE`` once it has completed or failed; 403
                ``FOLDER_FORBIDDEN`` when the caller may see it but neither
                submitted it nor may edit business rules in its folder.
        """
        response = self.request(
            "POST", url=Endpoint(_job_endpoint(job_id) + "/cancel"), scoped="tenant"
        )
        return BusinessRuleEvaluationJob.model_validate(response.json())

    async def cancel_evaluation_job_async(
        self, job_id: str
    ) -> BusinessRuleEvaluationJob:
        """Asynchronously stop a bulk evaluation job.

        See ``cancel_evaluation_job()`` for the arguments.
        """
        response = await self.request_async(
            "POST", url=Endpoint(_job_endpoint(job_id) + "/cancel"), scoped="tenant"
        )
        return BusinessRuleEvaluationJob.model_validate(response.json())

    def inline_evaluation_job_results(
        self,
        job_id: str,
        *,
        limit: Optional[int] = None,
        continuation_token: Optional[str] = None,
    ) -> PagedResult[BusinessRuleJobResultLine]:
        """List one page of an inline job's result lines, in input order.

        Use it when the job's status carries no ``results.items``: too many
        lines to embed, or not read in time. Results can be read for 7 days
        after the job was accepted (the service's default).

        Args:
            job_id: The job's id, as the submit returned it.
            limit: Lines per page; the service defaults to 1000, at most 5000.
            continuation_token: The previous page's ``continuation_token``, for
                the page after it; omit for the first page.

        Returns:
            PagedResult[BusinessRuleJobResultLine]: The page, with
            ``continuation_token`` set while another follows.

        Raises:
            ValueError: If ``job_id`` is not a GUID, ``limit`` is below 1, or
                the service's next-page link carries no cursor.
            EnrichedException: 404 ``JOB_NOT_FOUND``; 409
                ``JOB_RESULTS_IN_BUCKET`` for a bucket job, whose results are
                files in its output bucket; 400 ``INVALID_REQUEST`` for a
                ``limit`` over the service's maximum; 410
                ``JOB_RESULTS_EXPIRED`` past retention.

        Examples:
            ```python
            from uipath.platform import UiPath

            client = UiPath()

            token = None
            while True:
                page = client.business_rules.inline_evaluation_job_results(
                    job.job_id, continuation_token=token
                )
                for line in page.items:
                    print(line.index, line.status)
                token = page.continuation_token
                if not token:
                    break
            ```
        """
        response = self.request(
            "GET",
            url=Endpoint(_job_endpoint(job_id) + "/results"),
            params=_results_params(limit, continuation_token),
            headers={"Accept": "application/json"},
            scoped="tenant",
        )
        return _to_results_page(response.json())

    async def inline_evaluation_job_results_async(
        self,
        job_id: str,
        *,
        limit: Optional[int] = None,
        continuation_token: Optional[str] = None,
    ) -> PagedResult[BusinessRuleJobResultLine]:
        """Asynchronously list one page of an inline job's result lines.

        See ``inline_evaluation_job_results()`` for the arguments.
        """
        response = await self.request_async(
            "GET",
            url=Endpoint(_job_endpoint(job_id) + "/results"),
            params=_results_params(limit, continuation_token),
            headers={"Accept": "application/json"},
            scoped="tenant",
        )
        return _to_results_page(response.json())

    def _fetch_artefact(self, link: BusinessRuleDownload) -> bytes:
        """Fetch the archive a download link points at.

        A signed link carries its own grant, so it is fetched without the
        platform token, which must not reach a storage origin.
        """
        uri = _download_uri(link)
        # Not request(): its errors and HTTP instrumentation spans name the URL,
        # whose query string is the access grant.
        with suppress_http_instrumentation():
            if link.requires_auth:
                headers = self._platform_auth_headers(uri)
                # No redirects: a 3xx would carry the token past the origin check.
                response = self._client.get(
                    uri, headers=headers, follow_redirects=False
                )
            else:
                with httpx.Client(**_artefact_client_kwargs()) as client:
                    response = client.get(uri)
        _raise_for_artefact_status(response)
        return response.content

    async def _fetch_artefact_async(self, link: BusinessRuleDownload) -> bytes:
        """Asynchronously fetch the archive a download link points at."""
        uri = _download_uri(link)
        with suppress_http_instrumentation():
            if link.requires_auth:
                headers = await self._platform_auth_headers_async(uri)
                response = await self._client_async.get(
                    uri, headers=headers, follow_redirects=False
                )
            else:
                async with httpx.AsyncClient(**_artefact_client_kwargs()) as client:
                    response = await client.get(uri)
        _raise_for_artefact_status(response)
        return response.content

    def _platform_auth_headers(self, uri: str) -> Dict[str, str]:
        """Return the token headers for a link, refusing one off the platform."""
        self._check_platform_origin(uri)
        headers: Dict[str, str] = {}
        self._add_authorization(headers)
        return headers

    async def _platform_auth_headers_async(self, uri: str) -> Dict[str, str]:
        """``_platform_auth_headers`` for async callers."""
        self._check_platform_origin(uri)
        headers: Dict[str, str] = {}
        await self._add_authorization_async(headers)
        return headers

    def _check_platform_origin(self, uri: str) -> None:
        """Refuse a link off the platform.

        The link comes from a response, so the token goes only to the origin
        the client was configured with.
        """
        platform_url = httpx.URL(self._url.base_url)
        target_url = httpx.URL(uri)
        if (target_url.scheme, target_url.netloc) != (
            platform_url.scheme,
            platform_url.netloc,
        ):
            raise RuntimeError(
                "The authenticated download link does not point at the platform"
            )

    def _management_folder_key(
        self, folder_key: Optional[str], folder_path: Optional[str]
    ) -> str:
        """Return the folder key a management call sends, looking up a path.

        The same fallbacks a run has: an explicit key or path first, then
        ``UIPATH_FOLDER_KEY``, then ``UIPATH_FOLDER_PATH``.
        """
        selected_key, selected_path = self._select_folder(folder_key, folder_path)
        if selected_key:
            return selected_key
        return self._folders_service.retrieve_folder_key(selected_path)

    async def _management_folder_key_async(
        self, folder_key: Optional[str], folder_path: Optional[str]
    ) -> str:
        """Asynchronously return the folder key a management call sends."""
        selected_key, selected_path = self._select_folder(folder_key, folder_path)
        if selected_key:
            return selected_key
        return await self._folders_service.retrieve_folder_key_async(selected_path)

    def _prepare_run(
        self,
        business_rule_name: str,
        input_arguments: Dict[str, Any],
        folder_key: Optional[str],
        folder_path: Optional[str],
    ) -> _RunTarget:
        """Do what run() and run_async() share before the first network call.

        Decides between a debug and a deployed run, applies a binding, validates
        the arguments and, for a deployed run, picks the folder, so only the
        folder lookup and the request itself differ between the two.
        """
        is_debug = _is_debug_run(folder_key, folder_path)
        business_rule_name, folder_key, folder_path = self._overridden_resource(
            business_rule_name, folder_key=folder_key, folder_path=folder_path
        )
        _validate_run_arguments(business_rule_name, input_arguments)
        if is_debug:
            return _RunTarget(business_rule_name=business_rule_name, is_debug=True)
        selected_key, selected_path = self._select_folder(folder_key, folder_path)
        return _RunTarget(
            business_rule_name=business_rule_name,
            folder_key=selected_key,
            folder_path=selected_path,
        )

    # Not on run(): routing depends on whether the caller named a folder, so
    # _prepare_run decides it before a binding swaps the folder.
    @resource_override(resource_type="businessRule")
    def _overridden_resource(
        self,
        name: str,
        folder_key: Optional[str] = None,
        folder_path: Optional[str] = None,
    ) -> Tuple[str, Optional[str], Optional[str]]:
        return name, folder_key, folder_path

    def _select_folder(
        self, folder_key: Optional[str], folder_path: Optional[str]
    ) -> Tuple[Optional[str], Optional[str]]:
        """Pick where the folder key comes from, as a ``(key, path)`` pair.

        Exactly one of the two is set: a key ready to send, or a path still to
        look up. Blank values count as not given, so they fall back to the
        environment.
        """
        has_folder_key = _has_value(folder_key)
        has_folder_path = _has_value(folder_path)
        if has_folder_key and has_folder_path:
            raise ValueError("Only one of folder_key or folder_path can be provided")
        if has_folder_key:
            return folder_key, None
        if has_folder_path:
            return None, folder_path
        if self._folder_key:
            return self._folder_key, None
        if self._folder_path:
            return None, self._folder_path
        raise ValueError(
            "A folder is required for a deployed business rule: pass folder_key or "
            "folder_path, or set UIPATH_FOLDER_KEY or UIPATH_FOLDER_PATH"
        )

    def _resolve_folder_key(self, run_target: _RunTarget) -> str:
        """Return the key of the folder the rule runs in, looking up a path.

        A path that matches no folder raises FolderNotFoundException.
        """
        if run_target.folder_key:
            return run_target.folder_key
        return self._folders_service.retrieve_folder_key(run_target.folder_path)

    async def _resolve_folder_key_async(self, run_target: _RunTarget) -> str:
        """Asynchronously return the key of the folder the rule runs in."""
        if run_target.folder_key:
            return run_target.folder_key
        return await self._folders_service.retrieve_folder_key_async(
            run_target.folder_path
        )

    def _evaluate_spec(
        self,
        business_rule_name: str,
        input_arguments: Dict[str, Any],
        *,
        folder_key: str,
        version: Optional[str] = None,
        decision_names: Optional[List[str]] = None,
        caller: Optional[BusinessRuleCaller] = None,
    ) -> RequestSpec:
        request_body: Dict[str, Any] = {
            "businessRuleName": business_rule_name,
            "input": input_arguments,
        }
        if _has_value(version):
            request_body["version"] = version
        if decision_names:
            request_body["decisionNames"] = decision_names
        caller_payload = _caller_payload(caller)
        if caller_payload:
            request_body["caller"] = caller_payload
        return RequestSpec(
            method="POST",
            endpoint=_EVALUATE_ENDPOINT,
            json=request_body,
            headers={HEADER_FOLDER_KEY: folder_key},
        )

    def _debug_evaluate_spec(
        self,
        business_rule_name: str,
        input_arguments: Dict[str, Any],
        *,
        decision_names: Optional[List[str]] = None,
    ) -> RequestSpec:
        request_body: Dict[str, Any] = {
            "businessRuleName": business_rule_name,
            "input": input_arguments,
        }
        if decision_names:
            request_body["decisionNames"] = decision_names
        return RequestSpec(
            method="POST",
            endpoint=_DEBUG_EVALUATE_ENDPOINT,
            json=request_body,
            headers=header_job_key(),
        )


def _is_debug_run(folder_key: Optional[str], folder_path: Optional[str]) -> bool:
    """Return whether this run debugs the project instead of a deployed rule.

    A folder the caller names always means a deployed rule. Otherwise a run in a
    debug session debugs the project, named by the session's job; without a job
    key there is no lineage to resolve the project from, so it runs deployed.
    """
    if _has_value(folder_key) or _has_value(folder_path):
        return False
    if not _is_debug_session():
        return False
    return _has_value(UiPathConfig.job_key)


def _request_options(
    request_spec: RequestSpec, trace_context: Optional[BusinessRuleTraceContext]
) -> Dict[str, Any]:
    """Return the request() arguments for a spec, besides its method."""
    return {
        "url": request_spec.endpoint,
        "json": request_spec.json,
        "headers": _headers_with_trace(request_spec.headers, trace_context),
        "scoped": "tenant",
    }


def _caller_payload(caller: Optional[BusinessRuleCaller]) -> Dict[str, Any]:
    """Return the caller as the service names its fields, defaulting from the job.

    Blank fields are left out. ``isDebugRun`` goes with every caller, false unless
    the run is a debug session; a caller with every key blank and no debug run
    names no one, so it is returned empty and the request carries no caller.
    """
    given_caller = caller or BusinessRuleCaller()
    caller_keys = {
        "resourceKey": given_caller.resource_key or UiPathConfig.process_uuid,
        "runKey": given_caller.run_key or UiPathConfig.job_key,
        "folderKey": given_caller.folder_key or UiPathConfig.folder_key,
    }
    caller_fields: Dict[str, Any] = {}
    for field_name, field_value in caller_keys.items():
        if _has_value(field_value):
            caller_fields[field_name] = field_value
    is_debug_run = given_caller.is_debug_run
    if is_debug_run is None:
        is_debug_run = _is_debug_session()
    if not caller_fields and not is_debug_run:
        return {}
    caller_fields["isDebugRun"] = is_debug_run
    return caller_fields


def _is_debug_session() -> bool:
    return UiPathConfig.is_studio_project or UiPathConfig.is_rooted_to_debug_job


def _headers_with_trace(
    headers: Dict[str, str], trace_context: Optional[BusinessRuleTraceContext]
) -> Dict[str, str]:
    """Return the headers, pinned to ``trace_context`` when the caller gave one.

    BaseService adds the ambient trace header only when none is set, so an
    explicit one set here is what gets sent.
    """
    if trace_context is None:
        return headers
    return {**headers, HEADER_TRACEPARENT_ID: trace_context.to_traceparent()}


def _has_value(text: Optional[str]) -> bool:
    return bool(text and text.strip())


@dataclass(frozen=True)
class _RuleUpload:
    """A create-or-upgrade upload, settled before anything is sent.

    The endpoint is picked from what the caller sent: an archive goes to the
    rules route as it is, a DMN document — a ``.dmn`` file or inline text —
    to the from-dmn route for the service to pack.
    """

    endpoint: Endpoint
    files: Dict[str, Any]


def _prepare_upload(
    name: str,
    file: Optional[Union[str, Path, bytes]],
    dmn_xml: Optional[str],
) -> _RuleUpload:
    """Validate an upload's arguments and read its bytes, before any network call.

    Exactly one of ``file`` and ``dmn_xml`` is required. A file path is read
    here, so a missing file fails before the folder is resolved.
    """
    _validate_business_rule_name(name)
    if file is not None and dmn_xml is not None:
        raise ValueError("Only one of file or dmn_xml can be provided")
    if dmn_xml is not None:
        if not _has_value(dmn_xml):
            raise ValueError("dmn_xml must not be blank")
        return _RuleUpload(
            endpoint=_RULES_FROM_DMN_ENDPOINT,
            # No filename: the service binds dmnXml as a text field, not a file part.
            files={"dmnXml": (None, dmn_xml.encode("utf-8"))},
        )
    if file is None:
        raise ValueError("One of file or dmn_xml must be provided")
    if isinstance(file, bytes):
        return _RuleUpload(
            endpoint=_RULES_ENDPOINT,
            files={"file": (f"{name}.uirule", file)},
        )
    file_path = Path(file)
    file_bytes = file_path.read_bytes()
    endpoint = (
        _RULES_FROM_DMN_ENDPOINT
        if file_path.suffix.lower() == ".dmn"
        else _RULES_ENDPOINT
    )
    return _RuleUpload(
        endpoint=endpoint,
        files={"file": (file_path.name, file_bytes)},
    )


def _validation_body(
    file: Optional[Union[str, Path, bytes]], dmn_xml: Optional[str]
) -> Dict[str, Any]:
    """Return the request() body arguments for a validation: JSON text or a file part."""
    if file is not None and dmn_xml is not None:
        raise ValueError("Only one of file or dmn_xml can be provided")
    if dmn_xml is not None:
        if not _has_value(dmn_xml):
            raise ValueError("dmn_xml must not be blank")
        return {"json": {"dmnXml": dmn_xml}}
    if file is None:
        raise ValueError("One of file or dmn_xml must be provided")
    if isinstance(file, bytes):
        return {"files": {"file": ("rule.dmn", file)}}
    file_path = Path(file)
    return {"files": {"file": (file_path.name, file_path.read_bytes())}}


def _upload_fields(
    name: str, description: Optional[str], fail_if_exists: bool
) -> Dict[str, str]:
    """Return an upload's form fields; what is not sent is not stored."""
    fields = {"name": name}
    if description is not None:
        fields["description"] = description
    if fail_if_exists:
        fields["failIfExists"] = "true"
    return fields


def _list_spec(
    search: Optional[str],
    skip: int,
    top: int,
    order_by: Optional[str],
    order: Optional[str],
    folder_key: str,
) -> RequestSpec:
    params: Dict[str, Any] = {"skip": skip, "top": top}
    if _has_value(search):
        params["search"] = search
    if _has_value(order_by):
        params["orderBy"] = order_by
    if _has_value(order):
        params["order"] = order
    return RequestSpec(
        method="GET",
        endpoint=_RULES_ENDPOINT,
        params=params,
        headers={HEADER_FOLDER_KEY: folder_key},
    )


def _rule_endpoint(rule_key: str) -> Endpoint:
    """Return the one-rule endpoint, refusing a key that is not a GUID.

    The key goes into the URL path, so only something GUID-shaped belongs
    there; the service knows rules by nothing else.
    """
    return Endpoint(_RULE_ENDPOINT.format(rule_key=_parse_rule_key(rule_key)))


def _parse_rule_key(rule_key: str) -> str:
    try:
        return str(UUID(str(rule_key)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("rule_key must be a GUID") from None


def _to_rule_page(response_body: Any, skip: int, top: int) -> PagedResult[BusinessRule]:
    rule_page = _WireRuleList.model_validate(response_body)
    return PagedResult(
        items=rule_page.items,
        has_more=skip + len(rule_page.items) < rule_page.total_count,
        skip=skip,
        top=top,
    )


def _versions_spec(
    rule_key: str,
    is_default: Optional[bool],
    skip: int,
    top: int,
    order_by: Optional[str],
    order: Optional[str],
) -> RequestSpec:
    endpoint = Endpoint(_rule_endpoint(rule_key) + "/versions")
    validate_pagination_params(
        skip, top, max_skip=_MAX_LIST_SKIP, max_top=_MAX_LIST_PAGE_SIZE
    )
    params: Dict[str, Any] = {"skip": skip, "top": top}
    if is_default is not None:
        params["isDefault"] = "true" if is_default else "false"
    if _has_value(order_by):
        params["orderBy"] = order_by
    if _has_value(order):
        params["order"] = order
    return RequestSpec(method="GET", endpoint=endpoint, params=params)


def _to_version_page(
    response_body: Any, skip: int, top: int
) -> PagedResult[BusinessRuleVersion]:
    version_page = _WireVersionList.model_validate(response_body)
    return PagedResult(
        items=version_page.items,
        has_more=skip + len(version_page.items) < version_page.total_count,
        skip=skip,
        top=top,
    )


def _version_param(version: Optional[str]) -> Dict[str, str]:
    return {"version": version.strip()} if version and _has_value(version) else {}


def _search_param(search: Optional[str]) -> Dict[str, str]:
    return {"search": search} if search and _has_value(search) else {}


def _download_uri(link: BusinessRuleDownload) -> str:
    if not link.download_uri:
        raise RuntimeError("The download response did not include a link")
    if httpx.URL(link.download_uri).scheme != "https":
        raise RuntimeError("The download link must use https")
    return link.download_uri


def _artefact_client_kwargs() -> Dict[str, Any]:
    # A signed link needs no redirect, and following one would reach any host.
    return {**get_httpx_client_kwargs(), "follow_redirects": False}


def _raise_for_artefact_status(response: httpx.Response) -> None:
    # The message leaves out the URL: its query string is the access grant.
    # Not is_error: redirects are not followed, so a 3xx is a failure too.
    if not response.is_success:
        raise RuntimeError(
            f"Fetching the business rule archive failed with HTTP {response.status_code}"
        )


def _executions_params(
    rule_key: str,
    page_size: Optional[int],
    continuation_token: Optional[str],
    rule_version: Optional[str],
    results: Optional[Union[str, List[str]]],
    started_from: Optional[Union[str, datetime]],
    started_to: Optional[Union[str, datetime]],
) -> Dict[str, Any]:
    params: Dict[str, Any] = {"ruleKey": _parse_rule_key(rule_key)}
    if page_size is not None:
        if not 1 <= page_size <= _MAX_EXECUTIONS_PAGE_SIZE:
            raise ValueError(
                f"page_size must be between 1 and {_MAX_EXECUTIONS_PAGE_SIZE}"
            )
        params["pageSize"] = page_size
    if continuation_token and _has_value(continuation_token):
        params["nextPage"] = continuation_token
    if rule_version and _has_value(rule_version):
        params["ruleVersion"] = rule_version.strip()
    if results:
        params["result"] = [results] if isinstance(results, str) else list(results)
    if started_from is not None:
        params["startedTimeUtcStart"] = _instant(started_from, "started_from")
    if started_to is not None:
        params["startedTimeUtcEnd"] = _instant(started_to, "started_to")
    return params


def _instant(value: Union[str, datetime], argument: str) -> str:
    if isinstance(value, str):
        return value
    if value.tzinfo is None:
        raise ValueError(f"{argument} must carry a timezone, such as timezone.utc")
    return value.isoformat()


def _to_execution_page(response_body: Any) -> PagedResult[BusinessRuleExecution]:
    execution_page = _WireExecutionPage.model_validate(response_body)
    return PagedResult(
        items=execution_page.instances,
        continuation_token=execution_page.next_page,
        has_more=execution_page.has_more_results,
    )


def _job_rule_fields(
    name: str,
    version: Optional[str],
    decision_names: Optional[List[str]],
    caller: Optional[BusinessRuleCaller],
) -> Dict[str, Any]:
    """Return what both job submits send about the rule and the caller."""
    _validate_business_rule_name(name)
    body: Dict[str, Any] = {"businessRuleName": name}
    if _has_value(version):
        body["version"] = version
    if decision_names:
        body["decisionNames"] = decision_names
    # A job's caller has no isDebugRun: that is about a single evaluation.
    job_caller = {
        key: value
        for key, value in _caller_payload(caller).items()
        if key != "isDebugRun"
    }
    if job_caller:
        body["caller"] = job_caller
    return body


def _bucket_job_body(
    name: str,
    input_file: BusinessRuleJobFile,
    output_location: Optional[BusinessRuleJobOutput],
    version: Optional[str],
    decision_names: Optional[List[str]],
    caller: Optional[BusinessRuleCaller],
) -> Dict[str, Any]:
    if not (input_file.bucket_key and _has_value(input_file.bucket_key)) or not (
        input_file.path and _has_value(input_file.path)
    ):
        raise ValueError("input_file must carry a bucket_key and a path")
    body = _job_rule_fields(name, version, decision_names, caller)
    body["input"] = {"bucketKey": input_file.bucket_key, "path": input_file.path}
    if output_location is not None:
        output = output_location.model_dump(
            by_alias=True, include={"bucket_key", "path", "layout"}, exclude_none=True
        )
        if output:
            body["output"] = output
    return body


def _inline_job_body(
    name: str,
    inputs: Sequence[Union[BusinessRuleJobInput, Dict[str, Any]]],
    version: Optional[str],
    decision_names: Optional[List[str]],
    caller: Optional[BusinessRuleCaller],
) -> Dict[str, Any]:
    if not inputs:
        raise ValueError("inputs must hold at least one input")
    body = _job_rule_fields(name, version, decision_names, caller)
    body["inputs"] = [
        item.model_dump(exclude_none=True)
        if isinstance(item, BusinessRuleJobInput)
        else {"input": item}
        for item in inputs
    ]
    return body


def _job_submit_headers(
    folder_key: str, idempotency_key: Optional[str]
) -> Dict[str, str]:
    return {
        HEADER_FOLDER_KEY: folder_key,
        "Idempotency-Key": idempotency_key or str(uuid4()),
    }


def _results_params(
    limit: Optional[int], continuation_token: Optional[str]
) -> Dict[str, Any]:
    params: Dict[str, Any] = {}
    if limit is not None:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        params["limit"] = limit
    if continuation_token and _has_value(continuation_token):
        params["cursor"] = continuation_token
    return params


def _to_results_page(response_body: Any) -> PagedResult[BusinessRuleJobResultLine]:
    results_page = _WireResultsPage.model_validate(response_body)
    # next is a link with an opaque cursor; the cursor alone is the token.
    cursor = None
    if results_page.next:
        cursor = httpx.URL(results_page.next).params.get("cursor")
        # A next link means another page: ending here would drop its lines.
        if not cursor:
            raise ValueError(
                "The service's next-page link carries no cursor; cannot read the next page"
            )
    return PagedResult(
        items=results_page.items,
        continuation_token=cursor,
        has_more=cursor is not None,
    )


def _job_endpoint(job_id: str) -> Endpoint:
    try:
        parsed_id = UUID(str(job_id))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("job_id must be a GUID") from None
    return Endpoint(f"{_EVALUATION_JOBS_ENDPOINT}/{parsed_id}")


def _search_limit_error(name: str, rows_seen: int) -> ValueError:
    """The honest answer when a search ends at the paging limit, not the rules.

    Rows the service will never serve may still hold the name, so claiming
    "not found" would be wrong; only a search that saw every match may.
    """
    return ValueError(
        f"Cannot tell whether business rule '{name}' exists: more than "
        f"{rows_seen} rules match the search, which is as far as the list "
        "can page"
    )


def _rule_named(rules: List[BusinessRule], name: str) -> Optional[BusinessRule]:
    """Return the rule carrying the name, compared as the folder compares it.

    The search the page came from is an infix match, so the exact name —
    unique in the folder without regard to case — is picked out here.
    """
    wanted = name.strip().casefold()
    for rule in rules:
        if rule.name and rule.name.casefold() == wanted:
            return rule
    return None


def _validate_run_arguments(
    business_rule_name: str, input_arguments: Dict[str, Any]
) -> None:
    _validate_business_rule_name(business_rule_name)
    _validate_input_arguments(input_arguments)


def _validate_business_rule_name(business_rule_name: str) -> None:
    # Character rules are left to the service, which answers INVALID_REQUEST.
    if not _has_value(business_rule_name):
        raise ValueError("name must be specified")
    if len(business_rule_name) > _MAX_BUSINESS_RULE_NAME_LENGTH:
        raise ValueError(
            f"name must not exceed {_MAX_BUSINESS_RULE_NAME_LENGTH} characters"
        )


def _validate_input_arguments(input_arguments: Dict[str, Any]) -> None:
    if input_arguments is None:
        raise ValueError("input_arguments must not be None")
    if not isinstance(input_arguments, Mapping):
        raise ValueError(
            "input_arguments must be a mapping of the rule's input names to values, "
            f"not {type(input_arguments).__name__}"
        )


def _overall_status(
    decisions: List[BusinessRuleDecision], errors: List[BusinessRuleError]
) -> BusinessRuleStatus:
    if errors:
        return BusinessRuleStatus.ALL_FAILED
    failed_count = sum(1 for decision in decisions if decision.error is not None)
    if failed_count == 0:
        return BusinessRuleStatus.SUCCESS
    if failed_count == len(decisions):
        return BusinessRuleStatus.ALL_FAILED
    return BusinessRuleStatus.PARTIAL_SUCCESS


def _to_run_result(response_body: Any) -> BusinessRuleRunResult:
    wire_response = _WireResponse.model_validate(response_body)
    if wire_response.result is None:
        raise ValueError("The business rules response did not include a result")
    decisions = wire_response.result.decisions or []
    errors = wire_response.result.errors or []
    return BusinessRuleRunResult(
        status=_overall_status(decisions, errors),
        decisions=decisions,
        errors=errors,
        top_level_error=wire_response.error.code if wire_response.error else None,
        business_rule_name=wire_response.business_rule_name,
        version=wire_response.version,
        project_id=wire_response.project_id,
        file_name=wire_response.file_name,
    )
