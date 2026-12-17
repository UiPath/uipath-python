"""UiPath Documents Models.

This module contains models related to UiPath Document Understanding service.
"""

from ._documents_service import DocumentsService  # type: ignore[attr-defined]
from ._documents_service_v2 import DocumentsServiceV2
from .documents import (
    ActionPriority,
    ClassificationResponse,
    ClassificationResult,
    DocumentBounds,
    ExtractionResponse,
    ExtractionResponseIXP,
    ExtractionResult,
    FieldGroupValueProjection,
    FieldType,
    FieldValueProjection,
    FileContent,
    ModelDigitizationResponse,
    ModelDocumentResponse,
    ModelExtractionResponse,
    ProjectType,
    Reference,
    StartExtractionResponse,
    StartExtractionValidationResponse,
    StartModelExtractionResponse,
    StartOperationResponse,
    ValidateClassificationAction,
    ValidateExtractionAction,
    ValidationAction,
)

__all__ = [
    "DocumentsService",
    "DocumentsServiceV2",
    "FieldType",
    "ActionPriority",
    "ProjectType",
    "FieldValueProjection",
    "FieldGroupValueProjection",
    "ExtractionResult",
    "ExtractionResponse",
    "ExtractionResponseIXP",
    "ValidationAction",
    "ValidateClassificationAction",
    "ValidateExtractionAction",
    "Reference",
    "DocumentBounds",
    "ClassificationResult",
    "ClassificationResponse",
    "FileContent",
    "StartExtractionResponse",
    "StartOperationResponse",
    "StartExtractionValidationResponse",
    "StartModelExtractionResponse",
    "ModelExtractionResponse",
    "ModelDigitizationResponse",
    "ModelDocumentResponse",
]
