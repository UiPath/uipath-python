"""Document service payload models."""

from __future__ import annotations

from enum import Enum
from typing import IO, Any, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

FileContent = Union[IO[bytes], bytes, str]

# DU Framework API version: `DocumentsService` calls 1.1, `DocumentsServiceV2` calls 2.0.
DocumentsApiVersion = Literal["1.1", "2.0"]


class FieldType(str, Enum):
    """Field types supported by Document Understanding service."""

    TEXT = "Text"
    NUMBER = "Number"
    DATE = "Date"
    NAME = "Name"
    ADDRESS = "Address"
    KEYWORD = "Keyword"
    SET = "Set"
    BOOLEAN = "Boolean"
    TABLE = "Table"
    INTERNAL = "Internal"
    FIELD_GROUP = "FieldGroup"
    MONETARY_QUANTITY = "MonetaryQuantity"


class ActionPriority(str, Enum):
    """Priority levels for validation actions. More details can be found in the [official documentation](https://docs.uipath.com/action-center/automation-cloud/latest/user-guide/create-document-validation-action#configuration)."""

    LOW = "Low"
    """Low priority"""
    MEDIUM = "Medium"
    """Medium priority"""
    HIGH = "High"
    """High priority"""
    CRITICAL = "Critical"
    """Critical priority"""

    @classmethod
    def from_str(cls, value: str | None) -> ActionPriority:
        """Creates an ActionPriority from a string."""
        if not value:
            return cls.MEDIUM
        try:
            return cls[value.upper()]
        except (KeyError, AttributeError):
            return cls.MEDIUM


class ProjectType(str, Enum):
    """Project types available and supported by Documents Service."""

    IXP = "IXP"
    """Represents an [IXP](https://docs.uipath.com/ixp/automation-cloud/latest/overview/managing-projects#creating-a-new-project) project type."""
    MODERN = "Modern"
    """Represents a [DU Modern](https://docs.uipath.com/document-understanding/automation-cloud/latest/user-guide/about-document-understanding) project type."""
    PRETRAINED = "Pretrained"
    """Represents a [Pretrained](https://docs.uipath.com/document-understanding/automation-cloud/latest/user-guide/out-of-the-box-pre-trained-ml-packages) project type."""


class FieldValueProjection(BaseModel):
    """A model representing a projection of a field value in a document extraction result.

    Attributes:
        id (str): The field ID. In API v1.1 it is the plain field ID (e.g. `Total`). In API v2 it is prefixed by its document type and field group, if any (e.g. `Default.Invoice.Total`).
        name (str): The field display name.
    """

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    id: str
    name: str
    value: Optional[str]
    unformatted_value: Optional[str] = Field(alias="unformattedValue")
    confidence: Optional[float]
    ocr_confidence: Optional[float] = Field(alias="ocrConfidence")
    type: FieldType


class FieldGroupValueProjection(BaseModel):
    """A model representing a projection of a field group value in a document extraction result."""

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    field_group_name: str = Field(alias="fieldGroupName")
    field_values: List[FieldValueProjection] = Field(alias="fieldValues")


class ExtractionResult(BaseModel):
    """A model representing the result of a document extraction process."""

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    document_id: str = Field(alias="DocumentId")
    results_version: int = Field(alias="ResultsVersion")
    results_document: dict[str, Any] = Field(alias="ResultsDocument")
    extractor_payloads: Optional[List[dict[str, Any]]] = Field(
        default=None, alias="ExtractorPayloads"
    )
    business_rules_results: Optional[List[dict[str, Any]]] = Field(
        default=None, alias="BusinessRulesResults"
    )


