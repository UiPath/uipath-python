import json
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Iterator, Optional
from unittest.mock import AsyncMock, Mock

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags
from pydantic import ValidationError
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.business_rules import (
    BusinessRuleCaller,
    BusinessRuleChange,
    BusinessRuleJobFile,
    BusinessRuleJobInput,
    BusinessRuleJobOutput,
    BusinessRulesService,
    BusinessRuleStatus,
    BusinessRuleTraceContext,
)
from uipath.platform.common._bindings import (
    GenericResourceOverwrite,
    ResourceOverwriteParser,
    _resource_overwrites,
)
from uipath.platform.common._config import UiPathConfig
from uipath.platform.constants import HEADER_FOLDER_KEY, HEADER_USER_AGENT
from uipath.platform.errors import EnrichedException, FolderNotFoundException

FOLDER_KEY = "5f1f1b0e-2b8a-4c1e-9b8e-1a2b3c4d5e6f"
TRACEPARENT = "x-uipath-traceparent-id"
RULE = "Loan Pricing"
JOB_KEY = "9d8c7b6a-5f4e-3d2c-1b0a-9f8e7d6c5b4a"


@pytest.fixture
def folders_service() -> Mock:
    folders = Mock()
    folders.retrieve_folder_key.return_value = FOLDER_KEY
    folders.retrieve_folder_key_async = AsyncMock(return_value=FOLDER_KEY)
    return folders


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    folders_service: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> BusinessRulesService:
    monkeypatch.delenv("UIPATH_FOLDER_KEY", raising=False)
    monkeypatch.delenv("UIPATH_FOLDER_PATH", raising=False)
    monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)
    monkeypatch.delenv("UIPATH_PROCESS_UUID", raising=False)
    monkeypatch.delenv("UIPATH_PROJECT_ID", raising=False)
    # Not a debug session unless a test says so, whatever uipath.json is nearby.
    monkeypatch.setattr(
        type(UiPathConfig), "is_rooted_to_debug_job", property(lambda self: False)
    )
    return BusinessRulesService(
        config=config,
        execution_context=execution_context,
        folders_service=folders_service,
    )


@pytest.fixture
def evaluate_url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/businessrules_/v1/business-rules/evaluate"


@pytest.fixture
def debug_url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/businessrules_/v1/business-rules/debug/evaluate"


def _service_response(
    result: dict[str, Any] | None = None, **extra: Any
) -> dict[str, Any]:
    response_body: dict[str, Any] = {
        "meta": {"timestamp": "2026-09-28T00:00:00Z"},
        **extra,
    }
    response_body["result"] = {"decisions": []} if result is None else result
    return response_body


def _single_decision_result(**outputs: Any) -> dict[str, Any]:
    return {"decisions": [{"decisionName": "RiskGrade", "outputs": outputs}]}


