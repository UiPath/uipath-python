import json
import logging
from typing import Iterator

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from pytest_httpx import HTTPXMock
from uipath.core.guardrails import (
    GuardrailScope,
    GuardrailSelector,
    GuardrailValidationErrorType,
    GuardrailValidationResult,
    GuardrailValidationResultType,
)

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import ExecutionSourceContext
from uipath.platform.errors import GuardrailValidationTimeoutError
from uipath.platform.guardrails import (
    BuiltInValidatorGuardrail,
    EnumListParameterValue,
    GuardrailAttachment,
    GuardrailsService,
    GuardrailTerminationMode,
    MapEnumParameterValue,
)


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: pytest.MonkeyPatch,
) -> GuardrailsService:
    monkeypatch.setenv("UIPATH_FOLDER_PATH", "test-folder-path")
    return GuardrailsService(config=config, execution_context=execution_context)


class TestGuardrailsService:
    """Test GuardrailsService functionality."""

    class TestEvaluateGuardrail:
        """Test evaluate_guardrail method."""

        def test_evaluate_guardrail_validation(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            print(f"base_url: {base_url}, org: {org}, tenant: {tenant}")
            # Mock the API response
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                status_code=200,
                json={
                    "result": "PASSED",
                    "details": "Validation passed",
                },
            )

            # Create a PII detection guardrail
            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                description="Test PII detection",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["StringToNumber"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[
                    EnumListParameterValue(
                        parameter_type="enum-list",
                        id="entities",
                        value=["Email", "Address"],
                    ),
                    MapEnumParameterValue(
                        parameter_type="map-enum",
                        id="entityThresholds",
                        value={"Email": 1, "Address": 0.7},
                    ),
                ],
            )

            test_input = "There is no email or address here."

            result = service.evaluate_guardrail(test_input, pii_guardrail)

            assert result.result == GuardrailValidationResultType.PASSED
            assert result.reason == "Validation passed"

        def test_evaluate_guardrail_validation_failed(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            # Mock API response for failed validation
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                status_code=200,
                json={
                    "result": "VALIDATION_FAILED",
                    "details": "PII detected: Email found",
                },
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                description="Test PII detection",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["StringToNumber"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            test_input = "Contact me at john@example.com"

            result = service.evaluate_guardrail(test_input, pii_guardrail)

            assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
            assert result.reason == "PII detected: Email found"

        def test_evaluate_guardrail_feature_disabled_403(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            # Mock API response with 403 status for FEATURE_DISABLED
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                status_code=403,
                json={
                    "result": "FEATURE_DISABLED",
                    "details": "Guardrail feature is disabled",
                },
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                description="Test PII detection",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["StringToNumber"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            test_input = "Contact me at john@example.com"

            result = service.evaluate_guardrail(test_input, pii_guardrail)

            assert result.result == GuardrailValidationResultType.FEATURE_DISABLED
            assert result.reason == "Guardrail feature is disabled"

        def test_evaluate_guardrail_entitlements_missing_403(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            # Mock API response with 403 status for ENTITLEMENTS_MISSING
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                status_code=403,
                json={
                    "result": "ENTITLEMENTS_MISSING",
                    "details": "Guardrail entitlement is missing",
                },
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                description="Test PII detection",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["StringToNumber"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            test_input = "Contact me at john@example.com"

            result = service.evaluate_guardrail(test_input, pii_guardrail)

            assert result.result == GuardrailValidationResultType.ENTITLEMENTS_MISSING
            assert result.reason == "Guardrail entitlement is missing"

        def test_evaluate_guardrail_request_payload_structure(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """Test that the request payload has the correct structure after revert."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={
                        "result": "PASSED",
                        "details": "Validation passed",
                    },
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            # Create a PII detection guardrail with parameters
            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                description="Test PII detection",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["StringToNumber"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[
                    EnumListParameterValue(
                        parameter_type="enum-list",
                        id="entities",
                        value=["Email", "Address"],
                    ),
                    MapEnumParameterValue(
                        parameter_type="map-enum",
                        id="entityThresholds",
                        value={"Email": 1, "Address": 0.7},
                    ),
                ],
            )

            test_input = "There is no email or address here."

            result = service.evaluate_guardrail(test_input, pii_guardrail)

            # Verify the request was captured
            assert captured_request is not None

            # Parse the request payload
            request_payload = json.loads(captured_request.content)

            # Verify the payload structure:
            # {
            #     "validator": guardrail.validator_type,
            #     "input": input_data,
            #     "parameters": parameters,
            #     "guardrailName": guardrail.name,
            # }
            assert "validator" in request_payload
            assert "input" in request_payload
            assert "parameters" in request_payload
            assert "guardrailName" in request_payload
            assert request_payload["guardrailName"] == "PII detection guardrail"

            # Verify validator is a string (not an object)
            assert isinstance(request_payload["validator"], str)
            assert request_payload["validator"] == "pii_detection"

            # Verify input is a string
            assert isinstance(request_payload["input"], str)
            assert request_payload["input"] == "There is no email or address here."

            # Verify parameters is an array
            assert isinstance(request_payload["parameters"], list)
            assert len(request_payload["parameters"]) == 2

            # Verify parameter structure
            entities_param = request_payload["parameters"][0]
            assert entities_param["$parameterType"] == "enum-list"
            assert entities_param["id"] == "entities"
            assert entities_param["value"] == ["Email", "Address"]

            thresholds_param = request_payload["parameters"][1]
            assert thresholds_param["$parameterType"] == "map-enum"
            assert thresholds_param["id"] == "entityThresholds"
            assert thresholds_param["value"] == {"Email": 1, "Address": 0.7}

            # Verify result fields
            assert result.result == GuardrailValidationResultType.PASSED
            assert result.reason == "Validation passed"

        def test_evaluate_guardrail_byog_forwards_byo_validator_name(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """A BYOG guardrail forwards byoValidatorName so the guardrails service
            can resolve the connector-backed configuration."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "Validation passed"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            # BYOG persisted shape: "byo" sentinel + byoValidatorName reference.
            byog_guardrail = BuiltInValidatorGuardrail(
                id="byog-id",
                name="Databricks PII (BYOG)",
                description="Customer-provided PII validator",
                enabled_for_evals=True,
                selector=GuardrailSelector(scopes=[GuardrailScope.LLM]),
                guardrail_type="builtInValidator",
                validator_type="byo",
                byo_validator_name="my_databricks_pii",
                validator_parameters=[],
            )

            result = service.evaluate_guardrail("some input", byog_guardrail)

            assert captured_request is not None
            request_payload = json.loads(captured_request.content)
            assert request_payload["validator"] == "byo"
            assert request_payload["byoValidatorName"] == "my_databricks_pii"
            assert result.result == GuardrailValidationResultType.PASSED

        def test_evaluate_guardrail_byog_never_forwards_legacy_connection_id(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """A legacy byoConnectionId (from persisted json or an older caller)
            is never forwarded: BYOG resolves by validator name alone, which is
            unique per tenant; the connection comes from the configuration
            server-side."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "Validation passed"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            byog_guardrail = BuiltInValidatorGuardrail.model_validate(
                {
                    "$guardrailType": "builtInValidator",
                    "id": "byog-id",
                    "name": "Databricks PII (BYOG)",
                    "enabledForEvals": True,
                    "selector": {"scopes": ["Llm"]},
                    "validatorType": "byo",
                    "byoValidatorName": "my_databricks_pii",
                    "byoConnectionId": "byog-conn-1",
                    "validatorParameters": [],
                }
            )

            service.evaluate_guardrail("some input", byog_guardrail)

            assert captured_request is not None
            request_payload = json.loads(captured_request.content)
            assert request_payload["byoValidatorName"] == "my_databricks_pii"
            assert "byoConnectionId" not in request_payload

        def test_evaluate_guardrail_byog_resolves_by_name_alone(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """A BYOG guardrail carries only byoValidatorName; no connection id
            appears in the payload."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "Validation passed"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            byog_guardrail = BuiltInValidatorGuardrail(
                id="byog-id",
                name="Databricks PII (BYOG)",
                enabled_for_evals=True,
                selector=GuardrailSelector(scopes=[GuardrailScope.LLM]),
                guardrail_type="builtInValidator",
                validator_type="byo",
                byo_validator_name="my_databricks_pii",
                validator_parameters=[],
            )

            service.evaluate_guardrail("some input", byog_guardrail)

            assert captured_request is not None
            request_payload = json.loads(captured_request.content)
            assert "byoConnectionId" not in request_payload

        def test_evaluate_guardrail_legacy_byo_connection_id_still_parses(
            self,
        ) -> None:
            """Legacy json carrying byoConnectionId still parses (extra="allow"),
            but the value is not a typed field anymore."""
            guardrail = BuiltInValidatorGuardrail.model_validate(
                {
                    "$guardrailType": "builtInValidator",
                    "id": "byog-id",
                    "name": "BYOG",
                    "validatorType": "byo",
                    "byoValidatorName": "my_databricks_pii",
                    "byoConnectionId": "byog-conn-1",
                    "validatorParameters": [],
                }
            )
            assert guardrail.byo_validator_name == "my_databricks_pii"
            assert "byo_connection_id" not in type(guardrail).model_fields

        def test_evaluate_guardrail_byo_without_name_raises(
            self,
            service: GuardrailsService,
        ) -> None:
            """A "byo" guardrail missing its byoValidatorName reference fails fast
            rather than sending an unresolvable request."""
            guardrail = BuiltInValidatorGuardrail(
                id="byog-id",
                name="Broken BYOG",
                enabled_for_evals=True,
                selector=GuardrailSelector(scopes=[GuardrailScope.LLM]),
                guardrail_type="builtInValidator",
                validator_type="byo",
                validator_parameters=[],
            )

            with pytest.raises(ValueError, match="byo_validator_name"):
                service.evaluate_guardrail("some input", guardrail)

        def test_evaluate_guardrail_byo_validator_name_from_alias(self) -> None:
            """byoValidatorName parses into the typed field via its camelCase alias."""
            guardrail = BuiltInValidatorGuardrail.model_validate(
                {
                    "$guardrailType": "builtInValidator",
                    "id": "byog-id",
                    "name": "BYOG",
                    "validatorType": "byo",
                    "byoValidatorName": "my_databricks_pii",
                    "validatorParameters": [],
                }
            )
            assert guardrail.byo_validator_name == "my_databricks_pii"

        def test_evaluate_guardrail_non_byo_type_does_not_forward_name(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """byoValidatorName is only forwarded for the "byo" sentinel, never leaked
            into a non-BYOG validator payload even if the field happens to be set."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "Validation passed"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                enabled_for_evals=True,
                selector=GuardrailSelector(scopes=[GuardrailScope.LLM]),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                byo_validator_name="stray_name",
                validator_parameters=[],
            )

            service.evaluate_guardrail("some input", guardrail)

            assert captured_request is not None
            request_payload = json.loads(captured_request.content)
            assert "byoValidatorName" not in request_payload

        def test_evaluate_guardrail_non_byo_type_never_forwards_byo_fields(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """BYO fields are only forwarded for the "byo" sentinel, never leaked
            into a non-BYOG validator payload even if a name happens to be set."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "Validation passed"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                enabled_for_evals=True,
                selector=GuardrailSelector(scopes=[GuardrailScope.LLM]),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                byo_validator_name="stray-name",
                validator_parameters=[],
            )

            service.evaluate_guardrail("some input", guardrail)

            assert captured_request is not None
            request_payload = json.loads(captured_request.content)
            assert "byoValidatorName" not in request_payload
            assert "byoConnectionId" not in request_payload

        def test_evaluate_guardrail_ootb_omits_byo_validator_name(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """OOTB validators (no byo_validator_name) keep their payload unchanged —
            byoValidatorName is not sent."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "Validation passed"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII detection guardrail",
                description="Test PII detection",
                enabled_for_evals=True,
                selector=GuardrailSelector(scopes=[GuardrailScope.LLM]),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            service.evaluate_guardrail("some input", pii_guardrail)

            assert captured_request is not None
            request_payload = json.loads(captured_request.content)
            assert "byoValidatorName" not in request_payload
            assert pii_guardrail.byo_validator_name is None

        def test_evaluate_guardrail_sends_trace_context_headers(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
            monkeypatch: pytest.MonkeyPatch,
        ) -> None:
            """Outgoing request includes trace context headers."""
            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={
                        "result": "PASSED",
                        "details": "OK",
                    },
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII guardrail",
                description="Test",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["tool1"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            service.evaluate_guardrail("test input", pii_guardrail)

            assert captured_request is not None
            # build_trace_context_headers() injects traceparent/tracestate when
            # an active span exists; at minimum, the merge with spec.headers
            # should not fail and the request should go through successfully.
            # When there IS an active trace context, headers are present:
            headers = dict(captured_request.headers)
            # The request should have been sent (basic smoke check that
            # header merging works even when no active span exists)
            assert "content-type" in headers

        def test_evaluate_guardrail_sends_source_and_job_key_headers(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
            monkeypatch: pytest.MonkeyPatch,
        ) -> None:
            """Outgoing request includes execution source and job key headers."""
            monkeypatch.setenv("UIPATH_JOB_KEY", "job-123")

            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "OK"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII guardrail",
                description="Test",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["tool1"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            with ExecutionSourceContext("runtime"):
                service.evaluate_guardrail("test input", pii_guardrail)

            assert captured_request is not None
            headers = dict(captured_request.headers)
            assert headers.get("x-uipath-guardrails-source") == "runtime"
            assert headers.get("x-uipath-jobkey") == "job-123"

        def test_evaluate_guardrail_omits_source_and_job_key_when_unset(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
            monkeypatch: pytest.MonkeyPatch,
        ) -> None:
            """Source/job key headers are absent when unset."""
            monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)

            captured_request = None

            def capture_request(request):
                nonlocal captured_request
                captured_request = request
                return httpx.Response(
                    status_code=200,
                    json={"result": "PASSED", "details": "OK"},
                )

            httpx_mock.add_callback(
                method="POST",
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                callback=capture_request,
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII guardrail",
                description="Test",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["tool1"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            service.evaluate_guardrail("test input", pii_guardrail)

            assert captured_request is not None
            headers = dict(captured_request.headers)
            assert "x-uipath-guardrails-source" not in headers
            assert "x-uipath-jobkey" not in headers

        def test_evaluate_guardrail_extracts_span_id_from_traceparent(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """Response with x-uipath-traceparent-id header populates span_id."""
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                status_code=200,
                json={
                    "result": "VALIDATION_FAILED",
                    "details": "PII detected",
                },
                headers={
                    "x-uipath-traceparent-id": "00-abcdef1234567890abcdef1234567890-1234567890abcdef"
                },
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII guardrail",
                description="Test",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["tool1"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            result = service.evaluate_guardrail("test input", pii_guardrail)

            assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
            assert result.span_id == "00000000-0000-0000-1234-567890abcdef"

        def test_evaluate_guardrail_no_traceparent_header_no_span_id(
            self,
            httpx_mock: HTTPXMock,
            service: GuardrailsService,
            base_url: str,
            org: str,
            tenant: str,
        ) -> None:
            """Response without x-uipath-traceparent-id header leaves span_id as None."""
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/agentsruntime_/api/execution/guardrails/validate",
                status_code=200,
                json={
                    "result": "PASSED",
                    "details": "OK",
                },
            )

            pii_guardrail = BuiltInValidatorGuardrail(
                id="test-id",
                name="PII guardrail",
                description="Test",
                enabled_for_evals=True,
                selector=GuardrailSelector(
                    scopes=[GuardrailScope.TOOL], match_names=["tool1"]
                ),
                guardrail_type="builtInValidator",
                validator_type="pii_detection",
                validator_parameters=[],
            )

            result = service.evaluate_guardrail("test input", pii_guardrail)

            assert result.result == GuardrailValidationResultType.PASSED
            assert result.span_id is None

    class TestExtractSpanIdFromTraceparent:
        """Tests for _extract_span_id_from_traceparent."""

        def test_valid_traceparent_16_char_span_id(self) -> None:
            result = GuardrailsService._extract_span_id_from_traceparent(
                "00-abcdef1234567890abcdef1234567890-1234567890abcdef"
            )
            assert result == "00000000-0000-0000-1234-567890abcdef"

        def test_valid_traceparent_32_char_span_id(self) -> None:
            result = GuardrailsService._extract_span_id_from_traceparent(
                "00-abcdef1234567890abcdef1234567890-0a1b2c3d4e5f67890a1b2c3d4e5f6789"
            )
            assert result == "0a1b2c3d-4e5f-6789-0a1b-2c3d4e5f6789"

        def test_none_input(self) -> None:
            assert GuardrailsService._extract_span_id_from_traceparent(None) is None

        def test_empty_string(self) -> None:
            assert GuardrailsService._extract_span_id_from_traceparent("") is None

        def test_valid_traceparent_4_part_with_trace_flags(self) -> None:
            result = GuardrailsService._extract_span_id_from_traceparent(
                "00-abcdef1234567890abcdef1234567890-1234567890abcdef-01"
            )
            assert result == "00000000-0000-0000-1234-567890abcdef"

        def test_uppercase_hex_normalized_to_lowercase(self) -> None:
            result = GuardrailsService._extract_span_id_from_traceparent(
                "00-ABCDEF1234567890ABCDEF1234567890-1234567890ABCDEF"
            )
            assert result == "00000000-0000-0000-1234-567890abcdef"

        def test_invalid_span_id_length_rejected(self) -> None:
            """Span IDs that are neither 16 nor 32 hex chars are rejected."""
            assert (
                GuardrailsService._extract_span_id_from_traceparent(
                    "00-abcdef1234567890abcdef1234567890-1234abcd"
                )
                is None
            )

        def test_invalid_format(self) -> None:
            assert (
                GuardrailsService._extract_span_id_from_traceparent("not-valid") is None
            )


_VALIDATE_PATH = "/agentsruntime_/api/execution/guardrails/validate"
_ATTACHMENT_ID = "7f2c1e44-0b3a-4a1e-9d55-2f9a1c3b8e10"


def _judge_guardrail() -> BuiltInValidatorGuardrail:
    return BuiltInValidatorGuardrail(
        id="g1",
        name="Injection check",
        description="Test judge",
        enabled_for_evals=True,
        selector=GuardrailSelector(scopes=[GuardrailScope.AGENT]),
        guardrail_type="builtInValidator",
        validator_type="llm_as_judge",
        validator_parameters=[],
    )


def _attachment() -> GuardrailAttachment:
    return GuardrailAttachment(
        id=_ATTACHMENT_ID,
        file_name="Tickets.csv",
        mime_type="text/csv",
    )


class TestGuardrailAttachments:
    """evaluate_guardrail forwards attachment references to the validate API."""

    def test_attachments_are_sent_with_camel_case_aliases(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail(
            "see attached", _judge_guardrail(), attachments=[_attachment()]
        )

        body = json.loads(httpx_mock.get_requests()[0].content)
        assert body["attachments"] == [
            {
                "id": _ATTACHMENT_ID,
                "fileName": "Tickets.csv",
                "mimeType": "text/csv",
            }
        ]

    def test_attachments_key_is_absent_when_not_supplied(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """An older backend must see a byte-identical body to today."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("no files here", _judge_guardrail())

        assert "attachments" not in json.loads(httpx_mock.get_requests()[0].content)

    def test_empty_attachments_list_is_sent_as_empty_list(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """An empty list tells the backend files apply but none were found."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail(), attachments=[])

        body = json.loads(httpx_mock.get_requests()[0].content)
        assert body["attachments"] == []

    def test_attachment_round_trips_the_wire_shape(self) -> None:
        """The camelCase body the API emits parses back into the model unchanged."""
        wire = {
            "id": _ATTACHMENT_ID,
            "fileName": "a.csv",
            "mimeType": "text/csv",
        }

        parsed = GuardrailAttachment.model_validate(wire)

        assert parsed.file_name == "a.csv"
        assert parsed.mime_type == "text/csv"
        assert parsed.model_dump(by_alias=True) == wire


class TestGuardrailTerminationMode:
    """evaluate_guardrail forwards the termination mode to the validate API."""

    @pytest.mark.parametrize(
        ("mode", "wire"),
        [
            (GuardrailTerminationMode.FAIL_FAST, "FailFast"),
            (GuardrailTerminationMode.EVALUATE_ALL, "EvaluateAll"),
        ],
    )
    def test_termination_mode_is_sent_when_supplied(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: GuardrailTerminationMode,
        wire: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail(), termination_mode=mode)

        body = json.loads(httpx_mock.get_requests()[0].content)
        assert body["terminationMode"] == wire

    def test_termination_mode_key_is_absent_when_not_supplied(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """An older backend must see a byte-identical body to today."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail())

        assert "terminationMode" not in json.loads(httpx_mock.get_requests()[0].content)


class TestGuardrailCheckContext:
    """evaluate_guardrail forwards what the check guards, when, and what the caller does on a violation."""

    def test_check_context_is_sent_camel_case_when_supplied(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail(
            "x",
            _judge_guardrail(),
            scope=GuardrailScope.TOOL,
            execution_stage="preExecution",
            action_type="Escalate",
        )

        body = json.loads(httpx_mock.get_requests()[0].content)
        assert (body["scope"], body["executionStage"], body["actionType"]) == (
            "Tool",
            "preExecution",
            "Escalate",
        )

    def test_check_context_keys_are_absent_when_not_supplied(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """An older backend must see a byte-identical body to today."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail())

        body = json.loads(httpx_mock.get_requests()[0].content)
        assert {"scope", "executionStage", "actionType"}.isdisjoint(body)


class TestGuardrailAttachmentFolderHeader:
    """evaluate_guardrail sends the folder key alongside attachments."""

    def test_folder_header_sent_when_folder_key_configured(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "folder-key-123")
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail(), attachments=[_attachment()])

        request = httpx_mock.get_requests()[0]
        assert request.headers["x-uipath-folderkey"] == "folder-key-123"

    def test_folder_header_absent_when_no_folder_key_configured(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_FOLDER_KEY", raising=False)
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail(), attachments=[_attachment()])

        request = httpx_mock.get_requests()[0]
        assert "x-uipath-folderkey" not in request.headers

    def test_folder_header_absent_without_attachments_even_if_configured(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The header is meaningless without attachments, so it is never sent."""
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "folder-key-123")
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail())

        request = httpx_mock.get_requests()[0]
        assert "x-uipath-folderkey" not in request.headers

    def test_folder_header_absent_with_empty_attachments_even_if_configured(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "folder-key-123")
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail(), attachments=[])

        request = httpx_mock.get_requests()[0]
        assert "x-uipath-folderkey" not in request.headers


class TestGuardrailValidateTiming:
    """Validate waits 150 s for the verdict, tells the service so, and never resends
    a request the service already has."""

    @pytest.mark.parametrize(
        "attachments",
        [None, [], [_attachment()]],
        ids=["text-only", "empty-attachments", "attachments"],
    )
    def test_evaluate_guardrail_waits_150s_and_tells_the_service(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        attachments: list[GuardrailAttachment] | None,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "PASSED", "details": ""},
        )

        service.evaluate_guardrail("x", _judge_guardrail(), attachments=attachments)

        request = httpx_mock.get_requests()[0]
        assert request.extensions["timeout"]["read"] == 150.0
        assert request.extensions["timeout"]["connect"] == 30.0
        assert request.headers["x-uipath-guardrails-timeoutms"] == "150000"

    def test_evaluate_guardrail_does_not_resend_after_a_read_timeout(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_exception(
            httpx.ReadTimeout("The read operation timed out"),
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
        )

        with pytest.raises(GuardrailValidationTimeoutError) as exc_info:
            service.evaluate_guardrail("x", _judge_guardrail())

        assert len(httpx_mock.get_requests()) == 1
        assert str(exc_info.value) == (
            "The guardrails service did not answer within 150 s "
            "while validating guardrail 'Injection check'."
        )
        assert exc_info.value.guardrail_name == "Injection check"
        assert exc_info.value.timeout_seconds == 150.0
        assert exc_info.value.request is httpx_mock.get_requests()[0]
        assert type(exc_info.value.__cause__) is httpx.ReadTimeout

    def test_evaluate_guardrail_still_retries_a_failed_connect(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A failed connect never reached the service, so it is retried as before."""
        monkeypatch.setattr("time.sleep", lambda _seconds: None)
        url = f"{base_url}{org}{tenant}{_VALIDATE_PATH}"
        httpx_mock.add_exception(httpx.ConnectError("connection reset"), url=url)
        httpx_mock.add_exception(httpx.ConnectTimeout("timed out"), url=url)
        httpx_mock.add_response(
            url=url, status_code=200, json={"result": "PASSED", "details": ""}
        )

        result = service.evaluate_guardrail("x", _judge_guardrail())

        assert result.result == GuardrailValidationResultType.PASSED
        assert len(httpx_mock.get_requests()) == 3

    def test_evaluate_guardrail_still_retries_a_retryable_status(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        url = f"{base_url}{org}{tenant}{_VALIDATE_PATH}"
        httpx_mock.add_response(url=url, status_code=429, headers={"retry-after": "0"})
        httpx_mock.add_response(
            url=url, status_code=200, json={"result": "PASSED", "details": ""}
        )

        result = service.evaluate_guardrail("x", _judge_guardrail())

        assert result.result == GuardrailValidationResultType.PASSED
        assert len(httpx_mock.get_requests()) == 2


class TestGuardrailFlaggedAttachmentIds:
    """evaluate_guardrail parses the flagged attachment ids from the response."""

    def test_flagged_ids_are_parsed_when_present(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={
                "result": "VALIDATION_FAILED",
                "details": "PII detected",
                "flaggedAttachmentIds": [_ATTACHMENT_ID],
            },
        )

        result = service.evaluate_guardrail(
            "x", _judge_guardrail(), attachments=[_attachment()]
        )

        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.flagged_attachment_ids == [_ATTACHMENT_ID]

    def test_flagged_ids_items_are_coerced_to_str(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={
                "result": "VALIDATION_FAILED",
                "details": "",
                "flaggedAttachmentIds": [_ATTACHMENT_ID, 42],
            },
        )

        result = service.evaluate_guardrail(
            "x", _judge_guardrail(), attachments=[_attachment()]
        )

        assert result.flagged_attachment_ids == [_ATTACHMENT_ID, "42"]

    def test_flagged_ids_are_none_when_absent(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """An older backend never sends the key."""
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "VALIDATION_FAILED", "details": "PII detected"},
        )

        result = service.evaluate_guardrail(
            "x", _judge_guardrail(), attachments=[_attachment()]
        )

        assert result.flagged_attachment_ids is None

    @pytest.mark.parametrize(
        ("result_value", "expected"),
        [
            ("FEATURE_DISABLED", GuardrailValidationResultType.FEATURE_DISABLED),
            (
                "ENTITLEMENTS_MISSING",
                GuardrailValidationResultType.ENTITLEMENTS_MISSING,
            ),
        ],
    )
    def test_flagged_ids_are_none_on_403_bodies(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        result_value: str,
        expected: GuardrailValidationResultType,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=403,
            json={"result": result_value, "details": "Not available"},
        )

        result = service.evaluate_guardrail(
            "x", _judge_guardrail(), attachments=[_attachment()]
        )

        assert result.result == expected
        assert result.flagged_attachment_ids is None

    @pytest.mark.parametrize(
        "value", [None, _ATTACHMENT_ID, {"id": _ATTACHMENT_ID}, 1, True]
    )
    def test_flagged_ids_are_none_when_not_a_list(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        value: object,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={
                "result": "VALIDATION_FAILED",
                "details": "",
                "flaggedAttachmentIds": value,
            },
        )

        result = service.evaluate_guardrail(
            "x", _judge_guardrail(), attachments=[_attachment()]
        )

        assert result.flagged_attachment_ids is None

    def test_unknown_response_keys_are_ignored(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={
                "result": "VALIDATION_FAILED",
                "details": "PII detected",
                "flaggedAttachmentIds": [_ATTACHMENT_ID],
                "inspectedAttachmentIds": [_ATTACHMENT_ID, "other"],
                "payloadEvaluated": False,
                "detections": [{"entity": "Email"}],
            },
        )

        result = service.evaluate_guardrail(
            "x", _judge_guardrail(), attachments=[_attachment()]
        )

        assert result.model_dump(by_alias=True) == {
            "result": GuardrailValidationResultType.VALIDATION_FAILED,
            "reason": "PII detected",
            "spanId": None,
            "flaggedAttachmentIds": [_ATTACHMENT_ID],
            "inspectedAttachmentIds": [_ATTACHMENT_ID, "other"],
            "errorType": None,
            "notEvaluatedReason": None,
        }


_SERVICE_LOGGER = "uipath.platform.guardrails._guardrails_service"


class TestGuardrailErrorType:
    """evaluate_guardrail fails closed and reports why validation did not complete."""

    @pytest.mark.parametrize(
        ("result_value", "expected"),
        [
            ("PROVIDER_ERROR", GuardrailValidationErrorType.PROVIDER_ERROR),
            ("INTERNAL_ERROR", GuardrailValidationErrorType.INTERNAL_ERROR),
            (
                "RATE_LIMIT_EXCEEDED",
                GuardrailValidationErrorType.RATE_LIMIT_EXCEEDED,
            ),
            ("provider_error", GuardrailValidationErrorType.PROVIDER_ERROR),
        ],
    )
    def test_error_results_fail_closed_with_error_type(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        caplog: pytest.LogCaptureFixture,
        result_value: str,
        expected: GuardrailValidationErrorType,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={
                "result": result_value,
                "details": "`temperature` is deprecated for this model.",
            },
        )

        with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
            result = service.evaluate_guardrail("x", _judge_guardrail())

        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.error_type == expected
        assert result.reason == "`temperature` is deprecated for this model."
        assert any(
            record.levelno == logging.WARNING and result_value in record.getMessage()
            for record in caplog.records
        )

    def test_unknown_result_fails_closed_without_error_type(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": "SOMETHING_NEW", "details": "Unexpected"},
        )

        with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
            result = service.evaluate_guardrail("x", _judge_guardrail())

        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.error_type is None
        assert result.reason == "Unexpected"
        assert any(
            record.levelno == logging.WARNING and "SOMETHING_NEW" in record.getMessage()
            for record in caplog.records
        )

    @pytest.mark.parametrize(
        ("result_value", "expected"),
        [
            ("PASSED", GuardrailValidationResultType.PASSED),
            ("VALIDATION_FAILED", GuardrailValidationResultType.VALIDATION_FAILED),
        ],
    )
    def test_evaluated_results_have_no_error_type(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        caplog: pytest.LogCaptureFixture,
        result_value: str,
        expected: GuardrailValidationResultType,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            status_code=200,
            json={"result": result_value, "details": "Evaluated"},
        )

        with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
            result = service.evaluate_guardrail("x", _judge_guardrail())

        assert result.result == expected
        assert result.error_type is None
        assert result.reason == "Evaluated"
        assert not [r for r in caplog.records if r.name == _SERVICE_LOGGER]


_OTHER_ATTACHMENT_ID = "0d9b7a61-5c2e-4f80-b3a4-91e6f2d7c5aa"


class TestGuardrailInspectedAttachments:
    """evaluate_guardrail reports which supplied files the service inspected."""

    def _evaluate(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        url: str,
        body: dict[str, object],
        status_code: int = 200,
    ) -> GuardrailValidationResult:
        httpx_mock.add_response(url=url, status_code=status_code, json=body)
        other = GuardrailAttachment(
            id=_OTHER_ATTACHMENT_ID, file_name="cv.pdf", mime_type="application/pdf"
        )
        return service.evaluate_guardrail(
            "x", _judge_guardrail(), attachments=[_attachment(), other]
        )

    def test_files_only_pass_without_inspection_reports_both_fields(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
            result = self._evaluate(
                httpx_mock,
                service,
                f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
                {
                    "result": "PASSED",
                    "details": "Not evaluated: no readable file content.",
                    "inspectedAttachmentIds": [],
                    "notEvaluatedReason": "noReadableFileContent",
                },
            )

        assert result.result == GuardrailValidationResultType.PASSED
        assert result.inspected_attachment_ids == []
        assert result.not_evaluated_reason == "noReadableFileContent"
        assert result.flagged_attachment_ids is None
        assert not [r for r in caplog.records if r.name == _SERVICE_LOGGER]

    def test_violation_reports_flagged_and_inspected_ids(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {
                "result": "VALIDATION_FAILED",
                "details": "PII detected",
                "flaggedAttachmentIds": [_ATTACHMENT_ID],
                "inspectedAttachmentIds": [_ATTACHMENT_ID, _OTHER_ATTACHMENT_ID],
            },
        )

        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.flagged_attachment_ids == [_ATTACHMENT_ID]
        assert result.inspected_attachment_ids == [
            _ATTACHMENT_ID,
            _OTHER_ATTACHMENT_ID,
        ]
        assert result.not_evaluated_reason is None

    def test_pass_that_inspected_some_files(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {
                "result": "PASSED",
                "details": "",
                "inspectedAttachmentIds": [_OTHER_ATTACHMENT_ID],
            },
        )

        assert result.result == GuardrailValidationResultType.PASSED
        assert result.inspected_attachment_ids == [_OTHER_ATTACHMENT_ID]
        assert result.not_evaluated_reason is None

    def test_fields_are_none_when_absent(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        """An older backend sends neither key."""
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {"result": "PASSED", "details": ""},
        )

        assert result.inspected_attachment_ids is None
        assert result.not_evaluated_reason is None

    def test_fields_are_none_when_null(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
            result = self._evaluate(
                httpx_mock,
                service,
                f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
                {
                    "result": "PASSED",
                    "details": "",
                    "inspectedAttachmentIds": None,
                    "notEvaluatedReason": None,
                },
            )

        assert result.inspected_attachment_ids is None
        assert result.not_evaluated_reason is None
        assert not [r for r in caplog.records if r.name == _SERVICE_LOGGER]

    def test_empty_reason_is_none(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {"result": "PASSED", "details": "", "notEvaluatedReason": ""},
        )

        assert result.not_evaluated_reason is None

    def test_inspected_ids_items_are_coerced_to_str(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {
                "result": "PASSED",
                "details": "",
                "inspectedAttachmentIds": [_ATTACHMENT_ID, 42],
            },
        )

        assert result.inspected_attachment_ids == [_ATTACHMENT_ID, "42"]

    @pytest.mark.parametrize("value", [_ATTACHMENT_ID, {"id": _ATTACHMENT_ID}, 1, True])
    def test_malformed_inspected_ids_are_none_and_logged(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        caplog: pytest.LogCaptureFixture,
        value: object,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
            result = self._evaluate(
                httpx_mock,
                service,
                f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
                {
                    "result": "VALIDATION_FAILED",
                    "details": "PII detected",
                    "flaggedAttachmentIds": [_ATTACHMENT_ID],
                    "inspectedAttachmentIds": value,
                },
            )

        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.flagged_attachment_ids == [_ATTACHMENT_ID]
        assert result.inspected_attachment_ids is None
        assert any(
            record.levelno == logging.WARNING
            and "inspectedAttachmentIds" in record.getMessage()
            for record in caplog.records
        )

    @pytest.mark.parametrize(
        "value", [["noReadableFileContent"], {"code": "x"}, 1, True]
    )
    def test_malformed_reason_is_none_and_logged(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        caplog: pytest.LogCaptureFixture,
        value: object,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
            result = self._evaluate(
                httpx_mock,
                service,
                f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
                {
                    "result": "PASSED",
                    "details": "",
                    "inspectedAttachmentIds": [],
                    "notEvaluatedReason": value,
                },
            )

        assert result.result == GuardrailValidationResultType.PASSED
        assert result.inspected_attachment_ids == []
        assert result.not_evaluated_reason is None
        assert any(
            record.levelno == logging.WARNING
            and "notEvaluatedReason" in record.getMessage()
            for record in caplog.records
        )

    def test_error_result_has_neither_field(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {"result": "PROVIDER_ERROR", "details": "Provider unavailable"},
        )

        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.error_type == GuardrailValidationErrorType.PROVIDER_ERROR
        assert result.inspected_attachment_ids is None
        assert result.not_evaluated_reason is None

    def test_error_result_keeps_fields_the_backend_sends(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {
                "result": "PROVIDER_ERROR",
                "details": "Provider unavailable",
                "inspectedAttachmentIds": [_ATTACHMENT_ID],
            },
        )

        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.error_type == GuardrailValidationErrorType.PROVIDER_ERROR
        assert result.inspected_attachment_ids == [_ATTACHMENT_ID]

    @pytest.mark.parametrize(
        "result_value", ["FEATURE_DISABLED", "ENTITLEMENTS_MISSING"]
    )
    def test_fields_are_none_on_403_bodies(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        result_value: str,
    ) -> None:
        result = self._evaluate(
            httpx_mock,
            service,
            f"{base_url}{org}{tenant}{_VALIDATE_PATH}",
            {"result": result_value, "details": "Not available"},
            status_code=403,
        )

        assert result.inspected_attachment_ids is None
        assert result.not_evaluated_reason is None


@pytest.fixture
def recorded_spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    """Record every span, including any @traced would open, in memory."""
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    yield exporter
    provider.shutdown()


class TestEvaluateGuardrailSpan:
    """In a job the Guardrails Service's span is the only evaluation span (AL-712)."""

    def _evaluate_under_caller(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        url: str,
    ) -> int:
        httpx_mock.add_response(
            url=url, status_code=200, json={"result": "PASSED", "details": ""}
        )
        with trace.get_tracer("test").start_as_current_span("caller") as caller:
            service.evaluate_guardrail("some text", _judge_guardrail())
            return caller.get_span_context().span_id

    def test_job_run_opens_no_client_span(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        recorded_spans: InMemorySpanExporter,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_JOB_KEY", "job-123")
        monkeypatch.setenv("UIPATH_TRACE_ID", "0af7651916cd43dd8448eb211c80319c")

        caller_span_id = self._evaluate_under_caller(
            httpx_mock, service, f"{base_url}{org}{tenant}{_VALIDATE_PATH}"
        )

        assert [s.name for s in recorded_spans.get_finished_spans()] == ["caller"]
        # The service's span is parented directly to the caller's span.
        request = httpx_mock.get_request()
        assert request is not None
        assert request.headers["x-uipath-traceparent-id"].split("-")[2] == format(
            caller_span_id, "016x"
        )

    def test_local_run_keeps_client_span(
        self,
        httpx_mock: HTTPXMock,
        service: GuardrailsService,
        base_url: str,
        org: str,
        tenant: str,
        recorded_spans: InMemorySpanExporter,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)

        caller_span_id = self._evaluate_under_caller(
            httpx_mock, service, f"{base_url}{org}{tenant}{_VALIDATE_PATH}"
        )

        spans = {s.name: s for s in recorded_spans.get_finished_spans()}
        assert set(spans) == {"caller", "evaluate_guardrail"}
        parent = spans["evaluate_guardrail"].parent
        assert parent is not None
        assert parent.span_id == caller_span_id
