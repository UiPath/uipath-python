import json
from pathlib import Path
from typing import Any, Callable
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPath, UiPathApiConfig, UiPathExecutionContext
from uipath.platform.documents import (
    ActionPriority,
    ClassificationResult,
    DocumentsService,
    DocumentsServiceV2,
    ExtractionResponse,
    ProjectType,
    ValidateClassificationAction,
    ValidateExtractionAction,
)
from uipath.platform.errors import (
    OperationFailedException,
    OperationNotCompleteException,
)


# Every test runs against both DU Framework API versions.
@pytest.fixture(params=[DocumentsService, DocumentsServiceV2], ids=["v1.1", "v2"])
def service(
    request: pytest.FixtureRequest,
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
):
    return request.param(
        config=config,
        execution_context=execution_context,
        polling_interval=0.001,  # 1ms for fast tests
        polling_timeout=10,  # 10 seconds for tests
    )


def api_version(service: DocumentsService | DocumentsServiceV2) -> str:
    return "2.0" if isinstance(service, DocumentsServiceV2) else "1.1"


def tag_route(service: DocumentsService | DocumentsServiceV2, tag: str) -> str:
    # v2 moved tag-scoped routes under a literal `tags` segment.
    return f"tags/{tag}" if isinstance(service, DocumentsServiceV2) else tag


def allow_document_type_change(
    service: DocumentsService | DocumentsServiceV2,
) -> dict[str, Any]:
    # v2 moved this setting into the validation configuration.
    if isinstance(service, DocumentsServiceV2):
        return {"configuration": {"allowChangeOfDocumentType": True}}
    return {"allowChangeOfDocumentType": True}


def not_complete(status: str = "Running") -> OperationNotCompleteException:
    return OperationNotCompleteException(operation_id="op", status=status)


def failed(status: str = "Failed") -> OperationFailedException:
    return OperationFailedException(
        operation_id="op", status=status, error="Dummy error"
    )


async def wait_for_outcomes(
    service: DocumentsService | DocumentsServiceV2,
    mode: str,
    outcomes: list[Any],
) -> Any:
    """Waits through `_wait_until_complete`, or its async twin, on `outcomes` in turn.

    A check raises its outcome if it is an exception, and returns it otherwise.
    """

    def retrieve() -> Any:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def retrieve_async() -> Any:
        return retrieve()

    if mode == "async":
        return await service._wait_until_complete_async(retrieve_async)
    return service._wait_until_complete(retrieve)


@pytest.fixture
def ixp_extraction_response(documents_tests_data_path: Path) -> dict:  # type: ignore
    with open(documents_tests_data_path / "ixp_extraction_response.json", "r") as f:
        return json.load(f)


@pytest.fixture
def modern_extraction_response(documents_tests_data_path: Path) -> dict:  # type: ignore
    with open(documents_tests_data_path / "modern_extraction_response.json", "r") as f:
        return json.load(f)


@pytest.fixture
def extraction_validation_action_response_completed(
    documents_tests_data_path: Path,
) -> dict:  # type: ignore
    with open(
        documents_tests_data_path
        / "extraction_validation_action_response_completed.json",
        "r",
    ) as f:
        return json.load(f)