class TestRunContext:
    @pytest.mark.parametrize("business_rule_name", ["", "   ", "x" * 257])
    def test_rejects_a_blank_or_too_long_name(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        business_rule_name: str,
    ) -> None:
        with pytest.raises(ValueError, match="name"):
            service.run(business_rule_name, {}, folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize(
        "business_rule_name",
        ["Loan Pricing", "Préstamo Tarifa", "贷款定价", "Loan#1", "a/b", "x" * 256],
    )
    def test_leaves_the_name_characters_to_the_service(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        business_rule_name: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(business_rule_name, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == business_rule_name

    @pytest.mark.parametrize("value", [["age", 14], "age=14", 14])
    def test_rejects_non_mapping_input(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService, value: Any
    ) -> None:
        with pytest.raises(ValueError, match="input_arguments must be a mapping"):
            service.run(RULE, value, folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    def test_leaves_the_input_size_to_the_service(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService, evaluate_url: str
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())
        input_arguments = {f"k{i}": i for i in range(1000)}

        service.run(RULE, input_arguments, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["input"] == input_arguments


class TestFolder:
    def test_resolves_folder_path_to_key(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_path="Finance/Loans")

        folders_service.retrieve_folder_key.assert_called_once_with("Finance/Loans")
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert "x-uipath-folderpath" not in request.headers

    def test_falls_back_to_env_folder_key(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: Mock,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "env-folder-key")
        service = BusinessRulesService(config, execution_context, folders_service)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {})

        folders_service.retrieve_folder_key.assert_not_called()
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == "env-folder-key"

    def test_falls_back_to_env_folder_path(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: Mock,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_PATH", "Finance/Loans")
        service = BusinessRulesService(config, execution_context, folders_service)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {})

        folders_service.retrieve_folder_key.assert_called_once_with("Finance/Loans")
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert "x-uipath-folderpath" not in request.headers

    async def test_falls_back_to_env_folder_path_async(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: Mock,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_PATH", "Finance/Loans")
        service = BusinessRulesService(config, execution_context, folders_service)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        await service.run_async(RULE, {})

        folders_service.retrieve_folder_key_async.assert_awaited_once_with(
            "Finance/Loans"
        )
        folders_service.retrieve_folder_key.assert_not_called()
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_env_folder_key_wins_over_env_folder_path(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: Mock,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "env-folder-key")
        monkeypatch.setenv("UIPATH_FOLDER_PATH", "Finance/Loans")
        service = BusinessRulesService(config, execution_context, folders_service)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {})

        folders_service.retrieve_folder_key.assert_not_called()
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == "env-folder-key"

    def test_deployed_requires_a_folder(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="deployed business rule"):
            service.run(RULE, {})

        assert httpx_mock.get_requests() == []

    def test_deployed_rejects_a_blank_folder_key(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="deployed business rule"):
            service.run(RULE, {}, folder_key="   ")

        assert httpx_mock.get_requests() == []

    def test_sends_no_organization_unit_id(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert "x-uipath-organizationunitid" not in request.headers

    def test_rejects_both_folder_key_and_path(
        self, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="Only one of"):
            service.run(RULE, {}, folder_key=FOLDER_KEY, folder_path="Finance")

    def test_folder_path_that_matches_no_folder_raises_folder_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
    ) -> None:
        folders_service.retrieve_folder_key.side_effect = FolderNotFoundException(
            "Missing/Folder"
        )

        with pytest.raises(FolderNotFoundException):
            service.run(RULE, {}, folder_path="Missing/Folder")

        assert httpx_mock.get_requests() == []

    async def test_folder_path_that_matches_no_folder_raises_folder_not_found_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
    ) -> None:
        folders_service.retrieve_folder_key_async.side_effect = FolderNotFoundException(
            "Missing/Folder"
        )

        with pytest.raises(FolderNotFoundException):
            await service.run_async(RULE, {}, folder_path="Missing/Folder")

        assert httpx_mock.get_requests() == []


class TestDeployed:
    def test_sends_single_input_and_maps_decisions(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url,
            method="POST",
            json=_service_response(
                _single_decision_result(Grade="B", Rate=3.5),
                businessRuleName="Loan Pricing",
                version="1.0.3",
            ),
        )

        result = service.run(
            "Loan Pricing",
            {"creditScore": 740},
            version="1.0.3",
            decision_names=["RiskGrade"],
            folder_key=FOLDER_KEY,
        )

        assert result.status is BusinessRuleStatus.SUCCESS
        assert result.status == "Success"
        assert result.model_dump(mode="json")["status"] == "Success"
        assert result.decisions[0].decision_name == "RiskGrade"
        assert result.decisions[0].outputs == {"Grade": "B", "Rate": 3.5}
        assert result.errors == []
        assert result.top_level_error is None
        assert result.business_rule_name == "Loan Pricing"
        assert result.version == "1.0.3"
        assert result.project_id is None

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {
            "businessRuleName": "Loan Pricing",
            "version": "1.0.3",
            "decisionNames": ["RiskGrade"],
            "input": {"creditScore": 740},
        }
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert request.headers["Authorization"] == "Bearer secret"
        assert (
            request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.BusinessRulesService.run/{version}"
        )

    def test_omits_optional_fields(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, version="  ", folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        body = json.loads(request.content)
        assert body == {"businessRuleName": RULE, "input": {}}

    def test_sends_no_explain_or_batch(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {"a": 1}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        body = json.loads(request.content)
        assert "explain" not in body
        assert "inputs" not in body

    async def test_run_async_names_itself_in_the_user_agent(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        await service.run_async(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert (
            request.headers[HEADER_USER_AGENT]
            == f"UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.BusinessRulesService.run_async/{version}"
        )

    async def test_run_async_resolves_folder_path(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url, json=_service_response(_single_decision_result(x=1))
        )

        result = await service.run_async(RULE, {"a": 1}, folder_path="Finance")

        folders_service.retrieve_folder_key_async.assert_awaited_once_with("Finance")
        assert result.status == BusinessRuleStatus.SUCCESS
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY


class TestCaller:
    def test_defaults_from_the_environment(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_PROCESS_UUID", "release-key")
        monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "caller-folder-key")
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {
            "resourceKey": "release-key",
            "runKey": JOB_KEY,
            "folderKey": "caller-folder-key",
            "isDebugRun": False,
        }
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_explicit_fields_win_over_the_environment(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_PROCESS_UUID", "release-key")
        monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(
            RULE,
            {},
            folder_key=FOLDER_KEY,
            caller=BusinessRuleCaller(run_key="agent-run", folder_key="agent-folder"),
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {
            "resourceKey": "release-key",
            "runKey": "agent-run",
            "folderKey": "agent-folder",
            "isDebugRun": False,
        }

    def test_blank_fields_are_left_out(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(
            RULE,
            {},
            folder_key=FOLDER_KEY,
            caller=BusinessRuleCaller(resource_key="release-key", run_key="  "),
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {
            "resourceKey": "release-key",
            "isDebugRun": False,
        }

    def test_no_caller_without_any_value(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert "caller" not in json.loads(request.content)

    def test_studio_web_debug_session_is_a_debug_run(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_PROJECT_ID", "studio-project-id")
        monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {
            "runKey": JOB_KEY,
            "isDebugRun": True,
        }

    def test_job_rooted_to_a_debug_session_is_a_debug_run(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            type(UiPathConfig), "is_rooted_to_debug_job", property(lambda self: True)
        )
        monkeypatch.setenv("UIPATH_PROCESS_UUID", "release-key")
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {
            "resourceKey": "release-key",
            "isDebugRun": True,
        }

    def test_explicit_is_debug_run_wins_over_the_session(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_PROJECT_ID", "studio-project-id")
        monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(
            RULE,
            {},
            folder_key=FOLDER_KEY,
            caller=BusinessRuleCaller(is_debug_run=False),
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {
            "runKey": JOB_KEY,
            "isDebugRun": False,
        }

    def test_debug_run_alone_is_sent(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(
            RULE,
            {},
            folder_key=FOLDER_KEY,
            caller=BusinessRuleCaller(is_debug_run=True),
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {"isDebugRun": True}


class TestResult:
    def test_partial_success_on_207(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url,
            status_code=207,
            json=_service_response(
                {
                    "decisions": [
                        {"decisionName": "RiskGrade", "outputs": {"Grade": "B"}},
                        {
                            "decisionName": "Payment",
                            "error": {
                                "code": "DECISION_FAILED",
                                "message": "null arithmetic",
                            },
                        },
                    ],
                }
            ),
        )

        result = service.run(RULE, {}, folder_key=FOLDER_KEY)

        assert result.status == BusinessRuleStatus.PARTIAL_SUCCESS
        assert result.decisions[1].error is not None
        assert result.decisions[1].error.code == "DECISION_FAILED"

    def test_every_decision_failing_is_all_failed(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url,
            status_code=207,
            json=_service_response(
                {
                    "decisions": [
                        {
                            "decisionName": "Payment",
                            "error": {"code": "DECISION_FAILED", "message": "x"},
                        }
                    ]
                }
            ),
        )

        result = service.run(RULE, {}, folder_key=FOLDER_KEY)

        assert result.status == BusinessRuleStatus.ALL_FAILED

    def test_input_level_error_is_all_failed(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url,
            status_code=207,
            json=_service_response(
                {
                    "errors": [
                        {
                            "code": "INPUT_VALIDATION_FAILED",
                            "message": "creditScore must be a number",
                        }
                    ]
                }
            ),
        )

        result = service.run(RULE, {}, folder_key=FOLDER_KEY)

        assert result.status == BusinessRuleStatus.ALL_FAILED
        assert result.errors[0].code == "INPUT_VALIDATION_FAILED"

    def test_carries_the_top_level_error(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url,
            status_code=207,
            json=_service_response(
                {"errors": [{"code": "INPUT_FAILED", "message": "x"}]},
                error={"code": "UPSTREAM_ERROR", "message": "y"},
            ),
        )

        result = service.run(RULE, {}, folder_key=FOLDER_KEY)

        assert result.top_level_error == "UPSTREAM_ERROR"

    def test_raises_when_the_result_is_missing(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url, json={"meta": {"timestamp": "2026-09-28T00:00:00Z"}}
        )

        with pytest.raises(ValueError, match="did not include a result"):
            service.run(RULE, {}, folder_key=FOLDER_KEY)

    def test_raises_enriched_exception_on_error_envelope(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=evaluate_url,
            status_code=404,
            json={
                "businessRuleName": "Missing",
                "error": {"code": "RULE_NOT_FOUND", "message": "no such rule"},
                "meta": {"timestamp": "2026-09-28T00:00:00Z"},
            },
        )

        with pytest.raises(EnrichedException) as exc:
            service.run("Missing", {}, folder_key=FOLDER_KEY)

        assert exc.value.status_code == 404


EXPLICIT_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
EXPLICIT_SPAN_ID = "00f067aa0ba902b7"
AMBIENT_TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
AMBIENT_SPAN_ID = "b7ad6b7169203331"


@pytest.fixture
def ambient_span() -> Iterator[None]:
    span = NonRecordingSpan(
        SpanContext(
            trace_id=int(AMBIENT_TRACE_ID, 16),
            span_id=int(AMBIENT_SPAN_ID, 16),
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
    )
    with trace.use_span(span):
        yield


class TestTraceContext:
    def test_explicit_trace_context_wins_over_ambient_span(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        ambient_span: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())
        explicit = BusinessRuleTraceContext(
            trace_id=EXPLICIT_TRACE_ID, parent_span_id=EXPLICIT_SPAN_ID
        )

        service.run(RULE, {}, folder_key=FOLDER_KEY, trace_context=explicit)

        request = httpx_mock.get_request()
        assert request is not None
        assert (
            request.headers[TRACEPARENT]
            == f"00-{EXPLICIT_TRACE_ID}-{EXPLICIT_SPAN_ID}-01"
        )

    def test_explicit_trace_context_wins_over_uipath_trace_id(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        ambient_span: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_TRACE_ID", AMBIENT_TRACE_ID)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())
        explicit = BusinessRuleTraceContext(
            trace_id=EXPLICIT_TRACE_ID, parent_span_id=EXPLICIT_SPAN_ID
        )

        service.run(RULE, {}, folder_key=FOLDER_KEY, trace_context=explicit)

        request = httpx_mock.get_request()
        assert request is not None
        assert (
            request.headers[TRACEPARENT]
            == f"00-{EXPLICIT_TRACE_ID}-{EXPLICIT_SPAN_ID}-01"
        )

    def test_ambient_trace_is_used_without_trace_context(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        ambient_span: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_TRACE_ID", raising=False)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert (
            request.headers[TRACEPARENT]
            == f"00-{AMBIENT_TRACE_ID}-{AMBIENT_SPAN_ID}-01"
        )

    async def test_ambient_trace_is_used_without_trace_context_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        ambient_span: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_TRACE_ID", raising=False)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        await service.run_async(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert (
            request.headers[TRACEPARENT]
            == f"00-{AMBIENT_TRACE_ID}-{AMBIENT_SPAN_ID}-01"
        )

    def test_opens_no_span_of_its_own(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        recorded_spans: InMemorySpanExporter,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_TRACE_ID", raising=False)
        httpx_mock.add_response(
            url=evaluate_url, json=_service_response(_single_decision_result(x=1))
        )

        with trace.get_tracer("test").start_as_current_span("caller") as caller_span:
            service.run(RULE, {"creditScore": 740}, folder_key=FOLDER_KEY)
            caller_context = caller_span.get_span_context()

        assert [span.name for span in recorded_spans.get_finished_spans()] == ["caller"]
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[TRACEPARENT] == (
            f"00-{caller_context.trace_id:032x}-{caller_context.span_id:016x}-01"
        )

    def test_sends_no_trace_header_outside_a_trace(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_TRACE_ID", raising=False)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert TRACEPARENT not in request.headers

    def test_override_does_not_leak_into_the_next_call(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        ambient_span: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_TRACE_ID", raising=False)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())
        httpx_mock.add_response(url=evaluate_url, json=_service_response())
        explicit = BusinessRuleTraceContext(
            trace_id=EXPLICIT_TRACE_ID, parent_span_id=EXPLICIT_SPAN_ID
        )

        service.run(RULE, {}, folder_key=FOLDER_KEY, trace_context=explicit)
        service.run(RULE, {}, folder_key=FOLDER_KEY)

        first, second = httpx_mock.get_requests()
        assert EXPLICIT_TRACE_ID in first.headers[TRACEPARENT]
        assert second.headers[TRACEPARENT].startswith(f"00-{AMBIENT_TRACE_ID}-")

    async def test_explicit_trace_context_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        ambient_span: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())
        explicit = BusinessRuleTraceContext(
            trace_id=EXPLICIT_TRACE_ID, parent_span_id=EXPLICIT_SPAN_ID
        )

        await service.run_async(RULE, {}, folder_key=FOLDER_KEY, trace_context=explicit)

        request = httpx_mock.get_request()
        assert request is not None
        assert (
            request.headers[TRACEPARENT]
            == f"00-{EXPLICIT_TRACE_ID}-{EXPLICIT_SPAN_ID}-01"
        )

    def test_explicit_trace_context_survives_a_retry(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        ambient_span: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, status_code=503)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())
        explicit = BusinessRuleTraceContext(
            trace_id=EXPLICIT_TRACE_ID, parent_span_id=EXPLICIT_SPAN_ID
        )

        service.run(RULE, {}, folder_key=FOLDER_KEY, trace_context=explicit)

        first, second = httpx_mock.get_requests()
        expected = f"00-{EXPLICIT_TRACE_ID}-{EXPLICIT_SPAN_ID}-01"
        assert first.headers[TRACEPARENT] == expected
        assert second.headers[TRACEPARENT] == expected

    def test_parent_span_id_accepts_uuid_form(self) -> None:
        context = BusinessRuleTraceContext(
            trace_id=EXPLICIT_TRACE_ID,
            parent_span_id=f"00000000-0000-0000-{EXPLICIT_SPAN_ID[:4]}-{EXPLICIT_SPAN_ID[4:]}",
        )

        assert context.parent_span_id == EXPLICIT_SPAN_ID

    def test_trace_id_accepts_uuid_form_and_upper_case(self) -> None:
        context = BusinessRuleTraceContext(
            trace_id="4BF92F35-77B3-4DA6-A3CE-929D0E0E4736",
            parent_span_id="00F067AA0BA902B7",
        )

        assert context.to_traceparent() == (
            f"00-{EXPLICIT_TRACE_ID}-{EXPLICIT_SPAN_ID}-01"
        )

    @pytest.mark.parametrize(
        ("trace_id", "parent_span_id", "message"),
        [
            ("abc", EXPLICIT_SPAN_ID, "trace_id must be 32 hex"),
            ("z" * 32, EXPLICIT_SPAN_ID, "trace_id must contain only hex"),
            ("0" * 32, EXPLICIT_SPAN_ID, "trace_id must not be all zeros"),
            (EXPLICIT_TRACE_ID, "abc", "parent_span_id must be 16 hex"),
            (EXPLICIT_TRACE_ID, "z" * 16, "parent_span_id must contain only hex"),
            (EXPLICIT_TRACE_ID, "0" * 16, "parent_span_id must not be all zeros"),
        ],
    )
    def test_rejects_malformed_ids(
        self, trace_id: str, parent_span_id: str, message: str
    ) -> None:
        with pytest.raises(ValidationError, match=message):
            BusinessRuleTraceContext(trace_id=trace_id, parent_span_id=parent_span_id)


@pytest.fixture
def rule_override() -> Iterator[None]:
    overwrite = GenericResourceOverwrite(
        resource_type="businessRule",
        name="Loan Pricing EU",
        folder_path="Finance/EU",
    )
    token = _resource_overwrites.set({"businessRule.Loan Pricing": overwrite})
    try:
        yield
    finally:
        _resource_overwrites.reset(token)


class TestResourceOverride:
    def test_parser_accepts_business_rule_bindings(self) -> None:
        overwrite = ResourceOverwriteParser.parse(
            "businessRule.Loan Pricing",
            {"name": "Loan Pricing EU", "folderPath": "Finance/EU"},
        )

        assert overwrite.resource_identifier == "Loan Pricing EU"
        assert overwrite.folder_identifier == "Finance/EU"

    def test_override_replaces_rule_name_and_folder(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
        rule_override: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_path="Finance")

        folders_service.retrieve_folder_key.assert_called_once_with("Finance/EU")
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == "Loan Pricing EU"
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    async def test_override_applies_to_run_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
        rule_override: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        await service.run_async(RULE, {}, folder_path="Finance")

        folders_service.retrieve_folder_key_async.assert_awaited_once_with("Finance/EU")
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == "Loan Pricing EU"

    def test_override_folder_replaces_callers_folder_key(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
        rule_override: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key="callers-folder-key")

        folders_service.retrieve_folder_key.assert_called_once_with("Finance/EU")
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == "Loan Pricing EU"
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    async def test_override_folder_replaces_callers_folder_key_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
        rule_override: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        await service.run_async(RULE, {}, folder_key="callers-folder-key")

        folders_service.retrieve_folder_key_async.assert_awaited_once_with("Finance/EU")
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == "Loan Pricing EU"
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_callers_folder_key_kept_without_a_matching_override(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
        rule_override: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run("Risk Tier", {}, folder_key="callers-folder-key")

        folders_service.retrieve_folder_key.assert_not_called()
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == "callers-folder-key"

    def test_other_rules_are_not_overridden(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        evaluate_url: str,
        rule_override: None,
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run("Risk Tier", {}, folder_path="Finance")

        folders_service.retrieve_folder_key.assert_called_once_with("Finance")
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == "Risk Tier"


PROJECT_ID = "041e6279-8a51-4aec-b2fa-6786704eba19"


@pytest.fixture
def studio_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Studio debug session: the project being debugged and its job."""
    monkeypatch.setenv("UIPATH_PROJECT_ID", PROJECT_ID)
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)


@pytest.fixture
def rooted_to_debug_job(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployed process running under a debug session (e.g. a solution debug)."""
    monkeypatch.setattr(
        type(UiPathConfig), "is_rooted_to_debug_job", property(lambda self: True)
    )
    monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)


class TestDebug:
    def test_studio_session_runs_the_project_rule(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        studio_debug: None,
    ) -> None:
        httpx_mock.add_response(
            url=debug_url,
            method="POST",
            json=_service_response(
                _single_decision_result(x=1),
                projectId=PROJECT_ID,
                fileName="Business rule.dmn",
            ),
        )

        result = service.run(RULE, {"a": 1}, decision_names=["RiskGrade"])

        assert result.status == BusinessRuleStatus.SUCCESS
        assert result.project_id == PROJECT_ID
        assert result.file_name == "Business rule.dmn"
        assert result.business_rule_name is None

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {
            "businessRuleName": RULE,
            "decisionNames": ["RiskGrade"],
            "input": {"a": 1},
        }
        assert request.headers["x-uipath-jobkey"] == JOB_KEY

    def test_job_rooted_to_a_debug_session_runs_the_project_rule(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        rooted_to_debug_job: None,
    ) -> None:
        httpx_mock.add_response(url=debug_url, json=_service_response())

        service.run(RULE, {})

        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers["x-uipath-jobkey"] == JOB_KEY

    def test_sends_no_folder_version_or_caller(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        debug_url: str,
        studio_debug: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "env-folder-key")
        monkeypatch.setenv("UIPATH_PROCESS_UUID", "release-key")
        httpx_mock.add_response(url=debug_url, json=_service_response())

        service.run(
            RULE,
            {},
            version="1.0.0",
            caller=BusinessRuleCaller(run_key="agent-run"),
        )

        folders_service.retrieve_folder_key.assert_not_called()
        request = httpx_mock.get_request()
        assert request is not None
        assert HEADER_FOLDER_KEY not in request.headers
        assert "x-uipath-organizationunitid" not in request.headers
        assert "x-uipath-folderpath" not in request.headers
        body = json.loads(request.content)
        assert "version" not in body
        assert "caller" not in body

    @pytest.mark.parametrize(
        ("folder_key", "folder_path"),
        [(FOLDER_KEY, None), (None, "Finance")],
        ids=["folder_key", "folder_path"],
    )
    def test_a_named_folder_runs_the_deployed_rule(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        studio_debug: None,
        folder_key: Optional[str],
        folder_path: Optional[str],
    ) -> None:
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=folder_key, folder_path=folder_path)

        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert "x-uipath-jobkey" not in request.headers

    def test_a_blank_folder_does_not_count_as_named(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        studio_debug: None,
    ) -> None:
        httpx_mock.add_response(url=debug_url, json=_service_response())

        service.run(RULE, {}, folder_key="  ")

        assert httpx_mock.get_request() is not None

    def test_a_session_without_a_job_key_runs_deployed(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_PROJECT_ID", PROJECT_ID)
        monkeypatch.setenv("UIPATH_JOB_KEY", "   ")
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {}, folder_key=FOLDER_KEY)

        assert httpx_mock.get_request() is not None

    def test_a_deployed_job_runs_deployed(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: Mock,
        evaluate_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_JOB_KEY", JOB_KEY)
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "env-folder-key")
        service = BusinessRulesService(config, execution_context, folders_service)
        httpx_mock.add_response(url=evaluate_url, json=_service_response())

        service.run(RULE, {})

        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == "env-folder-key"
        assert "x-uipath-jobkey" not in request.headers

    def test_rejects_too_long_rule_name(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService, studio_debug: None
    ) -> None:
        with pytest.raises(ValueError, match="256 characters"):
            service.run("x" * 257, {})

        assert httpx_mock.get_requests() == []

    def test_override_applies_to_debug_runs(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        studio_debug: None,
        rule_override: None,
    ) -> None:
        httpx_mock.add_response(url=debug_url, json=_service_response())

        service.run(RULE, {})

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == "Loan Pricing EU"
        assert HEADER_FOLDER_KEY not in request.headers

    def test_retries_like_any_platform_call(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        studio_debug: None,
    ) -> None:
        httpx_mock.add_response(url=debug_url, status_code=503)
        httpx_mock.add_response(
            url=debug_url, json=_service_response(_single_decision_result(x=1))
        )

        result = service.run(RULE, {})

        assert result.status == BusinessRuleStatus.SUCCESS
        assert len(httpx_mock.get_requests()) == 2

    def test_debug_run_opens_no_span_of_its_own(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        studio_debug: None,
        recorded_spans: InMemorySpanExporter,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_TRACE_ID", raising=False)
        httpx_mock.add_response(
            url=debug_url, json=_service_response(_single_decision_result(x=1))
        )

        with trace.get_tracer("test").start_as_current_span("caller") as caller_span:
            service.run(RULE, {"age": 14})
            caller_context = caller_span.get_span_context()

        assert [span.name for span in recorded_spans.get_finished_spans()] == ["caller"]
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[TRACEPARENT] == (
            f"00-{caller_context.trace_id:032x}-{caller_context.span_id:016x}-01"
        )

    def test_explicit_trace_context_on_debug_run(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        studio_debug: None,
        ambient_span: None,
    ) -> None:
        httpx_mock.add_response(url=debug_url, json=_service_response())
        explicit = BusinessRuleTraceContext(
            trace_id=EXPLICIT_TRACE_ID, parent_span_id=EXPLICIT_SPAN_ID
        )

        service.run(RULE, {}, trace_context=explicit)

        request = httpx_mock.get_request()
        assert request is not None
        assert (
            request.headers[TRACEPARENT]
            == f"00-{EXPLICIT_TRACE_ID}-{EXPLICIT_SPAN_ID}-01"
        )

    async def test_run_async_debug(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        debug_url: str,
        studio_debug: None,
    ) -> None:
        httpx_mock.add_response(
            url=debug_url, json=_service_response(projectId=PROJECT_ID)
        )

        result = await service.run_async(RULE, {})

        assert result.project_id == PROJECT_ID
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers["x-uipath-jobkey"] == JOB_KEY


RULE_KEY = "3f2c1a4b-6d7e-4f80-9a1b-2c3d4e5f6a7b"
VERSION_KEY = "0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9"
DMN_XML = '<?xml version="1.0" encoding="UTF-8"?><definitions name="Loan Pricing"/>'


@pytest.fixture
def rules_url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/businessrules_/api/v1/rules"


@pytest.fixture
def from_dmn_url(rules_url: str) -> str:
    return f"{rules_url}/from-dmn"


@pytest.fixture
def rule_url(rules_url: str) -> str:
    return f"{rules_url}/{RULE_KEY}"


def _rule_row(**extra: Any) -> dict[str, Any]:
    """One rule as the grid reads it; overrides lay service answers on top."""
    row: dict[str, Any] = {
        "key": RULE_KEY,
        "name": RULE,
        "description": None,
        "type": "UI_RULE",
        "folderKey": FOLDER_KEY,
        "solutionContext": None,
        "defaultVersion": {
            "key": VERSION_KEY,
            "ruleKey": RULE_KEY,
            "version": "1.0.0",
            "isDefault": True,
            "isActive": True,
            "fileName": "loan-pricing.uirule",
            "sizeBytes": 1234,
            "creationTime": "2026-11-30T00:00:00Z",
            "creatorUserKey": None,
        },
        "tags": [],
        "creationTime": "2026-11-30T00:00:00Z",
        "creatorUserKey": None,
        "lastModificationTime": "2026-11-30T00:00:00Z",
        "lastModifierUserKey": None,
    }
    row.update(extra)
    return row


def _error_body(code: str, **details: Any) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": code.replace("_", " ").lower()}
    if details:
        error["details"] = details
    return {"error": error}


MODES = ["sync", "async"]


async def _call(
    mode: str, service: BusinessRulesService, method: str, *args: Any, **kwargs: Any
) -> Any:
    """Calls `method`, or its `_async` twin in async mode."""
    if mode == "async":
        return await getattr(service, f"{method}_async")(*args, **kwargs)
    return getattr(service, method)(*args, **kwargs)


class TestCreateOrUpgrade:
    @pytest.mark.parametrize("mode", MODES)
    async def test_creates_from_a_uirule_file(
        self,
        mode: str,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
        tmp_path: Any,
    ) -> None:
        archive = tmp_path / "loan-pricing.uirule"
        archive.write_bytes(b"PK-archive-bytes")
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=201,
            json=_rule_row(change="CREATED"),
        )

        rule = await _call(
            mode,
            service,
            "create_or_upgrade",
            RULE,
            file=archive,
            folder_key=FOLDER_KEY,
        )

        assert rule.change is BusinessRuleChange.CREATED
        assert rule.key == RULE_KEY
        assert rule.default_version is not None
        assert rule.default_version.version == "1.0.0"
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert request.headers["content-type"].startswith("multipart/form-data")
        assert b'name="file"; filename="loan-pricing.uirule"' in request.content
        assert b"PK-archive-bytes" in request.content
        assert b'name="name"' in request.content
        assert RULE.encode() in request.content

    def test_a_taken_name_upgrades_to_a_new_version(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=200,
            json=_rule_row(
                change="NEW_VERSION",
                defaultVersion={"version": "1.0.4", "isDefault": True},
            ),
        )

        rule = service.create_or_upgrade(
            RULE, file=b"PK-newer-bytes", folder_key=FOLDER_KEY
        )

        assert rule.change is BusinessRuleChange.NEW_VERSION
        assert rule.default_version is not None
        assert rule.default_version.version == "1.0.4"

    def test_resending_stored_bytes_changes_nothing(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=200,
            json=_rule_row(change="EXISTING_VERSION"),
        )

        rule = service.create_or_upgrade(
            RULE, file=b"PK-same-bytes", folder_key=FOLDER_KEY
        )

        assert rule.change is BusinessRuleChange.EXISTING_VERSION

    def test_bytes_get_a_filename_from_the_rule_name(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url, method="POST", status_code=201, json=_rule_row()
        )

        service.create_or_upgrade(RULE, file=b"PK-bytes", folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert b'filename="Loan Pricing.uirule"' in request.content

    def test_inline_dmn_goes_to_the_from_dmn_route(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        from_dmn_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=from_dmn_url,
            method="POST",
            status_code=201,
            json=_rule_row(change="CREATED"),
        )

        rule = service.create_or_upgrade(RULE, dmn_xml=DMN_XML, folder_key=FOLDER_KEY)

        assert rule.change is BusinessRuleChange.CREATED
        request = httpx_mock.get_request()
        assert request is not None
        assert b'Content-Disposition: form-data; name="dmnXml"\r\n' in request.content
        assert DMN_XML.encode("utf-8") in request.content

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_dmn_file_goes_to_the_from_dmn_route(
        self,
        mode: str,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        from_dmn_url: str,
        tmp_path: Any,
    ) -> None:
        document = tmp_path / "loan-pricing.DMN"
        document.write_text(DMN_XML, encoding="utf-8")
        httpx_mock.add_response(
            url=from_dmn_url, method="POST", status_code=201, json=_rule_row()
        )

        await _call(
            mode,
            service,
            "create_or_upgrade",
            RULE,
            file=document,
            folder_key=FOLDER_KEY,
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert b'name="file"; filename="loan-pricing.DMN"' in request.content

    def test_omits_description_and_fail_if_exists_by_default(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url, method="POST", status_code=201, json=_rule_row()
        )

        service.create_or_upgrade(RULE, file=b"PK-bytes", folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert b"description" not in request.content
        assert b"failIfExists" not in request.content

    def test_sends_description_and_fail_if_exists_when_given(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url, method="POST", status_code=201, json=_rule_row()
        )

        service.create_or_upgrade(
            RULE,
            file=b"PK-bytes",
            description="Prices loans",
            fail_if_exists=True,
            folder_key=FOLDER_KEY,
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert b'name="description"' in request.content
        assert b"Prices loans" in request.content
        assert b'name="failIfExists"' in request.content
        assert b"true" in request.content

    def test_fail_if_exists_surfaces_the_name_conflict(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=409,
            json=_error_body("RULE_NAME_CONFLICT"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.create_or_upgrade(
                RULE, file=b"PK-bytes", fail_if_exists=True, folder_key=FOLDER_KEY
            )

        assert excinfo.value.status_code == 409
        assert "RULE_NAME_CONFLICT" in str(excinfo.value)

    def test_a_solution_managed_rule_refuses_the_upload(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=409,
            json=_error_body("RULE_SOLUTION_MANAGED"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.create_or_upgrade(RULE, file=b"PK-bytes", folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 409
        assert "RULE_SOLUTION_MANAGED" in str(excinfo.value)

    def test_an_unreadable_archive_answers_400(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=400,
            json=_error_body("ARTEFACT_INVALID"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.create_or_upgrade(RULE, file=b"not-a-zip", folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 400
        assert "ARTEFACT_INVALID" in str(excinfo.value)

    def test_an_invalid_model_answers_400_with_issues(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        from_dmn_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=from_dmn_url,
            method="POST",
            status_code=400,
            json=_error_body("DMN_INVALID", issues=["bad FEEL"]),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.create_or_upgrade(RULE, dmn_xml=DMN_XML, folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 400
        assert "DMN_INVALID" in str(excinfo.value)

    def test_validation_unavailable_answers_424_without_retrying(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        from_dmn_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=from_dmn_url,
            method="POST",
            status_code=424,
            json=_error_body("VALIDATION_UNAVAILABLE"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.create_or_upgrade(RULE, dmn_xml=DMN_XML, folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 424
        assert len(httpx_mock.get_requests()) == 1

    def test_a_service_token_is_refused(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=403,
            json=_error_body("USER_TOKEN_REQUIRED"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.create_or_upgrade(RULE, file=b"PK-bytes", folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 403
        assert "USER_TOKEN_REQUIRED" in str(excinfo.value)

    def test_rejects_both_file_and_dmn_xml(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="Only one of file or dmn_xml"):
            service.create_or_upgrade(
                RULE, file=b"PK-bytes", dmn_xml=DMN_XML, folder_key=FOLDER_KEY
            )

        assert httpx_mock.get_requests() == []

    def test_rejects_neither_file_nor_dmn_xml(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="One of file or dmn_xml"):
            service.create_or_upgrade(RULE, folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    def test_rejects_blank_dmn_xml(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="dmn_xml"):
            service.create_or_upgrade(RULE, dmn_xml="   ", folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    def test_rejects_a_blank_name(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="name"):
            service.create_or_upgrade("  ", file=b"PK-bytes", folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_missing_file_fails_before_any_request(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        mode: str,
        tmp_path: Any,
    ) -> None:
        with pytest.raises(FileNotFoundError):
            await _call(
                mode,
                service,
                "create_or_upgrade",
                RULE,
                file=tmp_path / "missing.uirule",
                folder_key=FOLDER_KEY,
            )

        assert httpx_mock.get_requests() == []

    def test_resolves_folder_path_to_key(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url, method="POST", status_code=201, json=_rule_row()
        )

        service.create_or_upgrade(RULE, file=b"PK-bytes", folder_path="Finance/Loans")

        folders_service.retrieve_folder_key.assert_called_once_with("Finance/Loans")
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_requires_a_folder(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="folder"):
            service.create_or_upgrade(RULE, file=b"PK-bytes")

        assert httpx_mock.get_requests() == []

    async def test_creates_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rules_url,
            method="POST",
            status_code=201,
            json=_rule_row(change="CREATED"),
        )

        rule = await service.create_or_upgrade_async(
            RULE, file=b"PK-bytes", folder_key=FOLDER_KEY
        )

        assert rule.change is BusinessRuleChange.CREATED
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY


class TestListRules:
    def test_lists_a_page(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=25",
            method="GET",
            json={"items": [_rule_row()], "totalCount": 1},
        )

        page = service.list(folder_key=FOLDER_KEY)

        assert len(page.items) == 1
        assert page.items[0].name == RULE
        assert page.items[0].change is None
        assert page.has_more is False
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_reports_more_pages(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=1",
            method="GET",
            json={"items": [_rule_row()], "totalCount": 3},
        )

        page = service.list(top=1, folder_key=FOLDER_KEY)

        assert page.has_more is True
        assert page.skip == 0
        assert page.top == 1

    def test_passes_search_and_ordering(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}?skip=10&top=50&search=Pricing&orderBy=CREATION_TIME&order=DESC",
            method="GET",
            json={"items": [], "totalCount": 0},
        )

        page = service.list(
            search="Pricing",
            skip=10,
            top=50,
            order_by="CREATION_TIME",
            order="DESC",
            folder_key=FOLDER_KEY,
        )

        assert page.items == []
        assert page.has_more is False

    @pytest.mark.parametrize(("skip", "top"), [(-1, 25), (10001, 25), (0, 0), (0, 101)])
    def test_rejects_paging_out_of_range(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        skip: int,
        top: int,
    ) -> None:
        with pytest.raises(ValueError):
            service.list(skip=skip, top=top, folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    async def test_lists_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=25",
            method="GET",
            json={"items": [_rule_row()], "totalCount": 1},
        )

        page = await service.list_async(folder_key=FOLDER_KEY)

        assert len(page.items) == 1


class TestRetrieveRule:
    def test_retrieves_by_key(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(url=rule_url, method="GET", json=_rule_row())

        rule = service.retrieve(RULE_KEY, folder_key=FOLDER_KEY)

        assert rule.key == RULE_KEY
        assert rule.name == RULE
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_an_unknown_key_answers_404(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rule_url,
            method="GET",
            status_code=404,
            json=_error_body("RULE_NOT_FOUND"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.retrieve(RULE_KEY, folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 404
        assert "RULE_NOT_FOUND" in str(excinfo.value)

    @pytest.mark.parametrize("rule_key", ["", "   ", "not-a-guid", "../rules"])
    def test_rejects_a_key_that_is_not_a_guid(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService, rule_key: str
    ) -> None:
        with pytest.raises(ValueError, match="GUID"):
            service.retrieve(rule_key, folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    async def test_retrieves_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(url=rule_url, method="GET", json=_rule_row())

        rule = await service.retrieve_async(RULE_KEY, folder_key=FOLDER_KEY)

        assert rule.key == RULE_KEY


class TestRetrieveRuleByName:
    @pytest.mark.parametrize("mode", MODES)
    async def test_override_applies_to_retrieve_by_name(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        rules_url: str,
        rule_override: None,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=100&search=Loan%20Pricing%20EU",
            method="GET",
            json={"items": [_rule_row(name="Loan Pricing EU")], "totalCount": 1},
        )

        rule = await _call(
            mode, service, "retrieve_by_name", RULE, folder_path="Finance"
        )

        assert rule.name == "Loan Pricing EU"
        lookup = (
            folders_service.retrieve_folder_key_async
            if mode == "async"
            else folders_service.retrieve_folder_key
        )
        lookup.assert_called_once_with("Finance/EU")

    def test_picks_the_exact_name_from_infix_matches(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        rows = [
            _rule_row(key=VERSION_KEY, name="Loan Pricing Legacy"),
            _rule_row(name="loan pricing"),
        ]
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=100&search=Loan%20Pricing",
            method="GET",
            json={"items": rows, "totalCount": 2},
        )

        rule = service.retrieve_by_name(RULE, folder_key=FOLDER_KEY)

        assert rule.key == RULE_KEY
        assert rule.name == "loan pricing"

    @pytest.mark.parametrize("mode", MODES)
    async def test_pages_until_the_name_is_found(
        self,
        mode: str,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        first_page = [_rule_row(name=f"LoanPricing {i}") for i in range(100)]
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=100&search=LoanPricing",
            method="GET",
            json={"items": first_page, "totalCount": 101},
        )
        httpx_mock.add_response(
            url=f"{rules_url}?skip=100&top=100&search=LoanPricing",
            method="GET",
            json={"items": [_rule_row(name="LoanPricing")], "totalCount": 101},
        )

        rule = await _call(
            mode, service, "retrieve_by_name", "LoanPricing", folder_key=FOLDER_KEY
        )

        assert rule.name == "LoanPricing"
        assert len(httpx_mock.get_requests()) == 2

    @pytest.mark.parametrize("mode", MODES)
    async def test_no_exact_match_raises_lookup_error(
        self,
        mode: str,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=100&search=LoanPricing",
            method="GET",
            json={"items": [_rule_row(name="LoanPricing Legacy")], "totalCount": 1},
        )

        with pytest.raises(LookupError, match="LoanPricing"):
            await _call(
                mode, service, "retrieve_by_name", "LoanPricing", folder_key=FOLDER_KEY
            )

    async def test_retrieves_by_name_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}?skip=0&top=100&search=Loan%20Pricing",
            method="GET",
            json={"items": [_rule_row()], "totalCount": 1},
        )

        rule = await service.retrieve_by_name_async(RULE, folder_key=FOLDER_KEY)

        assert rule.key == RULE_KEY

    @pytest.mark.parametrize("mode", MODES)
    async def test_rows_past_the_paging_limit_refuse_a_not_found_answer(
        self,
        mode: str,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from uipath.platform.business_rules import _business_rules_service

        monkeypatch.setattr(_business_rules_service, "_MAX_LIST_SKIP", 200)
        page = [_rule_row(name=f"LoanPricing {i}") for i in range(100)]
        for skip in (0, 100, 200):
            httpx_mock.add_response(
                url=f"{rules_url}?skip={skip}&top=100&search=LoanPricing",
                method="GET",
                json={"items": page, "totalCount": 1000},
            )

        with pytest.raises(ValueError, match="Cannot tell whether"):
            await _call(
                mode, service, "retrieve_by_name", "LoanPricing", folder_key=FOLDER_KEY
            )

        assert len(httpx_mock.get_requests()) == 3

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_search_that_ends_at_the_limit_still_answers_not_found(
        self,
        mode: str,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from uipath.platform.business_rules import _business_rules_service

        monkeypatch.setattr(_business_rules_service, "_MAX_LIST_SKIP", 200)
        page = [_rule_row(name=f"LoanPricing {i}") for i in range(100)]
        for skip in (0, 100, 200):
            httpx_mock.add_response(
                url=f"{rules_url}?skip={skip}&top=100&search=LoanPricing",
                method="GET",
                json={"items": page, "totalCount": 300},
            )

        with pytest.raises(LookupError, match="not found"):
            await _call(
                mode, service, "retrieve_by_name", "LoanPricing", folder_key=FOLDER_KEY
            )

        assert len(httpx_mock.get_requests()) == 3


class TestUpdateRule:
    def test_sends_a_full_replace(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rule_url,
            method="PUT",
            json=_rule_row(name="Loan Pricing v2", description=None),
        )

        rule = service.update(RULE_KEY, name="Loan Pricing v2", folder_key=FOLDER_KEY)

        assert rule.name == "Loan Pricing v2"
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {
            "name": "Loan Pricing v2",
            "description": None,
        }
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_sends_the_description_when_given(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rule_url,
            method="PUT",
            json=_rule_row(description="Prices loans"),
        )

        rule = service.update(
            RULE_KEY, name=RULE, description="Prices loans", folder_key=FOLDER_KEY
        )

        assert rule.description == "Prices loans"
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {
            "name": RULE,
            "description": "Prices loans",
        }

    def test_a_taken_name_answers_409(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rule_url,
            method="PUT",
            status_code=409,
            json=_error_body("RULE_NAME_CONFLICT"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.update(RULE_KEY, name="Taken Name", folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 409
        assert "RULE_NAME_CONFLICT" in str(excinfo.value)

    def test_an_unknown_key_answers_404(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rule_url,
            method="PUT",
            status_code=404,
            json=_error_body("RULE_NOT_FOUND"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.update(RULE_KEY, name=RULE, folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 404

    def test_rejects_a_blank_name(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="name"):
            service.update(RULE_KEY, name="  ", folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    async def test_updates_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rule_url, method="PUT", json=_rule_row(name="Loan Pricing v2")
        )

        rule = await service.update_async(
            RULE_KEY, name="Loan Pricing v2", folder_key=FOLDER_KEY
        )

        assert rule.name == "Loan Pricing v2"


class TestDeleteRule:
    def test_deletes_a_rule(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(url=rule_url, method="DELETE", status_code=204)

        service.delete(RULE_KEY, folder_key=FOLDER_KEY)

        request = httpx_mock.get_request()
        assert request is not None
        assert request.method == "DELETE"
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_deleting_again_answers_404(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=rule_url,
            method="DELETE",
            status_code=404,
            json=_error_body("RULE_NOT_FOUND"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.delete(RULE_KEY, folder_key=FOLDER_KEY)

        assert excinfo.value.status_code == 404
        assert "RULE_NOT_FOUND" in str(excinfo.value)

    def test_rejects_a_key_that_is_not_a_guid(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="GUID"):
            service.delete("not-a-guid", folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    async def test_deletes_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(url=rule_url, method="DELETE", status_code=204)

        await service.delete_async(RULE_KEY, folder_key=FOLDER_KEY)

        assert httpx_mock.get_request() is not None


class TestManagementFolder:
    def test_falls_back_to_env_folder_key(
        self,
        httpx_mock: HTTPXMock,
        config: UiPathApiConfig,
        execution_context: UiPathExecutionContext,
        folders_service: Mock,
        rule_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "env-folder-key")
        service = BusinessRulesService(config, execution_context, folders_service)
        httpx_mock.add_response(url=rule_url, method="GET", json=_rule_row())

        service.retrieve(RULE_KEY)

        folders_service.retrieve_folder_key.assert_not_called()
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == "env-folder-key"

    def test_rejects_both_folder_key_and_path(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="Only one of"):
            service.delete(RULE_KEY, folder_key=FOLDER_KEY, folder_path="Finance")

        assert httpx_mock.get_requests() == []


@pytest.fixture
def validate_url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/businessrules_/v1/business-rules/validate"


DMN = '<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/"/>'


class TestValidate:
    def test_sends_dmn_xml_as_json(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        validate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=validate_url, method="POST", json={"isValid": True, "issues": []}
        )

        result = service.validate(dmn_xml=DMN)

        assert result.is_valid is True
        assert result.issues == []
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {"dmnXml": DMN}
        assert HEADER_FOLDER_KEY not in request.headers

    def test_an_invalid_dmn_is_a_result_with_issues(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        validate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=validate_url,
            method="POST",
            json={
                "isValid": False,
                "issues": [
                    {
                        "code": "DMN_ERROR",
                        "message": "bad cell",
                        "elementId": "cell_risk_2_age",
                    },
                    {"code": "XML_UNSAFE", "message": "doctype"},
                ],
            },
        )

        result = service.validate(dmn_xml=DMN)

        assert result.is_valid is False
        assert [issue.code for issue in result.issues] == ["DMN_ERROR", "XML_UNSAFE"]
        assert result.issues[0].element_id == "cell_risk_2_age"
        assert result.issues[1].element_id is None

    def test_uploads_a_file_path_as_a_file_part(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        validate_url: str,
        tmp_path: Any,
    ) -> None:
        dmn_file = tmp_path / "loan-pricing.dmn"
        dmn_file.write_text(DMN)
        httpx_mock.add_response(
            url=validate_url, method="POST", json={"isValid": True, "issues": []}
        )

        service.validate(file=dmn_file)

        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers["content-type"].startswith("multipart/form-data")
        assert b'name="file"; filename="loan-pricing.dmn"' in request.content
        assert DMN.encode() in request.content

    def test_uploads_bytes_as_a_file_part(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        validate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=validate_url, method="POST", json={"isValid": True, "issues": []}
        )

        service.validate(file=DMN.encode())

        request = httpx_mock.get_request()
        assert request is not None
        assert b'name="file"; filename="rule.dmn"' in request.content

    @pytest.mark.parametrize(
        "kwargs, message",
        [
            ({}, "One of file or dmn_xml"),
            ({"file": b"x", "dmn_xml": DMN}, "Only one of"),
            ({"dmn_xml": "  "}, "must not be blank"),
        ],
    )
    def test_rejects_bad_arguments_before_sending(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        kwargs: dict[str, Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.validate(**kwargs)

        assert httpx_mock.get_requests() == []

    def test_nothing_to_examine_raises(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        validate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=validate_url,
            method="POST",
            status_code=400,
            json=_error_body("NOT_A_DMN_FILE"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            service.validate(dmn_xml="<bpmn/>")

        assert excinfo.value.status_code == 400
        assert "NOT_A_DMN_FILE" in str(excinfo.value)

    async def test_validates_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        validate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=validate_url,
            method="POST",
            json={"isValid": False, "issues": [{"code": "DMN_ERROR", "message": "m"}]},
        )

        result = await service.validate_async(file=DMN.encode())

        assert result.is_valid is False
        assert result.issues[0].code == "DMN_ERROR"

    def test_keeps_fields_the_service_adds(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        validate_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=validate_url,
            method="POST",
            json={"isValid": True, "issues": [], "warnings": ["w"]},
        )

        result = service.validate(dmn_xml=DMN)

        assert result.model_extra == {"warnings": ["w"]}


def _version_row(version: str, is_default: bool = False) -> dict[str, Any]:
    return {
        "key": VERSION_KEY,
        "ruleKey": RULE_KEY,
        "version": version,
        "isDefault": is_default,
        "isActive": True,
        "fileName": "loan-pricing.uirule",
        "sizeBytes": 1234,
        "creationTime": "2026-11-30T00:00:00Z",
        "creatorUserKey": None,
    }


class TestListVersions:
    def test_lists_a_page_with_the_folder_header(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rule_url}/versions?skip=0&top=2&isDefault=false&orderBy=CREATION_TIME&order=ASC",
            method="GET",
            json={
                "items": [_version_row("1.0.0"), _version_row("1.0.1")],
                "totalCount": 3,
            },
        )

        page = service.list_versions(
            RULE_KEY,
            is_default=False,
            top=2,
            order_by="CREATION_TIME",
            order="ASC",
            folder_key=FOLDER_KEY,
        )

        assert [version.version for version in page.items] == ["1.0.0", "1.0.1"]
        assert page.has_more is True
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    def test_a_key_that_is_not_a_guid_sends_nothing(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="GUID"):
            service.list_versions("../rules", folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []

    async def test_lists_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rule_url}/versions?skip=0&top=25",
            method="GET",
            json={"items": [_version_row("1.0.0", is_default=True)], "totalCount": 1},
        )

        page = await service.list_versions_async(RULE_KEY, folder_key=FOLDER_KEY)

        assert page.items[0].is_default is True
        assert page.has_more is False


SIGNED_URI = "https://storage.example.com/rules/loan-pricing.uirule?sig=grant"


def _download_link(**extra: Any) -> dict[str, Any]:
    link: dict[str, Any] = {
        "ruleKey": RULE_KEY,
        "name": RULE,
        "version": "1.0.1",
        "downloadUri": SIGNED_URI,
        "expiresAt": "2026-12-14T12:00:00Z",
        "requiresAuth": False,
    }
    link.update(extra)
    return link


class TestDownload:
    @pytest.mark.parametrize("mode", MODES)
    async def test_by_name_applies_the_binding(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        rules_url: str,
        tmp_path: Any,
        rule_override: None,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}/download?name=Loan+Pricing+EU",
            method="GET",
            json=_download_link(name="Loan Pricing EU"),
        )
        httpx_mock.add_response(url=SIGNED_URI, method="GET", content=b"PK-archive")

        link = await _call(
            mode,
            service,
            "download_by_name",
            RULE,
            tmp_path / "rule.uirule",
            folder_path="Finance",
        )

        assert link.name == "Loan Pricing EU"
        lookup = (
            folders_service.retrieve_folder_key_async
            if mode == "async"
            else folders_service.retrieve_folder_key
        )
        lookup.assert_called_once_with("Finance/EU")

    @pytest.mark.parametrize("mode", MODES)
    async def test_fetches_the_signed_link_without_the_platform_token(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        tmp_path: Any,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rule_url}/download?version=1.0.1",
            method="GET",
            json=_download_link(),
        )
        httpx_mock.add_response(url=SIGNED_URI, method="GET", content=b"PK-archive")
        destination = tmp_path / "rule.uirule"

        link = await _call(
            mode,
            service,
            "download",
            RULE_KEY,
            destination,
            version="1.0.1",
            folder_key=FOLDER_KEY,
        )

        assert destination.read_bytes() == b"PK-archive"
        assert link.version == "1.0.1"
        assert SIGNED_URI not in repr(link)
        link_request, artefact_request = httpx_mock.get_requests()
        assert link_request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert link_request.headers["authorization"] == "Bearer secret"
        assert "authorization" not in artefact_request.headers

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_link_that_requires_auth_is_fetched_with_the_token(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        tmp_path: Any,
        mode: str,
        base_url: str,
    ) -> None:
        platform_uri = f"{base_url}/artefacts/rule.uirule"
        httpx_mock.add_response(
            url=f"{rule_url}/download",
            method="GET",
            json=_download_link(requiresAuth=True, downloadUri=platform_uri),
        )
        httpx_mock.add_response(url=platform_uri, method="GET", content=b"PK-archive")

        await _call(
            mode,
            service,
            "download",
            RULE_KEY,
            tmp_path / "rule.uirule",
            folder_key=FOLDER_KEY,
        )

        artefact_request = httpx_mock.get_requests()[1]
        assert artefact_request.headers["authorization"] == "Bearer secret"

    async def test_an_async_download_asks_the_jobs_host_off_the_event_loop(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        job_host: Any,
        rule_url: str,
        tmp_path: Any,
        base_url: str,
    ) -> None:
        platform_uri = f"{base_url}/artefacts/rule.uirule"
        httpx_mock.add_response(
            url=f"{rule_url}/download",
            method="GET",
            json=_download_link(requiresAuth=True, downloadUri=platform_uri),
        )
        httpx_mock.add_response(url=platform_uri, method="GET", content=b"PK-archive")

        await service.download_async(
            RULE_KEY, tmp_path / "rule.uirule", folder_key=FOLDER_KEY
        )

        artefact_request = httpx_mock.get_requests()[1]
        assert artefact_request.headers["authorization"] == "Bearer host-token-2"
        assert len(job_host.asking_threads) == 2
        assert threading.get_ident() not in job_host.asking_threads

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_link_that_requires_auth_off_the_platform_is_refused(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        tmp_path: Any,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rule_url}/download",
            method="GET",
            json=_download_link(requiresAuth=True),
        )

        with pytest.raises(RuntimeError, match="does not point at the platform"):
            await _call(
                mode,
                service,
                "download",
                RULE_KEY,
                tmp_path / "rule.uirule",
                folder_key=FOLDER_KEY,
            )

        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.parametrize("mode", MODES)
    @pytest.mark.parametrize("requires_auth", [False, True])
    async def test_a_failed_fetch_does_not_name_the_link(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        tmp_path: Any,
        mode: str,
        base_url: str,
        requires_auth: bool,
    ) -> None:
        uri = (
            f"{base_url}/artefacts/rule.uirule?sig=grant"
            if requires_auth
            else SIGNED_URI
        )
        httpx_mock.add_response(
            url=f"{rule_url}/download",
            method="GET",
            json=_download_link(requiresAuth=requires_auth, downloadUri=uri),
        )
        httpx_mock.add_response(url=uri, method="GET", status_code=403)
        destination = tmp_path / "rule.uirule"

        with pytest.raises(RuntimeError, match="HTTP 403") as excinfo:
            await _call(
                mode, service, "download", RULE_KEY, destination, folder_key=FOLDER_KEY
            )

        assert "sig=grant" not in str(excinfo.value)
        assert not destination.exists()

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_link_that_is_not_https_is_refused(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        tmp_path: Any,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rule_url}/download",
            method="GET",
            json=_download_link(downloadUri="http://169.254.169.254/latest"),
        )

        with pytest.raises(RuntimeError, match="must use https"):
            await _call(
                mode,
                service,
                "download",
                RULE_KEY,
                tmp_path / "rule.uirule",
                folder_key=FOLDER_KEY,
            )

        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.parametrize("mode", MODES)
    @pytest.mark.parametrize("requires_auth", [False, True])
    async def test_a_redirect_is_not_followed(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        tmp_path: Any,
        mode: str,
        requires_auth: bool,
        base_url: str,
    ) -> None:
        # The token-bearing platform fetch must not follow a 3xx either, or it
        # could carry the token past the origin check.
        uri = f"{base_url}/artefacts/rule.uirule" if requires_auth else SIGNED_URI
        httpx_mock.add_response(
            url=f"{rule_url}/download",
            method="GET",
            json=_download_link(requiresAuth=requires_auth, downloadUri=uri),
        )
        httpx_mock.add_response(
            url=uri,
            method="GET",
            status_code=302,
            headers={"Location": "http://169.254.169.254/latest"},
        )
        destination = tmp_path / "rule.uirule"

        with pytest.raises(RuntimeError, match="HTTP 302"):
            await _call(
                mode, service, "download", RULE_KEY, destination, folder_key=FOLDER_KEY
            )

        assert len(httpx_mock.get_requests()) == 2
        assert not destination.exists()

    def test_by_name_sends_the_name_and_version(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
        tmp_path: Any,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}/download?name=Loan+Pricing&version=1.0.0",
            method="GET",
            json=_download_link(ruleKey=None, expiresAt=None, version="1.0.0"),
        )
        httpx_mock.add_response(url=SIGNED_URI, method="GET", content=b"PK-archive")

        link = service.download_by_name(
            RULE, tmp_path / "rule.uirule", version="1.0.0", folder_key=FOLDER_KEY
        )

        assert link.rule_key is None
        assert link.expires_at is None
        assert (tmp_path / "rule.uirule").read_bytes() == b"PK-archive"

    async def test_downloads_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        rules_url: str,
        tmp_path: Any,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rule_url}/download", method="GET", json=_download_link()
        )
        httpx_mock.add_response(
            url=f"{rules_url}/download?name=Loan+Pricing",
            method="GET",
            json=_download_link(),
        )
        httpx_mock.add_response(
            url=SIGNED_URI, method="GET", content=b"PK-archive", is_reusable=True
        )

        await service.download_async(
            RULE_KEY, tmp_path / "a.uirule", folder_key=FOLDER_KEY
        )
        await service.download_by_name_async(
            RULE, tmp_path / "b.uirule", folder_key=FOLDER_KEY
        )

        assert (tmp_path / "a.uirule").read_bytes() == b"PK-archive"
        assert (tmp_path / "b.uirule").read_bytes() == b"PK-archive"

    @pytest.mark.parametrize("mode", MODES)
    async def test_the_httpx_log_leaves_out_the_signed_links_query(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rule_url: str,
        tmp_path: Any,
        caplog: pytest.LogCaptureFixture,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rule_url}/download", method="GET", json=_download_link()
        )
        httpx_mock.add_response(url=SIGNED_URI, method="GET", content=b"PK-archive")

        with caplog.at_level(logging.INFO, logger="httpx"):
            await _call(
                mode,
                service,
                "download",
                RULE_KEY,
                tmp_path / "rule.uirule",
                folder_key=FOLDER_KEY,
            )

        lines = [r.getMessage() for r in caplog.records if r.name == "httpx"]
        assert any(
            "GET https://storage.example.com/rules/loan-pricing.uirule " in line
            for line in lines
        )
        assert "sig=" not in "\n".join(lines)


SUMMARY_ROW = {
    "ruleKey": RULE_KEY,
    "ruleName": RULE,
    "folderKey": FOLDER_KEY,
    "folderName": "Finance",
    "successCount": 7,
    "noMatchCount": 2,
    "errorCount": 1,
    "totalCount": 10,
    "versionCount": 2,
}


class TestListExecutionSummary:
    def test_sends_no_folder(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}/summary?search=loan",
            method="GET",
            json={"rules": [SUMMARY_ROW]},
        )

        rows = service.list_execution_summary(search="loan")

        assert rows[0].folder_name == "Finance"
        assert (rows[0].success_count, rows[0].no_match_count) == (7, 2)
        request = httpx_mock.get_request()
        assert request is not None
        assert HEADER_FOLDER_KEY not in request.headers

    async def test_lists_async(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}/summary", method="GET", json={"rules": []}
        )

        assert await service.list_execution_summary_async() == []


EXECUTION_ROW = {
    "instanceId": "i-1",
    "traceId": "a" * 32,
    "rootSpanId": "b" * 16,
    "ruleName": RULE,
    "ruleVersion": "1.0.1",
    "result": "Error",
    "startedTimeUtc": "2026-12-01T10:00:00.000Z",
    "durationMs": 12,
    "identity": {"type": "Robot", "key": "r-1"},
    "caller": {
        "type": "Process",
        "subType": "Agent",
        "resourceKey": "p-1",
        "runKey": JOB_KEY,
        "folderKey": FOLDER_KEY,
        "isDebugRun": False,
    },
    "inputCount": 1,
    "failedCount": 1,
    "errorCode": "INPUT_VALIDATION_FAILED",
    "errorMessage": "bad input",
}


class TestListExecutions:
    def test_maps_the_filters_and_the_cursor(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=(
                f"{rules_url}/instances?ruleKey={RULE_KEY}&pageSize=50&nextPage=50"
                "&ruleVersion=1.0.1&result=Error&result=NoMatch"
                "&startedTimeUtcStart=2026-12-01T00%3A00%3A00%2B00%3A00"
                "&startedTimeUtcEnd=2026-12-02T00%3A00%3A00Z"
            ),
            method="GET",
            json={
                "instances": [EXECUTION_ROW],
                "nextPage": "100",
                "hasMoreResults": True,
            },
        )

        page = service.list_executions(
            RULE_KEY,
            page_size=50,
            continuation_token="50",
            rule_version="1.0.1",
            results=["Error", "NoMatch"],
            started_from=datetime(2026, 12, 1, tzinfo=timezone.utc),
            started_to="2026-12-02T00:00:00Z",
            folder_key=FOLDER_KEY,
        )

        execution = page.items[0]
        assert execution.error_code == "INPUT_VALIDATION_FAILED"
        assert execution.identity is not None and execution.identity.type == "Robot"
        assert execution.caller is not None and execution.caller.sub_type == "Agent"
        assert page.continuation_token == "100"
        assert page.has_more is True
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    @pytest.mark.parametrize(
        "kwargs, message",
        [
            ({"page_size": 0}, "page_size"),
            ({"page_size": 501}, "page_size"),
            (
                {"started_from": datetime(2026, 12, 1)},
                "timezone",
            ),
        ],
    )
    def test_rejects_bad_arguments_before_sending(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        kwargs: dict[str, Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.list_executions(RULE_KEY, folder_key=FOLDER_KEY, **kwargs)

        assert httpx_mock.get_requests() == []

    def test_a_single_result_is_one_filter(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}/instances?ruleKey={RULE_KEY}&result=Error",
            method="GET",
            json={"instances": [], "nextPage": None, "hasMoreResults": False},
        )

        service.list_executions(RULE_KEY, results="Error", folder_key=FOLDER_KEY)

    async def test_the_last_page_has_no_token(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        rules_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{rules_url}/instances?ruleKey={RULE_KEY}",
            method="GET",
            json={"instances": [], "nextPage": None, "hasMoreResults": False},
        )

        page = await service.list_executions_async(RULE_KEY, folder_key=FOLDER_KEY)

        assert page.items == []
        assert page.continuation_token is None


JOB_ID = "0bcaea57-0f93-4163-81c7-e0cdadabd2a0"
BUCKET_KEY = "8f14e45f-ceea-4e7a-9b1f-2c3d4e5f6a70"


@pytest.fixture
def jobs_url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/businessrules_/v1/business-rules/evaluation/jobs"


def _accepted(**extra: Any) -> dict[str, Any]:
    return {
        "jobId": JOB_ID,
        "status": "accepted",
        "createdAt": "2026-12-14T10:00:00Z",
        **extra,
    }


class TestSubmitEvaluationJob:
    @pytest.mark.parametrize("mode", MODES)
    async def test_sends_the_bucket_job(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=jobs_url, method="POST", status_code=202, json=_accepted()
        )

        job = await _call(
            mode,
            service,
            "submit_evaluation_job",
            RULE,
            BusinessRuleJobFile(bucket_key=BUCKET_KEY, path="in/loans.jsonl"),
            output_location=BusinessRuleJobOutput(path="results/", layout="single"),
            version="1.0.1",
            decision_names=["approval"],
            caller=BusinessRuleCaller(resource_key="p-1", run_key=JOB_KEY),
            idempotency_key="submit-1",
            folder_key=FOLDER_KEY,
        )

        assert (job.job_id, job.status) == (JOB_ID, "accepted")
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert request.headers["idempotency-key"] == "submit-1"
        assert json.loads(request.content) == {
            "businessRuleName": RULE,
            "version": "1.0.1",
            "decisionNames": ["approval"],
            "caller": {"resourceKey": "p-1", "runKey": JOB_KEY},
            "input": {"bucketKey": BUCKET_KEY, "path": "in/loans.jsonl"},
            "output": {"path": "results/", "layout": "single"},
        }

    def test_sends_a_new_idempotency_key_per_call(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=jobs_url, method="POST", json=_accepted(), is_reusable=True
        )

        for _ in range(2):
            service.submit_evaluation_job(
                RULE,
                BusinessRuleJobFile(bucket_key=BUCKET_KEY, path="in.jsonl"),
                folder_key=FOLDER_KEY,
            )

        first, second = httpx_mock.get_requests()
        assert first.headers["idempotency-key"]
        assert first.headers["idempotency-key"] != second.headers["idempotency-key"]
        assert "output" not in json.loads(first.content)

    @pytest.mark.parametrize(
        "input_file",
        [
            BusinessRuleJobFile(bucket_key=" ", path="in.jsonl"),
            BusinessRuleJobFile(bucket_key=BUCKET_KEY, path=""),
            BusinessRuleJobFile(bucket_key=BUCKET_KEY),
        ],
    )
    def test_rejects_a_missing_input_before_sending(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        input_file: BusinessRuleJobFile,
    ) -> None:
        with pytest.raises(ValueError, match="bucket_key and a path"):
            service.submit_evaluation_job(RULE, input_file, folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []


class TestSubmitInlineEvaluationJob:
    @pytest.mark.parametrize("mode", MODES)
    async def test_sends_dicts_and_inputs_with_ids(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/inline",
            method="POST",
            status_code=202,
            json=_accepted(inputsTotal=2),
        )

        job = await _call(
            mode,
            service,
            "submit_inline_evaluation_job",
            RULE,
            [
                {"amount": 500},
                BusinessRuleJobInput(id="loan-2", input={"amount": 5000}),
            ],
            folder_key=FOLDER_KEY,
        )

        assert job.inputs_total == 2
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY
        assert json.loads(request.content)["inputs"] == [
            {"input": {"amount": 500}},
            {"input": {"amount": 5000}, "id": "loan-2"},
        ]

    def test_a_job_caller_carries_no_debug_flag(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/inline", method="POST", json=_accepted()
        )

        service.submit_inline_evaluation_job(
            RULE,
            [{"amount": 1}],
            caller=BusinessRuleCaller(resource_key="p-1", is_debug_run=True),
            folder_key=FOLDER_KEY,
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["caller"] == {"resourceKey": "p-1"}

    @pytest.mark.parametrize(
        "name, inputs, message",
        [(RULE, [], "at least one"), ("  ", [{"amount": 1}], "name")],
    )
    def test_rejects_bad_arguments_before_sending(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        name: str,
        inputs: list[Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.submit_inline_evaluation_job(name, inputs, folder_key=FOLDER_KEY)

        assert httpx_mock.get_requests() == []


class TestEvaluationJobBinding:
    @pytest.mark.parametrize("mode", MODES)
    @pytest.mark.parametrize("inline", [False, True])
    async def test_submits_apply_the_binding(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        folders_service: Mock,
        jobs_url: str,
        rule_override: None,
        mode: str,
        inline: bool,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/inline" if inline else jobs_url,
            method="POST",
            json=_accepted(),
        )
        data: Any = (
            [{"amount": 1}]
            if inline
            else BusinessRuleJobFile(bucket_key=BUCKET_KEY, path="in.jsonl")
        )
        method = "submit_inline_evaluation_job" if inline else "submit_evaluation_job"

        await _call(mode, service, method, RULE, data, folder_path="Finance")

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content)["businessRuleName"] == "Loan Pricing EU"
        lookup = (
            folders_service.retrieve_folder_key_async
            if mode == "async"
            else folders_service.retrieve_folder_key
        )
        lookup.assert_called_once_with("Finance/EU")


class TestRetrieveEvaluationJob:
    @pytest.mark.parametrize("mode", MODES)
    async def test_reads_a_finished_inline_job(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}",
            method="GET",
            json={
                **_accepted(status="completedWithFailures"),
                "businessRuleName": RULE,
                "completedAt": "2026-12-14T10:00:05Z",
                "durationMs": 5000,
                "stats": {
                    "submitted": 2,
                    "succeeded": 1,
                    "failed": 1,
                    "notEvaluated": 0,
                },
                "results": {
                    "kind": "inline",
                    "url": f"{JOB_ID}/results",
                    "items": [
                        {
                            "index": 0,
                            "status": "evaluated",
                            "output": {
                                "decisions": [
                                    {
                                        "decisionName": "approval",
                                        "outputs": {"approver": "Auto-approve"},
                                    }
                                ]
                            },
                        },
                        {
                            "index": 1,
                            "id": "loan-2",
                            "status": "error",
                            "error": {"code": "INPUT_LINE_INVALID", "message": "m"},
                        },
                    ],
                },
            },
        )

        job = await _call(mode, service, "retrieve_evaluation_job", JOB_ID)

        assert job.stats is not None and job.stats.failed == 1
        assert job.results is not None and job.results.items is not None
        first, second = job.results.items
        assert first.output is not None
        assert first.output.decisions[0].outputs == {"approver": "Auto-approve"}
        assert second.error is not None and second.error.code == "INPUT_LINE_INVALID"
        request = httpx_mock.get_request()
        assert request is not None
        assert HEADER_FOLDER_KEY not in request.headers

    def test_reads_a_running_bucket_job(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}",
            method="GET",
            headers={"Retry-After": "5"},
            json={
                **_accepted(status="running"),
                "progress": {"phase": "executing", "percent": 42.5, "inputsDone": 425},
                "input": {"bucketKey": BUCKET_KEY, "path": "in.jsonl"},
                "output": {
                    "bucketKey": BUCKET_KEY,
                    "path": "results/",
                    "layout": "perChunk",
                },
            },
        )

        job = service.retrieve_evaluation_job(JOB_ID)

        assert job.completed_at is None
        assert job.progress is not None and job.progress.inputs_done == 425
        assert job.output is not None and job.output.layout == "perChunk"

    def test_a_job_id_that_is_not_a_guid_sends_nothing(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService
    ) -> None:
        with pytest.raises(ValueError, match="GUID"):
            service.retrieve_evaluation_job("../rules")

        assert httpx_mock.get_requests() == []


class TestCancelEvaluationJob:
    @pytest.mark.parametrize("mode", MODES)
    async def test_posts_the_cancel(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/cancel",
            method="POST",
            status_code=202,
            json=_accepted(status="running"),
        )

        job = await _call(mode, service, "cancel_evaluation_job", JOB_ID)

        assert job.status == "running"
        request = httpx_mock.get_request()
        assert request is not None
        assert HEADER_FOLDER_KEY not in request.headers

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_finished_job_is_not_cancellable(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        mode: str,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/cancel",
            method="POST",
            status_code=409,
            json=_error_body("JOB_NOT_CANCELLABLE"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            await _call(mode, service, "cancel_evaluation_job", JOB_ID)

        assert excinfo.value.status_code == 409

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_job_id_that_is_not_a_guid_sends_nothing(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService, mode: str
    ) -> None:
        with pytest.raises(ValueError, match="GUID"):
            await _call(mode, service, "cancel_evaluation_job", "x/../y")

        assert httpx_mock.get_requests() == []


def _result_line(index: int) -> dict[str, Any]:
    return {
        "index": index,
        "status": "evaluated",
        "output": {
            "decisions": [{"decisionName": "approval", "outputs": {"n": index}}]
        },
    }


class TestListEvaluationJobResults:
    @pytest.mark.parametrize("mode", MODES)
    async def test_reads_a_page_and_its_cursor(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/results?limit=2&cursor=bzoy",
            method="GET",
            json={
                "items": [_result_line(2), _result_line(3)],
                "next": f"{JOB_ID}/results?cursor=bzo0&limit=2",
            },
        )

        page = await _call(
            mode,
            service,
            "inline_evaluation_job_results",
            JOB_ID,
            limit=2,
            continuation_token="bzoy",
        )

        assert [line.index for line in page.items] == [2, 3]
        assert page.items[0].output is not None
        assert page.items[0].output.decisions[0].outputs == {"n": 2}
        assert page.continuation_token == "bzo0"
        assert page.has_more is True
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers["accept"] == "application/json"

    def test_the_last_page_has_no_token(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/results",
            method="GET",
            json={"items": [_result_line(0)], "next": None},
        )

        page = service.inline_evaluation_job_results(JOB_ID)

        assert page.continuation_token is None
        assert page.has_more is False

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_bucket_job_has_no_results_here(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        mode: str,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/results",
            method="GET",
            status_code=409,
            json=_error_body("JOB_RESULTS_IN_BUCKET"),
        )

        with pytest.raises(EnrichedException) as excinfo:
            await _call(mode, service, "inline_evaluation_job_results", JOB_ID)

        assert excinfo.value.status_code == 409

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_limit_below_one_sends_nothing(
        self, httpx_mock: HTTPXMock, service: BusinessRulesService, mode: str
    ) -> None:
        with pytest.raises(ValueError, match="limit"):
            await _call(mode, service, "inline_evaluation_job_results", JOB_ID, limit=0)

        assert httpx_mock.get_requests() == []

    def test_a_blank_token_sends_no_cursor(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/results",
            method="GET",
            json={"items": [], "next": None},
        )

        service.inline_evaluation_job_results(JOB_ID, continuation_token="  ")

        request = httpx_mock.get_request()
        assert request is not None
        assert "cursor" not in request.url.params

    def test_reads_the_cursor_from_an_absolute_next_link(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/results",
            method="GET",
            json={
                "items": [_result_line(0)],
                "next": f"{jobs_url}/{JOB_ID}/results?limit=1&cursor=bzox",
            },
        )

        page = service.inline_evaluation_job_results(JOB_ID)

        assert page.continuation_token == "bzox"

    @pytest.mark.parametrize("mode", MODES)
    async def test_a_next_link_without_a_cursor_fails_loudly(
        self,
        httpx_mock: HTTPXMock,
        service: BusinessRulesService,
        jobs_url: str,
        mode: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{jobs_url}/{JOB_ID}/results",
            method="GET",
            json={"items": [_result_line(0)], "next": f"{JOB_ID}/results/page/2"},
        )

        with pytest.raises(ValueError, match="carries no cursor"):
            await _call(mode, service, "inline_evaluation_job_results", JOB_ID)