class ExtractionResponse(BaseModel):
    """A model representing the response from a document extraction process.

    Attributes:
        extraction_result (ExtractionResult): The result of the extraction process.
        project_id (str): The ID of the project associated with the extraction.
        tag (str): The tag associated with the published model version.
        document_type_id (str): The ID of the document type associated with the extraction.
        api_version (str): The DU Framework API version that produced the result, `1.1` or `2.0`.
    """

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    extraction_result: ExtractionResult = Field(alias="extractionResult")
    project_id: str = Field(alias="projectId")
    project_type: ProjectType = Field(alias="projectType")
    extractor_id: Optional[str] = Field(alias="extractorId", default=None)
    tag: Optional[str]
    document_type_id: str = Field(alias="documentTypeId")
    api_version: DocumentsApiVersion = Field(alias="apiVersion", default="1.1")


class ExtractionResponseIXP(ExtractionResponse):
    """A model representing the response from a document extraction process for IXP projects.

    Attributes:
        data_projection (List[FieldGroupValueProjection]): A simplified projection of the extracted data, with one entry per row of each table (API v1.1) or field group (API v2).
    """

    data_projection: Optional[List[FieldGroupValueProjection]] = Field(
        alias="dataProjection",
        default=None,
    )


class ValidationAction(BaseModel):
    """A model representing a validation action for a document.

    Attributes:
        action_data (dict): The data associated with the validation action.
        action_status (str): The status of the validation action. Possible values can be found in the [official documentation](https://docs.uipath.com/action-center/automation-cloud/latest/user-guide/about-actions#action-statuses).
        project_id (str): The ID of the project associated with the validation action.
        tag (str): The tag associated with the published model version.
        operation_id (str): The operation ID associated with the validation action.
    """

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    action_data: dict[str, Any] = Field(alias="actionData")
    action_status: str = Field(alias="actionStatus")
    project_id: str = Field(alias="projectId")
    project_type: ProjectType = Field(alias="projectType")
    tag: Optional[str]
    operation_id: str = Field(alias="operationId")


class ValidateClassificationAction(ValidationAction):
    """A model representing a validation action for document classification."""

    classifier_id: Optional[str] = Field(alias="classifierId")


class ValidateExtractionAction(ValidationAction):
    """A model representing a validation action for document extraction."""

    extractor_id: Optional[str] = Field(alias="extractorId")
    document_type_id: str = Field(alias="documentTypeId")
    validated_extraction_result: Optional[ExtractionResult] = Field(
        alias="validatedExtractionResults", default=None
    )
    data_projection: Optional[List[FieldGroupValueProjection]] = Field(
        alias="dataProjection", default=None
    )


class Reference(BaseModel):
    """A model representing a reference within a document."""

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    text_start_index: int = Field(alias="TextStartIndex")
    text_length: int = Field(alias="TextLength")
    tokens: List[str] = Field(alias="Tokens")


class DocumentBounds(BaseModel):
    """A model representing the bounds of a document in terms of pages and text."""

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    start_page: int = Field(alias="StartPage")
    page_count: int = Field(alias="PageCount")
    text_start_index: int = Field(alias="TextStartIndex")
    text_length: int = Field(alias="TextLength")
    page_range: str = Field(alias="PageRange")


class ClassificationResult(BaseModel):
    """A model representing the result of a document classification.

    Attributes:
        document_id (str): The ID of the classified document.
        document_type_id (str): The ID of the predicted document type.
        confidence (float): The confidence score of the classification.
        ocr_confidence (float): The OCR confidence score of the document.
        reference (Reference): The reference information for the classified document.
        document_bounds (DocumentBounds): The bounds of the document in terms of pages and text.
        classifier_name (str): The name of the classifier used.
        project_id (str): The ID of the project associated with the classification.
    """

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    document_id: str = Field(alias="DocumentId")
    document_type_id: str = Field(alias="DocumentTypeId")
    confidence: float = Field(alias="Confidence")
    ocr_confidence: float = Field(alias="OcrConfidence")
    reference: Reference = Field(alias="Reference")
    document_bounds: DocumentBounds = Field(alias="DocumentBounds")
    classifier_name: str = Field(alias="ClassifierName")
    project_id: str = Field(alias="ProjectId")
    project_type: ProjectType = Field(alias="ProjectType")
    classifier_id: Optional[str] = Field(alias="ClassifierId")
    tag: Optional[str] = Field(alias="Tag")