class TestDocumentsService:
    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.parametrize(
        "tag,version,project_name,project_type,file,file_path,error",
        [
            (
                "Production",
                None,
                "TestProject",
                ProjectType.MODERN,
                None,
                None,
                "Exactly one of `file, file_path` must be provided",
            ),
            (
                "Production",
                4,
                "TestProject",
                ProjectType.MODERN,
                b"something",
                None,
                "Exactly one of `tag, version` must be provided",
            ),
            (
                "Production",
                None,
                "TestProject",
                ProjectType.MODERN,
                b"something",
                "something",
                "Exactly one of `file, file_path` must be provided",
            ),
            (
                "Production",
                None,
                None,
                ProjectType.PRETRAINED,
                b"something",
                None,
                "`tag` must not be provided",
            ),
            (
                None,
                None,
                "TestProject",
                ProjectType.PRETRAINED,
                b"something",
                None,
                "`project_name` must not be provided",
            ),
            (
                None,
                None,
                None,
                ProjectType.PRETRAINED,
                b"something",
                "pathto/file.pdf",
                "Exactly one of `file, file_path` must be provided",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_classify_with_invalid_parameters(
        self,
        service: DocumentsService,
        mode: str,
        tag,
        version,
        project_name,
        project_type,
        file,
        file_path,
        error,
    ):
        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match=error,
        ):
            if mode == "async":
                await service.classify_async(
                    tag=tag,
                    version=version,
                    project_name=project_name,
                    project_type=project_type,
                    file=file,
                    file_path=file_path,
                )
            else:
                service.classify(
                    tag=tag,
                    version=version,
                    project_name=project_name,
                    project_type=project_type,
                    file=file,
                    file_path=file_path,
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_with_classification_result_predefined(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
        classification_response: dict,  # type: ignore
        modern_extraction_response: dict,  # type: ignore
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        document_id = str(uuid4())
        document_type_id = "receipts"
        operation_id = str(uuid4())
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.PRETRAINED.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = (
            "ml-classification"
        )
        classification_response["classificationResults"][0]["Tag"] = None
        classification_response["classificationResults"][0]["DocumentId"] = document_id
        classification_response["classificationResults"][0]["DocumentTypeId"] = (
            document_type_id
        )
        classification_result = ClassificationResult.model_validate(
            classification_response["classificationResults"][0]
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": modern_extraction_response},
        )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                classification_result=classification_result
            )
        else:
            response = service.extract(classification_result=classification_result)

        # ASSERT
        modern_extraction_response["projectId"] = project_id
        modern_extraction_response["projectType"] = ProjectType.PRETRAINED
        modern_extraction_response["extractorId"] = document_type_id
        modern_extraction_response["tag"] = None
        modern_extraction_response["documentTypeId"] = document_type_id
        modern_extraction_response["apiVersion"] = api_version(service)
        assert response.model_dump() == modern_extraction_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_with_classification_result_modern_with_version(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
        classification_response: dict,  # type: ignore
        modern_extraction_response: dict,  # type: ignore
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        document_type_id = str(uuid4())
        classifier_id = "classifier_2"
        version = 2
        extractor_id = "extractor_2"
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.MODERN.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = (
            classifier_id
        )
        classification_response["classificationResults"][0]["Tag"] = None
        classification_response["classificationResults"][0]["DocumentId"] = document_id
        classification_response["classificationResults"][0]["DocumentTypeId"] = (
            document_type_id
        )
        classification_result = ClassificationResult.model_validate(
            classification_response["classificationResults"][0]
        )

        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/{classifier_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "id": classifier_id,
                "projectVersion": version,
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "extractors": [
                    {
                        "id": str(uuid4()),
                        "projectVersion": 1,
                        "documentTypeId": str(uuid4()),
                    },
                    {
                        "id": extractor_id,
                        "projectVersion": version,
                        "documentTypeId": document_type_id,
                    },
                    {
                        "id": str(uuid4()),
                        "projectVersion": 3,
                        "documentTypeId": str(uuid4()),
                    },
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        statuses = ["NotStarted", "Running", "Succeeded"]
        for status in statuses:
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/extraction/result/{operation_id}?api-version={api_version(service)}",
                status_code=200,
                match_headers={
                    "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
                },
                json={"status": status, "result": modern_extraction_response},
            )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                classification_result=classification_result
            )
        else:
            response = service.extract(classification_result=classification_result)

        # ASSERT
        modern_extraction_response["projectId"] = project_id
        modern_extraction_response["projectType"] = ProjectType.MODERN
        modern_extraction_response["extractorId"] = extractor_id
        modern_extraction_response["tag"] = None
        modern_extraction_response["documentTypeId"] = document_type_id
        modern_extraction_response["apiVersion"] = api_version(service)
        assert response.model_dump() == modern_extraction_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_with_classification_result_modern_with_tag(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
        classification_response: dict,  # type: ignore
        modern_extraction_response: dict,  # type: ignore
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        document_type_id = str(uuid4())
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.MODERN.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = None
        classification_response["classificationResults"][0]["Tag"] = "Production"
        classification_response["classificationResults"][0]["DocumentId"] = document_id
        classification_response["classificationResults"][0]["DocumentTypeId"] = (
            document_type_id
        )
        classification_result = ClassificationResult.model_validate(
            classification_response["classificationResults"][0]
        )

        operation_id = str(uuid4())
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'Production')}/document-types/{document_type_id}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'Production')}/document-types/{document_type_id}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": modern_extraction_response},
        )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                classification_result=classification_result
            )
        else:
            response = service.extract(classification_result=classification_result)

        # ASSERT
        modern_extraction_response["projectId"] = project_id
        modern_extraction_response["projectType"] = ProjectType.MODERN
        modern_extraction_response["extractorId"] = None
        modern_extraction_response["tag"] = "Production"
        modern_extraction_response["documentTypeId"] = document_type_id
        modern_extraction_response["apiVersion"] = api_version(service)
        assert response.model_dump() == modern_extraction_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_classify_predefined(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
        classification_response: dict,  # type: ignore
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        document_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        operation_id = str(uuid4())
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/ml-classification/classification/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/ml-classification/classification/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": classification_response},
        )

        # ACT
        if mode == "async":
            response = await service.classify_async(
                project_type=ProjectType.PRETRAINED,
                file=b"test content",
            )
        else:
            response = service.classify(
                project_type=ProjectType.PRETRAINED,
                file=b"test content",
            )

        # ASSERT
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.PRETRAINED.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = (
            "ml-classification"
        )
        classification_response["classificationResults"][0]["Tag"] = None
        assert (
            response[0].model_dump()
            == classification_response["classificationResults"][0]
        )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_classify_with_version_classifier_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        version = 5

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=Modern",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProject"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "classifiers": [
                    {"id": "classifier_1", "projectVersion": 1},
                    {"id": "classifier_2", "projectVersion": 2},
                    {"id": "classifier_3", "projectVersion": 3},
                ]
            },
        )

        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match=f"Classifier for version '{version}' not found.",
        ):
            if mode == "async":
                await service.classify_async(
                    version=version,
                    project_name="TestProject",
                    project_type=ProjectType.MODERN,
                    file=b"test content",
                )
            else:
                service.classify(
                    version=version,
                    project_name="TestProject",
                    project_type=ProjectType.MODERN,
                    file=b"test content",
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_classify_modern_with_version(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
        classification_response: dict,  # type: ignore
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        operation_id = str(uuid4())
        version = 2
        classifier_id = "classifier_2"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=Modern",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProject"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "classifiers": [
                    {"id": "classifier_1", "projectVersion": 1},
                    {"id": classifier_id, "projectVersion": version},
                    {"id": "classifier_3", "projectVersion": 3},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/{classifier_id}/classification/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/{classifier_id}/classification/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": classification_response},
        )

        # ACT
        if mode == "async":
            response = await service.classify_async(
                version=version,
                project_name="TestProject",
                project_type=ProjectType.MODERN,
                file=b"test content",
            )
        else:
            response = service.classify(
                version=version,
                project_name="TestProject",
                project_type=ProjectType.MODERN,
                file=b"test content",
            )

        # ASSERT
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.MODERN.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = (
            classifier_id
        )
        classification_response["classificationResults"][0]["Tag"] = None
        assert (
            response[0].model_dump()
            == classification_response["classificationResults"][0]
        )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_classify_modern_with_tag(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
        classification_response: dict,  # type: ignore
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=Modern",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProject"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/tags?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "tags": [
                    {"name": "Production"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        operation_id = str(uuid4())
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'Production')}/classification/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'Production')}/classification/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": classification_response},
        )

        # ACT
        if mode == "async":
            response = await service.classify_async(
                tag="Production",
                project_name="TestProject",
                project_type=ProjectType.MODERN,
                file=b"test content",
            )
        else:
            response = service.classify(
                tag="Production",
                project_name="TestProject",
                project_type=ProjectType.MODERN,
                file=b"test content",
            )

        # ASSERT
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.MODERN.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = None
        classification_response["classificationResults"][0]["Tag"] = "Production"
        assert (
            response[0].model_dump()
            == classification_response["classificationResults"][0]
        )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tag,version,project_name,file,file_path,classification_result,project_type,document_type_name, error",
        [
            (
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                "`classification_result` must be provided",
            ),
            (
                "live",
                None,
                "TestProject",
                None,
                None,
                None,
                None,
                None,
                "`classification_result` must be provided",
            ),
            (
                "live",
                None,
                "TestProject",
                None,
                None,
                None,
                ProjectType.IXP,
                None,
                "`classification_result` must be provided",
            ),
            (
                "live",
                None,
                "TestProject",
                b"something",
                None,
                None,
                ProjectType.MODERN,
                None,
                "`document_type_name` must be provided",
            ),
            (
                "live",
                None,
                "TestProject",
                b"something",
                None,
                "dummy classification result",
                ProjectType.MODERN,
                "dummy doctype",
                "`classification_result` must not be provided",
            ),
            (
                None,
                None,
                "TestProject",
                b"something",
                None,
                None,
                ProjectType.MODERN,
                "dummy doctype",
                "Exactly one of `version, tag` must be provided",
            ),
            (
                "live",
                None,
                "TestProject",
                b"something",
                "path/to/file.pdf",
                None,
                ProjectType.MODERN,
                "dummy doctype",
                "Exactly one of `file, file_path` must be provided",
            ),
            (
                "live",
                4,
                "TestProject",
                b"something",
                None,
                None,
                ProjectType.MODERN,
                "dummy doctype",
                "Exactly one of `version, tag` must be provided",
            ),
            (
                "live",
                None,
                None,
                b"something",
                None,
                None,
                ProjectType.PRETRAINED,
                "dummy doctype",
                "`tag` must not be provided",
            ),
        ],
    )
    async def test_extract_with_invalid_parameters(
        self,
        service: DocumentsService,
        mode: str,
        tag,
        version,
        project_name,
        file,
        file_path,
        classification_result,
        project_type,
        document_type_name,
        error,
    ):
        # ACT & ASSERT
        with pytest.raises(ValueError, match=error):
            if mode == "async":
                await service.extract_async(
                    tag=tag,
                    version=version,
                    project_name=project_name,
                    project_type=project_type,
                    file=file,
                    file_path=file_path,
                    classification_result=classification_result,
                    document_type_name=document_type_name,
                )
            else:
                service.extract(
                    tag=tag,
                    version=version,
                    project_name=project_name,
                    project_type=project_type,
                    file=file,
                    file_path=file_path,
                    classification_result=classification_result,
                    document_type_name=document_type_name,
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_ixp_with_version(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        ixp_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        project_id = str(uuid4())
        document_id = str(uuid4())
        operation_id = str(uuid4())
        extractor_id = "ixp_3"
        version = 3

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=IXP",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProjectIXP"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "extractors": [
                    {
                        "id": extractor_id,
                        "projectVersion": version,
                        "documentTypeId": str(UUID(int=0)),
                    },
                    {
                        "id": "ixp_2",
                        "projectVersion": 2,
                        "documentTypeId": str(UUID(int=0)),
                    },
                    {
                        "id": "ixp_1",
                        "projectVersion": 1,
                        "documentTypeId": str(UUID(int=0)),
                    },
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": ixp_extraction_response},
        )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                project_name="TestProjectIXP",
                project_type=ProjectType.IXP,
                version=version,
                file=b"test content",
            )
        else:
            response = service.extract(
                project_name="TestProjectIXP",
                project_type=ProjectType.IXP,
                version=version,
                file=b"test content",
            )

        # ASSERT
        expected_response = ixp_extraction_response
        expected_response["projectId"] = project_id
        expected_response["projectType"] = ProjectType.IXP.value
        expected_response["extractorId"] = extractor_id
        expected_response["tag"] = None
        expected_response["documentTypeId"] = str(UUID(int=0))
        expected_response["apiVersion"] = api_version(service)
        assert response.model_dump() == expected_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_ixp_with_tag(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        ixp_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=IXP",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProjectIXP"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/tags?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "tags": [
                    {"name": "draft"},
                    {"name": "live"},
                    {"name": "production"},
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'live')}/document-types/{UUID(int=0)}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'live')}/document-types/{UUID(int=0)}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "NotStarted", "result": ixp_extraction_response},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'live')}/document-types/{UUID(int=0)}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Running", "result": ixp_extraction_response},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'live')}/document-types/{UUID(int=0)}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": ixp_extraction_response},
        )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                project_name="TestProjectIXP",
                project_type=ProjectType.IXP,
                tag="live",
                file=b"test content",
            )
        else:
            response = service.extract(
                project_name="TestProjectIXP",
                project_type=ProjectType.IXP,
                tag="live",
                file=b"test content",
            )

        # ASSERT
        expected_response = ixp_extraction_response
        expected_response["projectId"] = project_id
        expected_response["projectType"] = ProjectType.IXP.value
        expected_response["extractorId"] = None
        expected_response["tag"] = "live"
        expected_response["documentTypeId"] = str(UUID(int=0))
        expected_response["apiVersion"] = api_version(service)
        assert response.model_dump() == expected_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_predefined(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        modern_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        document_id = str(uuid4())
        document_type_id = "receipts"
        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/document-types?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "documentTypes": [
                    {"id": str(uuid4()), "name": "Receipt"},
                    {"id": document_type_id, "name": "Invoice"},
                    {"id": str(uuid4()), "name": "Contract"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        statuses = ["NotStarted", "Running", "Succeeded"]
        for status in statuses:
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/extraction/result/{operation_id}?api-version={api_version(service)}",
                status_code=200,
                match_headers={
                    "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
                },
                json={"status": status, "result": modern_extraction_response},
            )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                project_type=ProjectType.PRETRAINED,
                file=b"test content",
                document_type_name="Invoice",
            )
        else:
            response = service.extract(
                project_type=ProjectType.PRETRAINED,
                file=b"test content",
                document_type_name="Invoice",
            )

        # ASSERT
        expected_response = modern_extraction_response
        expected_response["projectId"] = project_id
        expected_response["projectType"] = ProjectType.PRETRAINED.value
        expected_response["extractorId"] = document_type_id
        expected_response["tag"] = None
        expected_response["documentTypeId"] = document_type_id
        expected_response["apiVersion"] = api_version(service)
        assert response.model_dump() == expected_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_modern_with_version_extractor_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        version = 5
        document_type_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=Modern",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProjectModern"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/document-types?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "documentTypes": [
                    {"id": str(uuid4()), "name": "Receipt"},
                    {"id": document_type_id, "name": "Invoice"},
                    {"id": str(uuid4()), "name": "Contract"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "extractors": [
                    {
                        "id": str(uuid4()),
                        "projectVersion": 1,
                        "documentTypeId": str(uuid4()),
                    },
                    {
                        "id": str(uuid4()),
                        "projectVersion": 2,
                        "documentTypeId": str(uuid4()),
                    },
                    {
                        "id": str(uuid4()),
                        "projectVersion": 3,
                        "documentTypeId": str(uuid4()),
                    },
                ]
            },
        )

        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match=f"Extractor for version '{version}' and document type id '{document_type_id}' not found.",
        ):
            if mode == "async":
                await service.extract_async(
                    project_name="TestProjectModern",
                    version=version,
                    file=b"test content",
                    project_type=ProjectType.MODERN,
                    document_type_name="Invoice",
                )
            else:
                service.extract(
                    project_name="TestProjectModern",
                    version=version,
                    file=b"test content",
                    project_type=ProjectType.MODERN,
                    document_type_name="Invoice",
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_modern_with_version(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        modern_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_type_id = str(uuid4())
        document_id = str(uuid4())
        operation_id = str(uuid4())
        extractor_id = str(uuid4())
        version = 2

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=Modern",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProjectModern"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/document-types?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "documentTypes": [
                    {"id": str(uuid4()), "name": "Receipt"},
                    {"id": document_type_id, "name": "Invoice"},
                    {"id": str(uuid4()), "name": "Contract"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "extractors": [
                    {
                        "id": str(uuid4()),
                        "projectVersion": 1,
                        "documentTypeId": str(uuid4()),
                    },
                    {
                        "id": extractor_id,
                        "projectVersion": version,
                        "documentTypeId": document_type_id,
                    },
                    {
                        "id": str(uuid4()),
                        "projectVersion": 3,
                        "documentTypeId": str(uuid4()),
                    },
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        statuses = ["NotStarted", "Running", "Succeeded"]
        for status in statuses:
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/extraction/result/{operation_id}?api-version={api_version(service)}",
                status_code=200,
                match_headers={
                    "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
                },
                json={"status": status, "result": modern_extraction_response},
            )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                project_name="TestProjectModern",
                version=version,
                file=b"test content",
                project_type=ProjectType.MODERN,
                document_type_name="Invoice",
            )
        else:
            response = service.extract(
                project_name="TestProjectModern",
                version=version,
                file=b"test content",
                project_type=ProjectType.MODERN,
                document_type_name="Invoice",
            )

        # ASSERT
        expected_response = modern_extraction_response
        expected_response["projectId"] = project_id
        expected_response["projectType"] = ProjectType.MODERN.value
        expected_response["extractorId"] = extractor_id
        expected_response["tag"] = None
        expected_response["documentTypeId"] = document_type_id
        expected_response["apiVersion"] = api_version(service)
        assert response.model_dump() == expected_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_modern_with_tag(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        modern_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_type_id = str(uuid4())
        document_id = str(uuid4())
        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=Modern",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProjectModern"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/tags?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "tags": [
                    {"name": "Development"},
                    {"name": "Staging"},
                    {"name": "Production"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/result/{document_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={"status": "Succeeded", "result": {}},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/document-types?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            json={
                "documentTypes": [
                    {"id": str(uuid4()), "name": "Receipt"},
                    {"id": document_type_id, "name": "Invoice"},
                    {"id": str(uuid4()), "name": "Contract"},
                ]
            },
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'Production')}/document-types/{document_type_id}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={
                "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
            },
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        statuses = ["NotStarted", "Running", "Succeeded"]
        for status in statuses:
            httpx_mock.add_response(
                url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'Production')}/document-types/{document_type_id}/extraction/result/{operation_id}?api-version={api_version(service)}",
                status_code=200,
                match_headers={
                    "X-UiPath-Internal-ConsumptionSourceType": "CodedAgents",
                },
                json={"status": status, "result": modern_extraction_response},
            )

        # ACT
        if mode == "async":
            response = await service.extract_async(
                project_name="TestProjectModern",
                tag="Production",
                file=b"test content",
                project_type=ProjectType.MODERN,
                document_type_name="Invoice",
            )
        else:
            response = service.extract(
                project_name="TestProjectModern",
                tag="Production",
                file=b"test content",
                project_type=ProjectType.MODERN,
                document_type_name="Invoice",
            )

        # ASSERT
        expected_response = modern_extraction_response
        expected_response["projectId"] = project_id
        expected_response["projectType"] = ProjectType.MODERN.value
        expected_response["extractorId"] = None
        expected_response["tag"] = "Production"
        expected_response["documentTypeId"] = document_type_id
        expected_response["apiVersion"] = api_version(service)
        assert response.model_dump() == expected_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_modern_without_document_type_name(
        self, service: DocumentsService, mode: str
    ):
        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match="`document_type_name` must be provided",
        ):
            if mode == "async":
                await service.extract_async(
                    project_name="TestProjectModern",
                    tag="Production",
                    file=b"test content",
                    project_type=ProjectType.MODERN,
                )
            else:
                service.extract(
                    project_name="TestProjectModern",
                    tag="Production",
                    file=b"test content",
                    project_type=ProjectType.MODERN,
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_get_document_type_id_not_found(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/dummy_project_id/document-types?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={
                "documentTypes": [
                    {"id": str(uuid4()), "name": "Receipt"},
                    {"id": str(uuid4()), "name": "Invoice"},
                    {"id": str(uuid4()), "name": "Contract"},
                ]
            },
        )

        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match="Document type 'NonExistentType' not found.",
        ):
            if mode == "async":
                await service._get_document_type_id_async(
                    project_id="dummy_project_id",
                    document_type_name="NonExistentType",
                    project_type=ProjectType.MODERN,
                    classification_result=None,
                )
            else:
                service._get_document_type_id(
                    project_id="dummy_project_id",
                    document_type_name="NonExistentType",
                    project_type=ProjectType.MODERN,
                    classification_result=None,
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_with_both_file_and_file_path_provided(
        self,
        service: DocumentsService,
        mode: str,
    ):
        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match="Exactly one of `file, file_path` must be provided",
        ):
            if mode == "async":
                await service.extract_async(
                    project_name="TestProject",
                    project_type=ProjectType.IXP,
                    tag="live",
                    file=b"test content",
                    file_path="path/to/file.pdf",
                )
            else:
                service.extract(
                    project_name="TestProject",
                    project_type=ProjectType.IXP,
                    tag="live",
                    file=b"test content",
                    file_path="path/to/file.pdf",
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_with_wrong_project_name(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=IXP",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": str(uuid4()), "name": "YetAnotherProject"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )

        # ACT & ASSERT
        with pytest.raises(ValueError, match="Project 'TestProject' not found."):
            if mode == "async":
                await service.extract_async(
                    project_name="TestProject",
                    project_type=ProjectType.IXP,
                    tag="live",
                    file=b"test content",
                )
            else:
                service.extract(
                    project_name="TestProject",
                    project_type=ProjectType.IXP,
                    tag="live",
                    file=b"test content",
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_extract_with_wrong_tag(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=IXP",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={
                "projects": [
                    {"id": str(uuid4()), "name": "OtherProject"},
                    {"id": project_id, "name": "TestProject"},
                    {"id": str(uuid4()), "name": "AnotherProject"},
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/tags?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"tags": [{"name": "staging"}]},
        )

        # ACT & ASSERT
        with pytest.raises(ValueError, match="Tag 'live' not found."):
            if mode == "async":
                await service.extract_async(
                    project_name="TestProject",
                    project_type=ProjectType.IXP,
                    tag="live",
                    file=b"test content",
                )
            else:
                service.extract(
                    project_name="TestProject",
                    project_type=ProjectType.IXP,
                    tag="live",
                    file=b"test content",
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_classification_action_pretrained(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        classification_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        operation_id = str(uuid4())
        tag = None
        action_title = "TestAction"
        action_priority = ActionPriority.LOW
        action_catalog = "TestCatalog"
        action_folder = "TestFolder"
        storage_bucket_name = "TestBucket"
        storage_bucket_directory_path = "Test/Directory/Path"

        classification_result = classification_response["classificationResults"][0]
        classification_result["ProjectId"] = project_id
        classification_result["ProjectType"] = ProjectType.PRETRAINED.value
        classification_result["ClassifierId"] = "ml-classification"
        classification_result["Tag"] = tag
        classification_result = ClassificationResult.model_validate(
            classification_result
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/ml-classification/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "actionTitle": action_title,
                "actionPriority": action_priority,
                "actionCatalog": action_catalog,
                "actionFolder": action_folder,
                "storageBucketName": storage_bucket_name,
                "storageBucketDirectoryPath": storage_bucket_directory_path,
                "classificationResults": [
                    classification_result.model_dump(),
                ],
                "documentId": classification_result.document_id,
            },
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/ml-classification/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.create_validate_classification_action_async(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                classification_results=[classification_result],
            )
        else:
            response = service.create_validate_classification_action(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                classification_results=[classification_result],
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.PRETRAINED.value
        create_validation_action_response["classifierId"] = "ml-classification"
        create_validation_action_response["tag"] = tag
        create_validation_action_response["operationId"] = operation_id
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_classification_action_modern_with_version(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        classification_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        classifier_id = str(uuid4())
        action_title = "TestAction"
        action_priority = ActionPriority.HIGH
        action_catalog = "TestCatalog"
        action_folder = "TestFolder"
        storage_bucket_name = "TestBucket"
        storage_bucket_directory_path = "Test/Directory/Path"

        classification_result = classification_response["classificationResults"][0]
        classification_result["ProjectId"] = project_id
        classification_result["ProjectType"] = ProjectType.MODERN.value
        classification_result["ClassifierId"] = classifier_id
        classification_result["Tag"] = None
        classification_result = ClassificationResult.model_validate(
            classification_result
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/{classifier_id}/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "actionTitle": action_title,
                "actionPriority": action_priority,
                "actionCatalog": action_catalog,
                "actionFolder": action_folder,
                "storageBucketName": storage_bucket_name,
                "storageBucketDirectoryPath": storage_bucket_directory_path,
                "classificationResults": [
                    classification_result.model_dump(),
                ],
                "documentId": classification_result.document_id,
            },
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/{classifier_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.create_validate_classification_action_async(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                classification_results=[classification_result],
            )
        else:
            response = service.create_validate_classification_action(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                classification_results=[classification_result],
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.MODERN.value
        create_validation_action_response["classifierId"] = classifier_id
        create_validation_action_response["tag"] = None
        create_validation_action_response["operationId"] = operation_id
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_classification_action_modern_with_tag(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        classification_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        tag = "Production"
        action_title = "TestAction"
        action_priority = ActionPriority.MEDIUM
        action_catalog = "TestCatalog"
        action_folder = "TestFolder"
        storage_bucket_name = "TestBucket"
        storage_bucket_directory_path = "Test/Directory/Path"

        classification_result = classification_response["classificationResults"][0]
        classification_result["ProjectId"] = project_id
        classification_result["ProjectType"] = ProjectType.MODERN.value
        classification_result["ClassifierId"] = None
        classification_result["Tag"] = tag
        classification_result = ClassificationResult.model_validate(
            classification_result
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/classifiers/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "actionTitle": action_title,
                "actionPriority": action_priority,
                "actionCatalog": action_catalog,
                "actionFolder": action_folder,
                "storageBucketName": storage_bucket_name,
                "storageBucketDirectoryPath": storage_bucket_directory_path,
                "classificationResults": [
                    classification_result.model_dump(),
                ],
                "documentId": classification_result.document_id,
            },
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/classifiers/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.create_validate_classification_action_async(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                classification_results=[classification_result],
            )
        else:
            response = service.create_validate_classification_action(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                classification_results=[classification_result],
            )
        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.MODERN.value
        create_validation_action_response["classifierId"] = None
        create_validation_action_response["tag"] = tag
        create_validation_action_response["operationId"] = operation_id
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_classification_action_with_empty_classification_results(
        self,
        service: DocumentsService,
        mode: str,
    ):
        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match="`classification_results` must not be empty",
        ):
            if mode == "async":
                await service.create_validate_classification_action_async(
                    action_title="TestAction",
                    action_priority=ActionPriority.MEDIUM,
                    action_catalog="TestCatalog",
                    action_folder="TestFolder",
                    storage_bucket_name="TestBucket",
                    storage_bucket_directory_path="Test/Directory/Path",
                    classification_results=[],
                )
            else:
                service.create_validate_classification_action(
                    action_title="TestAction",
                    action_priority=ActionPriority.MEDIUM,
                    action_catalog="TestCatalog",
                    action_folder="TestFolder",
                    storage_bucket_name="TestBucket",
                    storage_bucket_directory_path="Test/Directory/Path",
                    classification_results=[],
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_classification_action_with_optional_params_omitted(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        classification_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        operation_id = str(uuid4())
        classifier_id = "ml-classification"
        tag = None
        action_title = "TestAction"

        classification_result = classification_response["classificationResults"][0]
        classification_result["ProjectId"] = project_id
        classification_result["ProjectType"] = ProjectType.PRETRAINED.value
        classification_result["ClassifierId"] = classifier_id
        classification_result["Tag"] = tag
        classification_result = ClassificationResult.model_validate(
            classification_result
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/ml-classification/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "actionTitle": action_title,
                "actionPriority": None,
                "actionCatalog": None,
                "actionFolder": None,
                "storageBucketName": None,
                "storageBucketDirectoryPath": None,
                "classificationResults": [
                    classification_result.model_dump(),
                ],
                "documentId": classification_result.document_id,
            },
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/ml-classification/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.create_validate_classification_action_async(
                classification_results=[classification_result],
                action_title=action_title,
            )
        else:
            response = service.create_validate_classification_action(
                classification_results=[classification_result],
                action_title=action_title,
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.PRETRAINED.value
        create_validation_action_response["classifierId"] = classifier_id
        create_validation_action_response["tag"] = tag
        create_validation_action_response["operationId"] = operation_id
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_extraction_action_pretrained(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        modern_extraction_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        operation_id = str(uuid4())
        document_type_id = "invoices"
        tag = None
        action_title = "TestAction"
        action_priority = ActionPriority.MEDIUM
        action_catalog = "TestCatalog"
        action_folder = "TestFolder"
        storage_bucket_name = "TestBucket"
        storage_bucket_directory_path = "Test/Directory/Path"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "extractionResult": modern_extraction_response["extractionResult"],
                "documentId": modern_extraction_response["extractionResult"][
                    "DocumentId"
                ],
                "actionTitle": action_title,
                "actionPriority": action_priority,
                "actionCatalog": action_catalog,
                "actionFolder": action_folder,
                "storageBucketName": storage_bucket_name,
                **allow_document_type_change(service),
                "storageBucketDirectoryPath": storage_bucket_directory_path,
            },
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        modern_extraction_response["projectId"] = project_id
        modern_extraction_response["projectType"] = ProjectType.PRETRAINED.value
        modern_extraction_response["extractorId"] = document_type_id
        modern_extraction_response["tag"] = tag
        modern_extraction_response["documentTypeId"] = document_type_id

        # ACT
        if mode == "async":
            response = await service.create_validate_extraction_action_async(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    modern_extraction_response
                ),
            )
        else:
            response = service.create_validate_extraction_action(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    modern_extraction_response
                ),
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.PRETRAINED.value
        create_validation_action_response["extractorId"] = document_type_id
        create_validation_action_response["tag"] = tag
        create_validation_action_response["documentTypeId"] = document_type_id
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["validatedExtractionResults"] = None
        create_validation_action_response["dataProjection"] = None
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_extraction_action_ixp_with_version(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        ixp_extraction_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        document_type_id = str(UUID(int=0))
        extractor_id = "ixp-4"
        tag = None
        action_title = "TestAction"
        action_priority = ActionPriority.LOW
        action_catalog = "TestCatalog"
        action_folder = "TestFolder"
        storage_bucket_name = "TestBucket"
        storage_bucket_directory_path = "Test/Directory/Path"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "extractionResult": ixp_extraction_response["extractionResult"],
                "documentId": ixp_extraction_response["extractionResult"]["DocumentId"],
                "actionTitle": action_title,
                "actionPriority": action_priority,
                "actionCatalog": action_catalog,
                "actionFolder": action_folder,
                "storageBucketName": storage_bucket_name,
                **allow_document_type_change(service),
                "storageBucketDirectoryPath": storage_bucket_directory_path,
            },
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        ixp_extraction_response["projectId"] = project_id
        ixp_extraction_response["projectType"] = ProjectType.IXP.value
        ixp_extraction_response["extractorId"] = extractor_id
        ixp_extraction_response["tag"] = tag
        ixp_extraction_response["documentTypeId"] = document_type_id

        # ACT
        if mode == "async":
            response = await service.create_validate_extraction_action_async(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
            )
        else:
            response = service.create_validate_extraction_action(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.IXP.value
        create_validation_action_response["extractorId"] = extractor_id
        create_validation_action_response["tag"] = tag
        create_validation_action_response["documentTypeId"] = document_type_id
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["validatedExtractionResults"] = None
        create_validation_action_response["dataProjection"] = None
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_extraction_action_ixp_with_tag(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        ixp_extraction_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        document_type_id = str(UUID(int=0))
        tag = "live"
        action_title = "TestAction"
        action_priority = ActionPriority.HIGH
        action_catalog = "TestCatalog"
        action_folder = "TestFolder"
        storage_bucket_name = "TestBucket"
        storage_bucket_directory_path = "Test/Directory/Path"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "extractionResult": ixp_extraction_response["extractionResult"],
                "documentId": ixp_extraction_response["extractionResult"]["DocumentId"],
                "actionTitle": action_title,
                "actionPriority": action_priority,
                "actionCatalog": action_catalog,
                "actionFolder": action_folder,
                "storageBucketName": storage_bucket_name,
                **allow_document_type_change(service),
                "storageBucketDirectoryPath": storage_bucket_directory_path,
            },
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "NotStarted"},
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Running"},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        ixp_extraction_response["projectId"] = project_id
        ixp_extraction_response["projectType"] = ProjectType.IXP.value
        ixp_extraction_response["extractorId"] = None
        ixp_extraction_response["tag"] = tag
        ixp_extraction_response["documentTypeId"] = document_type_id

        # ACT
        if mode == "async":
            response = await service.create_validate_extraction_action_async(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
            )
        else:
            response = service.create_validate_extraction_action(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.IXP.value
        create_validation_action_response["extractorId"] = None
        create_validation_action_response["tag"] = tag
        create_validation_action_response["documentTypeId"] = document_type_id
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["validatedExtractionResults"] = None
        create_validation_action_response["dataProjection"] = None
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_create_validate_extraction_action_with_optional_params_omitted(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        modern_extraction_response: dict,  # type: ignore
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        operation_id = str(uuid4())
        document_type_id = "invoices"
        tag = None
        action_title = "TestAction"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "extractionResult": modern_extraction_response["extractionResult"],
                "documentId": modern_extraction_response["extractionResult"][
                    "DocumentId"
                ],
                "actionTitle": action_title,
                "actionPriority": None,
                "actionCatalog": None,
                "actionFolder": None,
                "storageBucketName": None,
                **allow_document_type_change(service),
                "storageBucketDirectoryPath": None,
            },
            json={"operationId": operation_id},
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        modern_extraction_response["projectId"] = project_id
        modern_extraction_response["projectType"] = ProjectType.PRETRAINED.value
        modern_extraction_response["extractorId"] = document_type_id
        modern_extraction_response["tag"] = tag
        modern_extraction_response["documentTypeId"] = document_type_id

        # ACT
        if mode == "async":
            response = await service.create_validate_extraction_action_async(
                extraction_response=ExtractionResponse.model_validate(
                    modern_extraction_response
                ),
                action_title=action_title,
            )
        else:
            response = service.create_validate_extraction_action(
                extraction_response=ExtractionResponse.model_validate(
                    modern_extraction_response
                ),
                action_title=action_title,
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.PRETRAINED.value
        create_validation_action_response["extractorId"] = document_type_id
        create_validation_action_response["tag"] = tag
        create_validation_action_response["documentTypeId"] = document_type_id
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["validatedExtractionResults"] = None
        create_validation_action_response["dataProjection"] = None
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_get_validate_classification_result_pretrained(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        service: DocumentsService,
        create_validation_action_response: dict,  # type: ignore
        classification_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        operation_id = str(uuid4())

        create_validation_action_response["actionStatus"] = "Completed"
        create_validation_action_response["validatedClassificationResults"] = (
            classification_response["classificationResults"]
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/ml-classification/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.PRETRAINED.value
        create_validation_action_response["classifierId"] = "ml-classification"
        create_validation_action_response["tag"] = None
        create_validation_action_response["operationId"] = operation_id

        # ACT
        if mode == "async":
            results = await service.get_validate_classification_result_async(
                validation_action=ValidateClassificationAction.model_validate(
                    create_validation_action_response
                )
            )
        else:
            results = service.get_validate_classification_result(
                validation_action=ValidateClassificationAction.model_validate(
                    create_validation_action_response
                )
            )

        # ASSERT
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.PRETRAINED.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = (
            "ml-classification"
        )
        classification_response["classificationResults"][0]["Tag"] = None
        assert (
            results[0].model_dump()
            == classification_response["classificationResults"][0]
        )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_get_validate_classification_result_modern_with_version(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        service: DocumentsService,
        create_validation_action_response: dict,  # type: ignore
        classification_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        classifier_id = str(uuid4())

        create_validation_action_response["actionStatus"] = "Completed"
        create_validation_action_response["validatedClassificationResults"] = (
            classification_response["classificationResults"]
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/classifiers/{classifier_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.MODERN.value
        create_validation_action_response["classifierId"] = classifier_id
        create_validation_action_response["tag"] = None
        create_validation_action_response["operationId"] = operation_id

        # ACT
        if mode == "async":
            results = await service.get_validate_classification_result_async(
                validation_action=ValidateClassificationAction.model_validate(
                    create_validation_action_response
                )
            )
        else:
            results = service.get_validate_classification_result(
                validation_action=ValidateClassificationAction.model_validate(
                    create_validation_action_response
                )
            )

        # ASSERT
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.MODERN.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = (
            classifier_id
        )
        classification_response["classificationResults"][0]["Tag"] = None
        assert (
            results[0].model_dump()
            == classification_response["classificationResults"][0]
        )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_get_validate_classification_result_modern_with_tag(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        service: DocumentsService,
        create_validation_action_response: dict,  # type: ignore
        classification_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())

        create_validation_action_response["actionStatus"] = "Completed"
        create_validation_action_response["validatedClassificationResults"] = (
            classification_response["classificationResults"]
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'Production')}/classifiers/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.MODERN.value
        create_validation_action_response["classifierId"] = None
        create_validation_action_response["tag"] = "Production"
        create_validation_action_response["operationId"] = operation_id

        # ACT
        if mode == "async":
            results = await service.get_validate_classification_result_async(
                validation_action=ValidateClassificationAction.model_validate(
                    create_validation_action_response
                )
            )
        else:
            results = service.get_validate_classification_result(
                validation_action=ValidateClassificationAction.model_validate(
                    create_validation_action_response
                )
            )

        # ASSERT
        classification_response["classificationResults"][0]["ProjectId"] = project_id
        classification_response["classificationResults"][0]["ProjectType"] = (
            ProjectType.MODERN.value
        )
        classification_response["classificationResults"][0]["ClassifierId"] = None
        classification_response["classificationResults"][0]["Tag"] = "Production"
        assert (
            results[0].model_dump()
            == classification_response["classificationResults"][0]
        )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_get_validate_extraction_result_pretrained(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        service: DocumentsService,
        create_validation_action_response: dict,  # type: ignore
        modern_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(UUID(int=0))
        operation_id = str(uuid4())
        document_type_id = "invoices"

        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.PRETRAINED.value
        create_validation_action_response["extractorId"] = document_type_id
        create_validation_action_response["tag"] = None
        create_validation_action_response["documentTypeId"] = document_type_id
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["actionStatus"] = "Completed"
        create_validation_action_response["validatedExtractionResults"] = (
            modern_extraction_response["extractionResult"]
        )
        create_validation_action_response["dataProjection"] = (
            modern_extraction_response.get("dataProjection", None)
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{document_type_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.get_validate_extraction_result_async(
                validation_action=ValidateExtractionAction.model_validate(
                    create_validation_action_response
                )
            )
        else:
            response = service.get_validate_extraction_result(
                validation_action=ValidateExtractionAction.model_validate(
                    create_validation_action_response
                )
            )

        # ASSERT
        modern_extraction_response["projectId"] = project_id
        modern_extraction_response["projectType"] = ProjectType.PRETRAINED.value
        modern_extraction_response["extractorId"] = document_type_id
        modern_extraction_response["tag"] = None
        modern_extraction_response["documentTypeId"] = document_type_id
        modern_extraction_response["apiVersion"] = api_version(service)
        assert response.model_dump() == modern_extraction_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.parametrize(
        "project_type,extraction_response_fixture",
        [
            (ProjectType.MODERN, "modern_extraction_response"),
            (ProjectType.IXP, "ixp_extraction_response"),
        ],
    )
    @pytest.mark.asyncio
    async def test_get_validate_extraction_result_with_version(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        service: DocumentsService,
        create_validation_action_response: dict,  # type: ignore
        modern_extraction_response: dict,  # type: ignore
        ixp_extraction_response: dict,  # type: ignore
        mode: str,
        project_type: ProjectType,
        extraction_response_fixture: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        document_type_id = str(UUID(int=0))
        extractor_id = str(uuid4())

        # Select the appropriate extraction response based on the fixture name
        extraction_response = (
            modern_extraction_response
            if extraction_response_fixture == "modern_extraction_response"
            else ixp_extraction_response
        )

        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = project_type.value
        create_validation_action_response["extractorId"] = extractor_id
        create_validation_action_response["tag"] = None
        create_validation_action_response["documentTypeId"] = document_type_id
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["actionStatus"] = "Completed"
        create_validation_action_response["validatedExtractionResults"] = (
            extraction_response["extractionResult"]
        )
        create_validation_action_response["dataProjection"] = extraction_response.get(
            "dataProjection", None
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/extractors/{extractor_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.get_validate_extraction_result_async(
                validation_action=ValidateExtractionAction.model_validate(
                    create_validation_action_response
                )
            )
        else:
            response = service.get_validate_extraction_result(
                validation_action=ValidateExtractionAction.model_validate(
                    create_validation_action_response
                )
            )

        # ASSERT
        extraction_response["projectId"] = project_id
        extraction_response["projectType"] = project_type
        extraction_response["extractorId"] = extractor_id
        extraction_response["tag"] = None
        extraction_response["documentTypeId"] = document_type_id
        extraction_response["apiVersion"] = api_version(service)
        assert response.model_dump() == extraction_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.parametrize(
        "project_type,tag,extraction_response_fixture",
        [
            (ProjectType.MODERN, "Production", "modern_extraction_response"),
            (ProjectType.IXP, "live", "ixp_extraction_response"),
        ],
    )
    @pytest.mark.asyncio
    async def test_get_validate_extraction_result_with_tag(
        self,
        httpx_mock: HTTPXMock,
        base_url: str,
        org: str,
        tenant: str,
        service: DocumentsService,
        create_validation_action_response: dict,  # type: ignore
        modern_extraction_response: dict,  # type: ignore
        ixp_extraction_response: dict,  # type: ignore
        mode: str,
        project_type: ProjectType,
        tag: str,
        extraction_response_fixture: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        document_type_id = str(UUID(int=0))

        # Select the appropriate extraction response based on the fixture name
        extraction_response = (
            modern_extraction_response
            if extraction_response_fixture == "modern_extraction_response"
            else ixp_extraction_response
        )

        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = project_type.value
        create_validation_action_response["extractorId"] = None
        create_validation_action_response["tag"] = tag
        create_validation_action_response["documentTypeId"] = document_type_id
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["actionStatus"] = "Completed"
        create_validation_action_response["validatedExtractionResults"] = (
            extraction_response["extractionResult"]
        )
        create_validation_action_response["dataProjection"] = extraction_response.get(
            "dataProjection", None
        )

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{document_type_id}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.get_validate_extraction_result_async(
                validation_action=ValidateExtractionAction.model_validate(
                    create_validation_action_response
                )
            )
        else:
            response = service.get_validate_extraction_result(
                validation_action=ValidateExtractionAction.model_validate(
                    create_validation_action_response
                )
            )

        # ASSERT
        extraction_response["projectId"] = project_id
        extraction_response["projectType"] = project_type
        extraction_response["extractorId"] = None
        extraction_response["tag"] = tag
        extraction_response["documentTypeId"] = document_type_id
        extraction_response["apiVersion"] = api_version(service)
        assert response.model_dump() == extraction_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    @patch("uipath.platform.documents._documents_service.time")
    async def test_wait_until_complete_timeout(
        self,
        mock_time: Mock,
        service: DocumentsService,
        mode: str,
    ):
        # ARRANGE
        mock_time.monotonic.side_effect = [0, 10, 30, 60, 200, 280, 310, 350]
        outcomes = [not_complete()] * 7

        # ACT & ASSERT
        with pytest.raises(TimeoutError, match="Operation timed out."):
            await wait_for_outcomes(service, mode, outcomes)

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_wait_until_complete_raises_the_failure(
        self,
        service: DocumentsService,
        mode: str,
    ):
        # ARRANGE
        outcomes = [not_complete(), failed()]

        # ACT & ASSERT
        with pytest.raises(
            OperationFailedException,
            match="Operation 'op' failed with status: Failed error: Dummy error",
        ):
            await wait_for_outcomes(service, mode, outcomes)

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    @patch("uipath.platform.documents._documents_service.asyncio")
    @patch("uipath.platform.documents._documents_service.time")
    async def test_wait_until_complete_sleeps_only_between_checks(
        self,
        mock_time: Mock,
        mock_asyncio: Mock,
        service: DocumentsService,
        mode: str,
    ):
        # ARRANGE
        mock_time.monotonic.return_value = 0
        mock_asyncio.sleep = AsyncMock()
        outcomes = [not_complete("NotStarted"), not_complete(), {"done": True}]

        # ACT
        result = await wait_for_outcomes(service, mode, outcomes)

        # ASSERT
        assert result == {"done": True}
        sleep = mock_asyncio.sleep if mode == "async" else mock_time.sleep
        # Between the three checks, and not after the last one.
        assert sleep.call_count == 2

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    @patch("uipath.platform.documents._documents_service.asyncio")
    @patch("uipath.platform.documents._documents_service.time")
    async def test_wait_until_complete_checks_last_at_the_deadline(
        self,
        mock_time: Mock,
        mock_asyncio: Mock,
        service: DocumentsService,
        mode: str,
    ):
        # ARRANGE
        service.polling_interval = 2
        service.polling_timeout = 3
        # The wait starts at 0, and the checks end at 0, 2 and 3.
        mock_time.monotonic.side_effect = [0, 0, 2, 3]
        mock_asyncio.sleep = AsyncMock()
        outcomes = [not_complete()] * 3

        # ACT & ASSERT
        with pytest.raises(TimeoutError, match="Operation timed out."):
            await wait_for_outcomes(service, mode, outcomes)

        sleep = mock_asyncio.sleep if mode == "async" else mock_time.sleep
        # The second sleep is cut short so it ends at the deadline, where the
        # last check is made.
        assert [c.args for c in sleep.call_args_list] == [(2,), (1,)]
        assert outcomes == []

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    @patch("uipath.platform.documents._documents_service.time")
    async def test_wait_until_complete_reports_a_failure_near_the_deadline(
        self,
        mock_time: Mock,
        service: DocumentsService,
        mode: str,
    ):
        # ARRANGE
        # The failure comes back from a check that ends after the timeout.
        mock_time.monotonic.side_effect = [0, 5, 12]
        outcomes = [not_complete(), failed()]

        # ACT & ASSERT
        with pytest.raises(
            OperationFailedException, match="status: Failed error: Dummy error"
        ):
            await wait_for_outcomes(service, mode, outcomes)

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_start_and_wait(self, service: DocumentsService, mode: str):
        # ARRANGE
        starts = []
        checks = [False, False, True]

        def start() -> str:
            starts.append("op")
            return "op"

        def retrieve(started: str) -> str:
            if not checks.pop(0):
                raise OperationNotCompleteException(
                    operation_id=started, status="Running"
                )
            return f"{started} done"

        async def start_async() -> str:
            return start()

        async def retrieve_async(started: str) -> str:
            return retrieve(started)

        # ACT
        if mode == "async":
            result = await service._start_and_wait_async(start_async, retrieve_async)
        else:
            result = service._start_and_wait(start, retrieve)

        # ASSERT
        # Started once, then checked on what start returned until complete.
        assert starts == ["op"]
        assert checks == []
        assert result == "op done"

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_start_ixp_extraction(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects?api-version={api_version(service)}&type=IXP",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={
                "projects": [
                    {"id": project_id, "name": "TestProjectIXP"},
                ]
            },
        )
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/digitization/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_files={"File": b"test content"},
            json={"documentId": document_id},
        )

        httpx_mock.add_response(
            method="POST",
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'staging')}/document-types/{UUID(int=0)}/extraction/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={"documentId": document_id},
            json={"operationId": operation_id},
        )

        # ACT
        if mode == "async":
            response = await service.start_ixp_extraction_async(
                project_name="TestProjectIXP",
                tag="staging",
                file=b"test content",
            )
        else:
            response = service.start_ixp_extraction(
                project_name="TestProjectIXP",
                tag="staging",
                file=b"test content",
            )

        # ASSERT
        assert response.operation_id == operation_id
        assert response.document_id == document_id
        assert response.project_id == project_id
        assert response.tag == "staging"
        assert response.api_version == api_version(service)

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_start_ixp_extraction_invalid_parameters(
        self,
        service: DocumentsService,
        mode: str,
    ):
        # ACT & ASSERT
        with pytest.raises(
            ValueError,
            match="Exactly one of `file, file_path` must be provided",
        ):
            if mode == "async":
                await service.start_ixp_extraction_async(
                    project_name="TestProject",
                    tag="staging",
                )
            else:
                service.start_ixp_extraction(
                    project_name="TestProject",
                    tag="staging",
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_result_success(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        ixp_extraction_response: dict[str, Any],
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'staging')}/document-types/{UUID(int=0)}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": ixp_extraction_response},
        )

        # ACT
        if mode == "async":
            response = await service.retrieve_ixp_extraction_result_async(
                project_id=project_id,
                tag="staging",
                operation_id=operation_id,
            )
        else:
            response = service.retrieve_ixp_extraction_result(
                project_id=project_id,
                tag="staging",
                operation_id=operation_id,
            )

        # ASSERT
        assert response.project_id == project_id
        assert response.tag == "staging"
        assert response.api_version == api_version(service)

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_result_not_complete(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'staging')}/document-types/{UUID(int=0)}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Running"},
        )

        # ACT & ASSERT
        with pytest.raises(
            OperationNotCompleteException,
            match=f"IXP extraction '{operation_id}' is not complete. Current status: Running",
        ) as exc_info:
            if mode == "async":
                await service.retrieve_ixp_extraction_result_async(
                    project_id=project_id,
                    tag="staging",
                    operation_id=operation_id,
                )
            else:
                service.retrieve_ixp_extraction_result(
                    project_id=project_id,
                    tag="staging",
                    operation_id=operation_id,
                )

        assert exc_info.value.operation_id == operation_id
        assert exc_info.value.status == "Running"

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_result_failed(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, 'staging')}/document-types/{UUID(int=0)}/extraction/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Failed", "error": "Dummy extraction error"},
        )

        # ACT & ASSERT
        with pytest.raises(
            OperationFailedException,
            match=f"IXP extraction '{operation_id}' failed with status: Failed error: Dummy extraction error",
        ):
            if mode == "async":
                await service.retrieve_ixp_extraction_result_async(
                    project_id=project_id,
                    tag="staging",
                    operation_id=operation_id,
                )
            else:
                service.retrieve_ixp_extraction_result(
                    project_id=project_id,
                    tag="staging",
                    operation_id=operation_id,
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_start_ixp_extraction_validation(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        ixp_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        tag = "live"
        action_title = "TestAction"
        action_priority = ActionPriority.HIGH
        action_catalog = "TestCatalog"
        action_folder = "TestFolder"
        storage_bucket_name = "TestBucket"
        storage_bucket_directory_path = "Test/Directory/Path"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "extractionResult": ixp_extraction_response["extractionResult"],
                "documentId": ixp_extraction_response["extractionResult"]["DocumentId"],
                "actionTitle": action_title,
                "actionPriority": action_priority,
                "actionCatalog": action_catalog,
                "actionFolder": action_folder,
                "storageBucketName": storage_bucket_name,
                **allow_document_type_change(service),
                "storageBucketDirectoryPath": storage_bucket_directory_path,
            },
            json={"operationId": operation_id},
        )

        ixp_extraction_response["projectId"] = project_id
        ixp_extraction_response["projectType"] = ProjectType.IXP.value
        ixp_extraction_response["extractorId"] = None
        ixp_extraction_response["tag"] = tag
        ixp_extraction_response["documentTypeId"] = str(UUID(int=0))

        # ACT
        if mode == "async":
            response = await service.start_ixp_extraction_validation_async(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
            )
        else:
            response = service.start_ixp_extraction_validation(
                action_title=action_title,
                action_priority=action_priority,
                action_catalog=action_catalog,
                action_folder=action_folder,
                storage_bucket_name=storage_bucket_name,
                storage_bucket_directory_path=storage_bucket_directory_path,
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
            )

        # ASSERT
        assert response.model_dump() == {
            "projectId": project_id,
            "tag": tag,
            "documentId": ixp_extraction_response["extractionResult"]["DocumentId"],
            "operationId": operation_id,
            "apiVersion": api_version(service),
        }

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_start_ixp_extraction_validation_with_optional_params_omitted(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        ixp_extraction_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        tag = "live"
        action_title = "TestAction"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/start?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            match_json={
                "extractionResult": ixp_extraction_response["extractionResult"],
                "documentId": ixp_extraction_response["extractionResult"]["DocumentId"],
                "actionTitle": action_title,
                "actionPriority": None,
                "actionCatalog": None,
                "actionFolder": None,
                "storageBucketName": None,
                **allow_document_type_change(service),
                "storageBucketDirectoryPath": None,
            },
            json={"operationId": operation_id},
        )

        ixp_extraction_response["projectId"] = project_id
        ixp_extraction_response["projectType"] = ProjectType.IXP.value
        ixp_extraction_response["extractorId"] = None
        ixp_extraction_response["tag"] = tag
        ixp_extraction_response["documentTypeId"] = str(UUID(int=0))

        # ACT
        if mode == "async":
            response = await service.start_ixp_extraction_validation_async(
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
                action_title=action_title,
            )
        else:
            response = service.start_ixp_extraction_validation(
                extraction_response=ExtractionResponse.model_validate(
                    ixp_extraction_response
                ),
                action_title=action_title,
            )

        # ASSERT
        assert response.model_dump() == {
            "projectId": project_id,
            "tag": tag,
            "documentId": ixp_extraction_response["extractionResult"]["DocumentId"],
            "operationId": operation_id,
            "apiVersion": api_version(service),
        }

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_validation_result_unassigned(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        create_validation_action_response: dict,  # type: ignore
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        tag = "live"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Succeeded", "result": create_validation_action_response},
        )

        # ACT
        if mode == "async":
            response = await service.retrieve_ixp_extraction_validation_result_async(
                project_id=project_id,
                tag=tag,
                operation_id=operation_id,
            )
        else:
            response = service.retrieve_ixp_extraction_validation_result(
                project_id=project_id,
                tag=tag,
                operation_id=operation_id,
            )

        # ASSERT
        create_validation_action_response["projectId"] = project_id
        create_validation_action_response["projectType"] = ProjectType.IXP.value
        create_validation_action_response["extractorId"] = None
        create_validation_action_response["tag"] = tag
        create_validation_action_response["documentTypeId"] = str(UUID(int=0))
        create_validation_action_response["operationId"] = operation_id
        create_validation_action_response["validatedExtractionResults"] = None
        create_validation_action_response["dataProjection"] = None
        assert response.model_dump() == create_validation_action_response

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_validation_result_completed(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
        extraction_validation_action_response_completed: dict,  # type: ignore
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        tag = "live"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={
                "status": "Succeeded",
                "result": extraction_validation_action_response_completed,
            },
        )

        # ACT
        if mode == "async":
            response = await service.retrieve_ixp_extraction_validation_result_async(
                project_id=project_id,
                tag=tag,
                operation_id=operation_id,
            )
        else:
            response = service.retrieve_ixp_extraction_validation_result(
                project_id=project_id,
                tag=tag,
                operation_id=operation_id,
            )

        # ASSERT
        extraction_validation_action_response_completed["projectId"] = project_id
        extraction_validation_action_response_completed["projectType"] = (
            ProjectType.IXP.value
        )
        extraction_validation_action_response_completed["extractorId"] = None
        extraction_validation_action_response_completed["tag"] = tag
        extraction_validation_action_response_completed["documentTypeId"] = str(
            UUID(int=0)
        )
        extraction_validation_action_response_completed["operationId"] = operation_id
        assert response.model_dump() == extraction_validation_action_response_completed

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_validation_result_not_complete(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        tag = "live"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Running"},
        )

        # ACT & ASSERT
        with pytest.raises(
            OperationNotCompleteException,
            match=f"IXP Create Validate Extraction Action '{operation_id}' is not complete. Current status: Running",
        ) as exc_info:
            if mode == "async":
                await service.retrieve_ixp_extraction_validation_result_async(
                    project_id=project_id,
                    tag=tag,
                    operation_id=operation_id,
                )
            else:
                service.retrieve_ixp_extraction_validation_result(
                    project_id=project_id,
                    tag=tag,
                    operation_id=operation_id,
                )

        assert exc_info.value.operation_id == operation_id
        assert exc_info.value.status == "Running"

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_validation_result_failed(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        operation_id = str(uuid4())
        tag = "live"

        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/du_/api/framework/projects/{project_id}/{tag_route(service, tag)}/document-types/{UUID(int=0)}/validation/result/{operation_id}?api-version={api_version(service)}",
            status_code=200,
            match_headers={"X-UiPath-Internal-ConsumptionSourceType": "CodedAgents"},
            json={"status": "Failed", "error": "Dummy error"},
        )

        # ACT & ASSERT
        with pytest.raises(
            OperationFailedException,
            match=f"IXP Create Validate Extraction Action '{operation_id}' failed with status: Failed error: Dummy error",
        ):
            if mode == "async":
                await service.retrieve_ixp_extraction_validation_result_async(
                    project_id=project_id,
                    tag=tag,
                    operation_id=operation_id,
                )
            else:
                service.retrieve_ixp_extraction_validation_result(
                    project_id=project_id,
                    tag=tag,
                    operation_id=operation_id,
                )

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.asyncio
    async def test_start_ixp_extraction_encodes_tag_in_url(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        base_url: str,
        org: str,
        tenant: str,
        mode: str,
    ):
        # ARRANGE
        project_id = str(uuid4())
        document_id = str(uuid4())
        operation_id = str(uuid4())
        base = f"{base_url}{org}{tenant}/du_/api/framework/projects"

        httpx_mock.add_response(
            url=f"{base}?api-version={api_version(service)}&type=IXP",
            json={"projects": [{"id": project_id, "name": "TestProjectIXP"}]},
        )
        httpx_mock.add_response(
            url=f"{base}/{project_id}/digitization/start?api-version={api_version(service)}",
            json={"documentId": document_id},
        )
        httpx_mock.add_response(
            method="POST",
            url=f"{base}/{project_id}/{tag_route(service, 'my%20tag%2F..%2Fv2')}/document-types/{UUID(int=0)}/extraction/start?api-version={api_version(service)}",
            json={"operationId": operation_id},
        )

        # ACT
        if mode == "async":
            response = await service.start_ixp_extraction_async(
                project_name="TestProjectIXP",
                tag="my tag/../v2",
                file=b"test content",
            )
        else:
            response = service.start_ixp_extraction(
                project_name="TestProjectIXP",
                tag="my tag/../v2",
                file=b"test content",
            )

        # ASSERT
        assert response.operation_id == operation_id
        assert response.tag == "my tag/../v2"

    @pytest.mark.parametrize("mode", ["sync", "async"])
    @pytest.mark.parametrize(
        "project_id,tag",
        [
            ("test-project-id", ".."),
            ("test-project-id", "."),
            ("test-project-id", ""),
            ("..", "live"),
        ],
    )
    @pytest.mark.asyncio
    async def test_retrieve_ixp_extraction_result_rejects_dot_and_empty_segments(
        self,
        service: DocumentsService,
        mode: str,
        project_id: str,
        tag: str,
    ):
        # Percent-encoding leaves `.` and `..` unchanged, and httpx would resolve them.
        # ACT & ASSERT
        with pytest.raises(ValueError, match="Invalid URL path segment"):
            if mode == "async":
                await service.retrieve_ixp_extraction_result_async(
                    project_id=project_id,
                    tag=tag,
                    operation_id=str(uuid4()),
                )
            else:
                service.retrieve_ixp_extraction_result(
                    project_id=project_id,
                    tag=tag,
                    operation_id=str(uuid4()),
                )


async def call_in_mode(
    service: DocumentsService | DocumentsServiceV2,
    mode: str,
    method: str,
    **kwargs: Any,
) -> Any:
    """Calls `method`, or its `_async` twin in async mode."""
    if mode == "async":
        return await getattr(service, f"{method}_async")(**kwargs)
    return getattr(service, method)(**kwargs)


@pytest.mark.parametrize("mode", ["sync", "async"])
class TestBlockingMethods:
    """A blocking method waits on a single-check retrieve.

    For a failed operation it raises `OperationFailedException`, which is also a
    `RuntimeError`, the type these methods raised before.
    """

    PROJECT_ID = str(UUID(int=0))  # pretrained

    @pytest.fixture
    def url(
        self, base_url: str, org: str, tenant: str, service: DocumentsService
    ) -> Callable[[str], str]:
        def url(path: str) -> str:
            return f"{base_url}{org}{tenant}/du_/api/framework/projects/{self.PROJECT_ID}/{path}?api-version={api_version(service)}"

        return url

    def mock_digitization(
        self,
        httpx_mock: HTTPXMock,
        url: Callable[[str], str],
        document_id: str,
        status: str,
    ) -> None:
        httpx_mock.add_response(
            url=url("digitization/start"), json={"documentId": document_id}
        )
        httpx_mock.add_response(
            url=url(f"digitization/result/{document_id}"),
            json={"status": status, "result": {}, "error": "Corrupt document"},
        )

    @pytest.mark.parametrize(
        "method,kwargs",
        [
            ("classify", {"project_type": ProjectType.PRETRAINED}),
            (
                "extract",
                {
                    "project_type": ProjectType.PRETRAINED,
                    "document_type_name": "Invoice",
                },
            ),
        ],
    )
    async def test_failed_digitization(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        url: Callable[[str], str],
        mode: str,
        method: str,
        kwargs: dict[str, Any],
    ):
        # ARRANGE
        document_id = str(uuid4())
        self.mock_digitization(httpx_mock, url, document_id, "Failed")

        # ACT & ASSERT
        # Nothing is started after the failed digitization: pytest-httpx fails
        # any request that isn't mocked.
        with pytest.raises(
            RuntimeError,
            match=f"Digitization '{document_id}' failed with status: Failed error: Corrupt document",
        ) as exc_info:
            await call_in_mode(service, mode, method, file=b"test content", **kwargs)
        assert isinstance(exc_info.value, OperationFailedException)

    async def test_classify(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        url: Callable[[str], str],
        mode: str,
    ):
        # ARRANGE
        operation_id = str(uuid4())
        self.mock_digitization(httpx_mock, url, str(uuid4()), "Succeeded")
        httpx_mock.add_response(
            url=url("classifiers/ml-classification/classification/start"),
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=url(
                f"classifiers/ml-classification/classification/result/{operation_id}"
            ),
            json={"status": "Failed", "error": "Dummy error"},
        )

        # ACT & ASSERT
        with pytest.raises(
            RuntimeError,
            match=f"Classification '{operation_id}' failed with status: Failed error: Dummy error",
        ) as exc_info:
            await call_in_mode(
                service,
                mode,
                "classify",
                project_type=ProjectType.PRETRAINED,
                file=b"test content",
            )
        assert isinstance(exc_info.value, OperationFailedException)

    async def test_extract(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        url: Callable[[str], str],
        mode: str,
    ):
        # ARRANGE
        operation_id = str(uuid4())
        self.mock_digitization(httpx_mock, url, str(uuid4()), "Succeeded")
        httpx_mock.add_response(
            url=url("document-types"),
            json={"documentTypes": [{"id": "invoices", "name": "Invoice"}]},
        )
        httpx_mock.add_response(
            url=url("extractors/invoices/extraction/start"),
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=url(f"extractors/invoices/extraction/result/{operation_id}"),
            json={"status": "Failed", "error": "Dummy error"},
        )

        # ACT & ASSERT
        with pytest.raises(
            RuntimeError,
            match=f"Extraction '{operation_id}' failed with status: Failed error: Dummy error",
        ) as exc_info:
            await call_in_mode(
                service,
                mode,
                "extract",
                project_type=ProjectType.PRETRAINED,
                document_type_name="Invoice",
                file=b"test content",
            )
        assert isinstance(exc_info.value, OperationFailedException)

    async def test_create_validate_classification_action(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        url: Callable[[str], str],
        mode: str,
        classification_response: dict,  # type: ignore
    ):
        # ARRANGE
        operation_id = str(uuid4())
        classification_result = ClassificationResult.model_validate(
            {
                **classification_response["classificationResults"][0],
                "ProjectId": self.PROJECT_ID,
                "ProjectType": ProjectType.PRETRAINED.value,
                "ClassifierId": "ml-classification",
                "Tag": None,
            }
        )
        httpx_mock.add_response(
            url=url("classifiers/ml-classification/validation/start"),
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=url(f"classifiers/ml-classification/validation/result/{operation_id}"),
            json={"status": "Failed", "error": "Dummy error"},
        )

        # ACT & ASSERT
        with pytest.raises(
            RuntimeError,
            match=f"Create Validate Classification Action '{operation_id}' failed with status: Failed error: Dummy error",
        ) as exc_info:
            await call_in_mode(
                service,
                mode,
                "create_validate_classification_action",
                classification_results=[classification_result],
                action_title="TestAction",
            )
        assert isinstance(exc_info.value, OperationFailedException)

    async def test_create_validate_extraction_action(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        url: Callable[[str], str],
        mode: str,
        modern_extraction_response: dict,  # type: ignore
    ):
        # ARRANGE
        operation_id = str(uuid4())
        extraction_response = ExtractionResponse.model_validate(
            {
                **modern_extraction_response,
                "projectId": self.PROJECT_ID,
                "projectType": ProjectType.PRETRAINED.value,
                "extractorId": "invoices",
                "tag": None,
                "documentTypeId": "invoices",
            }
        )
        httpx_mock.add_response(
            url=url("extractors/invoices/validation/start"),
            json={"operationId": operation_id},
        )
        httpx_mock.add_response(
            url=url(f"extractors/invoices/validation/result/{operation_id}"),
            json={"status": "Failed", "error": "Dummy error"},
        )

        # ACT & ASSERT
        with pytest.raises(
            RuntimeError,
            match=f"Create Validate Extraction Action '{operation_id}' failed with status: Failed error: Dummy error",
        ) as exc_info:
            await call_in_mode(
                service,
                mode,
                "create_validate_extraction_action",
                extraction_response=extraction_response,
                action_title="TestAction",
            )
        assert isinstance(exc_info.value, OperationFailedException)

    def validation_action(
        self, kind: str, action_response: dict[str, Any], operation_id: str
    ) -> tuple[ValidateClassificationAction | ValidateExtractionAction, str, str]:
        """A pretrained validation action, its result path and its operation name."""
        fields = {
            **action_response,
            "projectId": self.PROJECT_ID,
            "projectType": ProjectType.PRETRAINED.value,
            "tag": None,
            "operationId": operation_id,
        }
        if kind == "classification":
            return (
                ValidateClassificationAction.model_validate(
                    {**fields, "classifierId": "ml-classification"}
                ),
                f"classifiers/ml-classification/validation/result/{operation_id}",
                "Validate Classification Action",
            )
        return (
            ValidateExtractionAction.model_validate(
                {**fields, "extractorId": "invoices", "documentTypeId": "invoices"}
            ),
            f"extractors/invoices/validation/result/{operation_id}",
            "Validate Extraction Action",
        )

    @pytest.mark.parametrize("kind", ["classification", "extraction"])
    async def test_get_validate_result_waits_for_the_task(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        url: Callable[[str], str],
        mode: str,
        kind: str,
        create_validation_action_response: dict,  # type: ignore
        classification_response: dict,  # type: ignore
        modern_extraction_response: dict,  # type: ignore
    ):
        # ARRANGE
        operation_id = str(uuid4())
        validation_action, path, _ = self.validation_action(
            kind, create_validation_action_response, operation_id
        )
        completed = {
            "actionStatus": "Completed",
            "validatedClassificationResults": classification_response[
                "classificationResults"
            ],
            "validatedExtractionResults": modern_extraction_response[
                "extractionResult"
            ],
        }
        for result in [
            {"actionStatus": "Unassigned"},
            {"actionStatus": "Pending"},
            completed,
        ]:
            httpx_mock.add_response(
                url=url(path), json={"status": "Succeeded", "result": result}
            )

        # ACT
        response = await call_in_mode(
            service,
            mode,
            f"get_validate_{kind}_result",
            validation_action=validation_action,
        )

        # ASSERT
        assert len(httpx_mock.get_requests()) == 3
        if kind == "classification":
            assert [r.document_id for r in response] == [
                classification_response["classificationResults"][0]["DocumentId"]
            ]
        else:
            assert (
                response.extraction_result.document_id
                == (modern_extraction_response["extractionResult"]["DocumentId"])
            )
            assert response.document_type_id == "invoices"

    @pytest.mark.parametrize("kind", ["classification", "extraction"])
    @pytest.mark.parametrize(
        "body,failure",
        [
            (
                {"status": "Failed", "error": "Dummy error"},
                "failed with status: Failed error: Dummy error",
            ),
            (
                {"status": "Succeeded", "result": {"actionStatus": "Unexpected"}},
                "failed with status: Unexpected error: None",
            ),
        ],
        ids=["failed-operation", "unexpected-task-status"],
    )
    async def test_get_validate_result(
        self,
        httpx_mock: HTTPXMock,
        service: DocumentsService,
        url: Callable[[str], str],
        mode: str,
        kind: str,
        body: dict[str, Any],
        failure: str,
        create_validation_action_response: dict,  # type: ignore
    ):
        # ARRANGE
        operation_id = str(uuid4())
        validation_action, path, operation_name = self.validation_action(
            kind, create_validation_action_response, operation_id
        )
        httpx_mock.add_response(url=url(path), json=body)

        # ACT & ASSERT
        with pytest.raises(
            RuntimeError, match=f"{operation_name} '{operation_id}' {failure}"
        ) as exc_info:
            await call_in_mode(
                service,
                mode,
                f"get_validate_{kind}_result",
                validation_action=validation_action,
            )
        assert isinstance(exc_info.value, OperationFailedException)


@pytest.mark.parametrize(
    "property_name,service_class,expected_version",
    [
        ("documents", DocumentsService, "1.1"),
        ("documents_v2", DocumentsServiceV2, "2.0"),
    ],
)
def test_uipath_documents_services(
    mock_env_vars: dict[str, str],
    property_name: str,
    service_class: type,
    expected_version: str,
):
    # ACT
    service: DocumentsService | DocumentsServiceV2 = getattr(UiPath(), property_name)

    # ASSERT
    assert service._api_version == expected_version
    assert type(service) is service_class
