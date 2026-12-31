"""UiPath Platform Errors.

This module contains all exception classes used by the UiPath Platform SDK.

Available exceptions:
- AppNotFoundError: Raised when an Action Center app cannot be found by name
- BaseUrlMissingError: Raised when base URL is not configured
- BucketFileChangedError: Raised when a bucket file changes while it is being read
- BucketFileReadError: Raised when downloading a bucket file fails while it is read
- SecretMissingError: Raised when access token is not configured
- FolderNotFoundException: Raised when a folder cannot be found
- UnsupportedDataSourceException: Raised when an operation is attempted on an unsupported data source type
- IngestionInProgressException: Raised when a search is attempted on an index during ingestion
- ContextGroundingIndexNotFoundError: Raised when a context grounding index cannot be resolved by name
- BatchTransformFailedException: Raised when a batch transform has failed
- BatchTransformNotCompleteException: Raised when attempting to get results from an incomplete batch transform
- OperationNotCompleteException: Raised when attempting to get results from an incomplete operation
- OperationFailedException: Raised when an operation has failed
- GuardrailValidationTimeoutError: Raised when the guardrails service does not answer a validation in time
- SummarizationNotEnabledError: Raised when Summarize is not turned on for the tenant
- SummarizationTimeoutError: Raised when a Summarize run is still running after the wait ran out
- DocumentsProblem: The problem (code, retry hint, pointer) of a failed Documents API call or run
- EnrichedException: Enriched HTTP error with detailed request/response information
"""

from ._app_not_found_error import AppNotFoundError
from ._base_url_missing_error import BaseUrlMissingError
from ._batch_transform_failed_exception import BatchTransformFailedException
from ._batch_transform_not_complete_exception import BatchTransformNotCompleteException
from ._bucket_file_changed_error import BucketFileChangedError
from ._bucket_file_read_error import BucketFileReadError
from ._context_grounding_index_not_found_exception import (
    ContextGroundingIndexNotFoundError,
)
from ._datafabric_error import DataFabricError
from ._documents_problem import DocumentsProblem
from ._enriched_exception import EnrichedException, ExtractedErrorInfo
from ._folder_not_found_exception import FolderNotFoundException
from ._guardrail_validation_timeout_error import GuardrailValidationTimeoutError
from ._ingestion_in_progress_exception import IngestionInProgressException
from ._operation_failed_exception import OperationFailedException
from ._operation_not_complete_exception import OperationNotCompleteException
from ._secret_missing_error import SecretMissingError
from ._summarization_not_enabled_error import SummarizationNotEnabledError
from ._summarization_timeout_error import SummarizationTimeoutError
from ._unsupported_data_source_exception import UnsupportedDataSourceException
from .datafabric_error_codes import DataFabricErrorCategory

__all__ = [
    "AppNotFoundError",
    "BaseUrlMissingError",
    "DataFabricError",
    "DataFabricErrorCategory",
    "BatchTransformFailedException",
    "BatchTransformNotCompleteException",
    "BucketFileChangedError",
    "BucketFileReadError",
    "ContextGroundingIndexNotFoundError",
    "DocumentsProblem",
    "EnrichedException",
    "ExtractedErrorInfo",
    "FolderNotFoundException",
    "GuardrailValidationTimeoutError",
    "IngestionInProgressException",
    "OperationFailedException",
    "OperationNotCompleteException",
    "SecretMissingError",
    "SummarizationNotEnabledError",
    "SummarizationTimeoutError",
    "UnsupportedDataSourceException",
]