class ClassificationResponse(BaseModel):
    """A model representing the response from a document classification process."""

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    classification_results: List[ClassificationResult] = Field(
        alias="classificationResults"
    )


class _DocumentResponseBase(BaseModel):
    """The root of the responses about one document: its ID and their alias configuration.

    The start and the model-family bases both derive from it, so a response that
    is both, like `StartModelExtractionResponse`, gets one configuration and one
    `document_id`.
    """

    model_config = ConfigDict(
        serialize_by_alias=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    document_id: str = Field(alias="documentId")


class _StartOperationBase(_DocumentResponseBase):
    """The fields that every started operation has, whatever addresses its model."""

    operation_id: str = Field(alias="operationId")


class StartOperationResponse(_StartOperationBase):
    """A model representing the response from starting an operation.

    Attributes:
        operation_id (str): The ID of the extraction operation, used to poll for results.
        document_id (str): The ID of the digitized document.
        project_id (str): The ID of the project.
        tag (str): The tag of the published project version.
        api_version (str): The DU Framework API version that started the operation, `1.1` or `2.0`.
    """

    project_id: str = Field(alias="projectId")
    tag: str | None = Field(default=None)
    api_version: DocumentsApiVersion = Field(alias="apiVersion", default="1.1")


class StartExtractionResponse(StartOperationResponse):
    """A model representing the response from starting an extraction operation."""


class ModelDocumentResponse(_DocumentResponseBase):
    """The base of the responses about a document processed with a model deployed to a folder.

    Each one identifies the document, the model and the folder, which is all
    `DocumentsServiceV2.retrieve_model_digitization_result` needs.

    Attributes:
        document_id (str): The ID of the digitized document.
        model_name (str): The name of the model deployed to the folder.
        folder_key (str): The key of the folder the model is deployed to.
    """

    model_name: str = Field(alias="modelName")
    folder_key: str = Field(alias="folderKey")


class StartModelExtractionResponse(_StartOperationBase, ModelDocumentResponse):
    """A model representing the response from starting an extraction with a model deployed to a folder.

    Pass it to `DocumentsServiceV2.retrieve_model_extraction_result` to read the result.
    It isn't a `StartOperationResponse`: a model deployed to a folder has no project or tag.

    Attributes:
        operation_id (str): The ID of the extraction operation, used to poll for results.
        document_id (str): The ID of the digitized document.
        model_name (str): The name of the model deployed to the folder.
        folder_key (str): The key of the folder the model is deployed to.
    """


class ModelExtractionResponse(ModelDocumentResponse):
    """A model representing the result of an extraction with a model deployed to a folder.

    Unlike project extraction results, it has no data projection: DU Framework
    doesn't return one for models deployed to a folder.

    Attributes:
        extraction_result (ExtractionResult): The result of the extraction process.
        document_id (str): The ID of the digitized document.
        model_name (str): The name of the model deployed to the folder.
        folder_key (str): The key of the folder the model is deployed to.
    """

    extraction_result: ExtractionResult = Field(alias="extractionResult")


class ModelDigitizationResponse(ModelDocumentResponse):
    """A model representing the text DU read from a document digitized for a model deployed to a folder.

    It doesn't include the document object model (the pages, words and their positions).

    Attributes:
        document_text (str): The text of the document, in reading order.
        document_markdown (str, optional): The document rendered as Markdown. Only present when the document was digitized with a layout engine.
        document_id (str): The ID of the digitized document.
        model_name (str): The name of the model deployed to the folder.
        folder_key (str): The key of the folder the model is deployed to.
    """

    document_text: str = Field(alias="documentText")
    document_markdown: Optional[str] = Field(default=None, alias="documentMarkdown")


class StartExtractionValidationResponse(StartOperationResponse):
    """A model representing the response from starting an extraction validation operation."""
