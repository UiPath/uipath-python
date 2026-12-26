UiPath Documents Models.

This module contains models related to UiPath Document Understanding service.

## ActionPriority

Bases: `str`, `Enum`

Priority levels for validation actions. More details can be found in the [official documentation](https://docs.uipath.com/action-center/automation-cloud/latest/user-guide/create-document-validation-action#configuration).

### CRITICAL

```
CRITICAL = 'Critical'
```

Critical priority

### HIGH

```
HIGH = 'High'
```

High priority

### LOW

```
LOW = 'Low'
```

Low priority

### MEDIUM

```
MEDIUM = 'Medium'
```

Medium priority

### from_str

```
from_str(value)
```

Creates an ActionPriority from a string.

## ClassificationResponse

Bases: `BaseModel`

A model representing the response from a document classification process.

## ClassificationResult

Bases: `BaseModel`

A model representing the result of a document classification.

Attributes:

| Name               | Type             | Description                                               |
| ------------------ | ---------------- | --------------------------------------------------------- |
| `document_id`      | `str`            | The ID of the classified document.                        |
| `document_type_id` | `str`            | The ID of the predicted document type.                    |
| `confidence`       | `float`          | The confidence score of the classification.               |
| `ocr_confidence`   | `float`          | The OCR confidence score of the document.                 |
| `reference`        | `Reference`      | The reference information for the classified document.    |
| `document_bounds`  | `DocumentBounds` | The bounds of the document in terms of pages and text.    |
| `classifier_name`  | `str`            | The name of the classifier used.                          |
| `project_id`       | `str`            | The ID of the project associated with the classification. |

## DocumentBounds

Bases: `BaseModel`

A model representing the bounds of a document in terms of pages and text.

## DocumentsService

Bases: `_DocumentsServiceBase`

Service for managing UiPath DocumentUnderstanding Document Operations.

This service provides methods to extract data from documents using UiPath's Document Understanding capabilities.

It calls DU Framework API v1.1. `DocumentsServiceV2` has the same methods and calls API v2.

Preview Feature

This function is currently experimental. Behavior and parameters are subject to change in future versions.

## DocumentsServiceV2

Bases: `_DocumentsServiceBase`

Service for managing UiPath DocumentUnderstanding Document Operations on DU Framework API v2.

It has the same methods as `DocumentsService`, which calls API v1.1. API v2 results differ:

- field IDs are prefixed with their document type and field group, e.g. `Default.Invoice.Total`
- IXP results group fields in `FieldGroup` fields instead of `Table` fields, and their fields are typed, e.g. `MonetaryQuantity`
- validation tasks open in the Compact view

It can also extract with IXP models deployed to an Orchestrator folder, which API v1.1 can't reach: `extract_with_model`, or `start_model_extraction` and `retrieve_model_extraction_result`. `retrieve_model_digitization_result` returns the text DU read from the document.

Preview Feature

This function is currently experimental. Behavior and parameters are subject to change in future versions.

### extract_with_model

```
extract_with_model(
    model_name,
    file=None,
    file_path=None,
    folder_key=None,
    folder_path=None,
)
```

Extract data from a document with an IXP model deployed to a folder, waiting for the result.

It is `start_model_extraction` followed by `retrieve_model_extraction_result` until the result is ready.

Parameters:

| Name          | Type          | Description                                                                                                      | Default    |
| ------------- | ------------- | ---------------------------------------------------------------------------------------------------------------- | ---------- |
| `model_name`  | `str`         | Name of the model deployed to the folder, e.g. invoices-ixp. This is the model's URL name, not its display name. | *required* |
| `file`        | `FileContent` | The document file to be processed.                                                                               | `None`     |
| `file_path`   | `str`         | Path to the document file to be processed.                                                                       | `None`     |
| `folder_key`  | `str`         | Key of the folder the model is deployed to.                                                                      | `None`     |
| `folder_path` | `str`         | Path of the folder the model is deployed to. Its key is looked up.                                               | `None`     |

Note

Either `file` or `file_path` must be provided, but not both. Pass at most one of `folder_key` and `folder_path`. Without either, the current job's folder is used.

Returns:

| Name                      | Type                      | Description                                            |
| ------------------------- | ------------------------- | ------------------------------------------------------ |
| `ModelExtractionResponse` | `ModelExtractionResponse` | The extraction response containing the extracted data. |

Raises:

| Type                       | Description                                                                                      |
| -------------------------- | ------------------------------------------------------------------------------------------------ |
| `OperationFailedException` | If the digitization or the extraction failed, e.g. for a corrupt or password-protected document. |
| `TimeoutError`             | If the extraction, digitization included, didn't finish within the polling timeout.              |

Examples:

```
with open("path/to/document.pdf", "rb") as file:
    extraction_response = uipath.documents_v2.extract_with_model(
        model_name="invoices-ixp",
        file=file,
        folder_path="Shared/Invoices",
    )
```

### extract_with_model_async

```
extract_with_model_async(
    model_name,
    file=None,
    file_path=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronous version of the extract_with_model method.

### retrieve_model_digitization_result

```
retrieve_model_digitization_result(response)
```

Retrieve the text DU read from the document of an extraction with a model deployed to a folder (single-shot, non-blocking).

It makes a single request and returns the text if the digitization is done, or raises an exception if not. DU digitizes the document before it extracts from it, so after `extract_with_model`, or once `retrieve_model_extraction_result` returned the result, the text is ready.

Parameters:

| Name       | Type                    | Description                                                                                              | Default    |
| ---------- | ----------------------- | -------------------------------------------------------------------------------------------------------- | ---------- |
| `response` | `ModelDocumentResponse` | The response returned by start_model_extraction, retrieve_model_extraction_result or extract_with_model. | *required* |

Returns:

| Name                        | Type                        | Description                                                                                                                          |
| --------------------------- | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `ModelDigitizationResponse` | `ModelDigitizationResponse` | The text of the document, and its Markdown if the document was digitized with a layout engine.                                       |
|                             | `ModelDigitizationResponse` | Its trace span records only the IDs and the length of the text: not the text, nor the extracted values of the response it was given. |

Raises:

| Type                            | Description                                                                    |
| ------------------------------- | ------------------------------------------------------------------------------ |
| `OperationNotCompleteException` | If the digitization is not yet complete.                                       |
| `OperationFailedException`      | If the digitization failed, e.g. for a corrupt or password-protected document. |

Examples:

```
extraction_response = uipath.documents_v2.extract_with_model(
    model_name="invoices-ixp",
    file_path="path/to/document.pdf",
    folder_path="Shared/Invoices",
)
digitization_response = uipath.documents_v2.retrieve_model_digitization_result(extraction_response)
print(digitization_response.document_text)
```

### retrieve_model_digitization_result_async

```
retrieve_model_digitization_result_async(response)
```

Asynchronous version of the retrieve_model_digitization_result method.

### retrieve_model_extraction_result

```
retrieve_model_extraction_result(start_response)
```

Retrieve the result of an extraction started with `start_model_extraction` (single-shot, non-blocking).

It makes a single request and returns the result if available, or raises an exception if not complete.

Parameters:

| Name             | Type                           | Description                                      | Default    |
| ---------------- | ------------------------------ | ------------------------------------------------ | ---------- |
| `start_response` | `StartModelExtractionResponse` | The response returned by start_model_extraction. | *required* |

Returns:

| Name                      | Type                      | Description                                            |
| ------------------------- | ------------------------- | ------------------------------------------------------ |
| `ModelExtractionResponse` | `ModelExtractionResponse` | The extraction response containing the extracted data. |

Raises:

| Type                            | Description                                                                                      |
| ------------------------------- | ------------------------------------------------------------------------------------------------ |
| `OperationNotCompleteException` | If the extraction is not yet complete. It includes the digitization.                             |
| `OperationFailedException`      | If the digitization or the extraction failed, e.g. for a corrupt or password-protected document. |

Examples:

```
extraction_response = uipath.documents_v2.retrieve_model_extraction_result(start_response)
```

### retrieve_model_extraction_result_async

```
retrieve_model_extraction_result_async(start_response)
```

Asynchronous version of the retrieve_model_extraction_result method.

### start_model_extraction

```
start_model_extraction(
    model_name,
    file=None,
    file_path=None,
    folder_key=None,
    folder_path=None,
)
```

Start an extraction with an IXP model deployed to a folder, without waiting for the result (non-blocking).

It uploads the document for digitization and starts the extraction right away: DU finishes digitizing the document before it extracts from it. A digitization failure, e.g. for a corrupt or password-protected document, is reported by `retrieve_model_extraction_result`.

Parameters:

| Name          | Type          | Description                                                                                                      | Default    |
| ------------- | ------------- | ---------------------------------------------------------------------------------------------------------------- | ---------- |
| `model_name`  | `str`         | Name of the model deployed to the folder, e.g. invoices-ixp. This is the model's URL name, not its display name. | *required* |
| `file`        | `FileContent` | The document file to be processed.                                                                               | `None`     |
| `file_path`   | `str`         | Path to the document file to be processed.                                                                       | `None`     |
| `folder_key`  | `str`         | Key of the folder the model is deployed to.                                                                      | `None`     |
| `folder_path` | `str`         | Path of the folder the model is deployed to. Its key is looked up.                                               | `None`     |

Note

Either `file` or `file_path` must be provided, but not both. Pass at most one of `folder_key` and `folder_path`. Without either, the current job's folder is used.

Returns:

| Name                           | Type                           | Description                                                         |
| ------------------------------ | ------------------------------ | ------------------------------------------------------------------- |
| `StartModelExtractionResponse` | `StartModelExtractionResponse` | Contains the operation_id, document_id, model_name, and folder_key. |

Examples:

```
start_response = uipath.documents_v2.start_model_extraction(
    model_name="invoices-ixp",
    file_path="path/to/document.pdf",
    folder_path="Shared/Invoices",
)
# Later, read the result:
extraction_response = uipath.documents_v2.retrieve_model_extraction_result(start_response)
```

### start_model_extraction_async

```
start_model_extraction_async(
    model_name,
    file=None,
    file_path=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronous version of the start_model_extraction method.

## ExtractionResponse

Bases: `BaseModel`

A model representing the response from a document extraction process.

Attributes:

| Name                | Type               | Description                                                        |
| ------------------- | ------------------ | ------------------------------------------------------------------ |
| `extraction_result` | `ExtractionResult` | The result of the extraction process.                              |
| `project_id`        | `str`              | The ID of the project associated with the extraction.              |
| `tag`               | `str`              | The tag associated with the published model version.               |
| `document_type_id`  | `str`              | The ID of the document type associated with the extraction.        |
| `api_version`       | `str`              | The DU Framework API version that produced the result, 1.1 or 2.0. |

## ExtractionResponseIXP

Bases: `ExtractionResponse`

A model representing the response from a document extraction process for IXP projects.

Attributes:

| Name              | Type                              | Description                                                                                                             |
| ----------------- | --------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `data_projection` | `list[FieldGroupValueProjection]` | A simplified projection of the extracted data, with one entry per row of each table (API v1.1) or field group (API v2). |

## ExtractionResult

Bases: `BaseModel`

A model representing the result of a document extraction process.

## FieldGroupValueProjection

Bases: `BaseModel`

A model representing a projection of a field group value in a document extraction result.

## FieldType

Bases: `str`, `Enum`

Field types supported by Document Understanding service.

## FieldValueProjection

Bases: `BaseModel`

A model representing a projection of a field value in a document extraction result.

Attributes:

| Name   | Type  | Description                                                                                                                                                          |
| ------ | ----- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`   | `str` | The field ID. In API v1.1 it is the plain field ID (e.g. Total). In API v2 it is prefixed by its document type and field group, if any (e.g. Default.Invoice.Total). |
| `name` | `str` | The field display name.                                                                                                                                              |

## ModelDigitizationResponse

Bases: `ModelDocumentResponse`

A model representing the text DU read from a document digitized for a model deployed to a folder.

It doesn't include the document object model (the pages, words and their positions).

Attributes:

| Name                | Type  | Description                                                                                           |
| ------------------- | ----- | ----------------------------------------------------------------------------------------------------- |
| `document_text`     | `str` | The text of the document, in reading order.                                                           |
| `document_markdown` | `str` | The document rendered as Markdown. Only present when the document was digitized with a layout engine. |
| `document_id`       | `str` | The ID of the digitized document.                                                                     |
| `model_name`        | `str` | The name of the model deployed to the folder.                                                         |
| `folder_key`        | `str` | The key of the folder the model is deployed to.                                                       |

## ModelDocumentResponse

Bases: `_DocumentResponseBase`

The base of the responses about a document processed with a model deployed to a folder.

Each one identifies the document, the model and the folder, which is all `DocumentsServiceV2.retrieve_model_digitization_result` needs.

Attributes:

| Name          | Type  | Description                                     |
| ------------- | ----- | ----------------------------------------------- |
| `document_id` | `str` | The ID of the digitized document.               |
| `model_name`  | `str` | The name of the model deployed to the folder.   |
| `folder_key`  | `str` | The key of the folder the model is deployed to. |

## ModelExtractionResponse

Bases: `ModelDocumentResponse`

A model representing the result of an extraction with a model deployed to a folder.

Unlike project extraction results, it has no data projection: DU Framework doesn't return one for models deployed to a folder.

Attributes:

| Name                | Type               | Description                                     |
| ------------------- | ------------------ | ----------------------------------------------- |
| `extraction_result` | `ExtractionResult` | The result of the extraction process.           |
| `document_id`       | `str`              | The ID of the digitized document.               |
| `model_name`        | `str`              | The name of the model deployed to the folder.   |
| `folder_key`        | `str`              | The key of the folder the model is deployed to. |

## ProjectType

Bases: `str`, `Enum`

Project types available and supported by Documents Service.

### IXP

```
IXP = 'IXP'
```

Represents an [IXP](https://docs.uipath.com/ixp/automation-cloud/latest/overview/managing-projects#creating-a-new-project) project type.

### MODERN

```
MODERN = 'Modern'
```

Represents a [DU Modern](https://docs.uipath.com/document-understanding/automation-cloud/latest/user-guide/about-document-understanding) project type.

### PRETRAINED

```
PRETRAINED = 'Pretrained'
```

Represents a [Pretrained](https://docs.uipath.com/document-understanding/automation-cloud/latest/user-guide/out-of-the-box-pre-trained-ml-packages) project type.

## Reference

Bases: `BaseModel`

A model representing a reference within a document.

## StartExtractionResponse

Bases: `StartOperationResponse`

A model representing the response from starting an extraction operation.

## StartExtractionValidationResponse

Bases: `StartOperationResponse`

A model representing the response from starting an extraction validation operation.

## StartModelExtractionResponse

Bases: `_StartOperationBase`, `ModelDocumentResponse`

A model representing the response from starting an extraction with a model deployed to a folder.

Pass it to `DocumentsServiceV2.retrieve_model_extraction_result` to read the result. It isn't a `StartOperationResponse`: a model deployed to a folder has no project or tag.

Attributes:

| Name           | Type  | Description                                                   |
| -------------- | ----- | ------------------------------------------------------------- |
| `operation_id` | `str` | The ID of the extraction operation, used to poll for results. |
| `document_id`  | `str` | The ID of the digitized document.                             |
| `model_name`   | `str` | The name of the model deployed to the folder.                 |
| `folder_key`   | `str` | The key of the folder the model is deployed to.               |

## StartOperationResponse

Bases: `_StartOperationBase`

A model representing the response from starting an operation.

Attributes:

| Name           | Type  | Description                                                          |
| -------------- | ----- | -------------------------------------------------------------------- |
| `operation_id` | `str` | The ID of the extraction operation, used to poll for results.        |
| `document_id`  | `str` | The ID of the digitized document.                                    |
| `project_id`   | `str` | The ID of the project.                                               |
| `tag`          | `str` | The tag of the published project version.                            |
| `api_version`  | `str` | The DU Framework API version that started the operation, 1.1 or 2.0. |

## ValidateClassificationAction

Bases: `ValidationAction`

A model representing a validation action for document classification.

## ValidateExtractionAction

Bases: `ValidationAction`

A model representing a validation action for document extraction.

## ValidationAction

Bases: `BaseModel`

A model representing a validation action for a document.

Attributes:

| Name            | Type   | Description                                                                                      |
| --------------- | ------ | ------------------------------------------------------------------------------------------------ |
| `action_data`   | `dict` | The data associated with the validation action.                                                  |
| `action_status` | `str`  | The status of the validation action. Possible values can be found in the official documentation. |
| `project_id`    | `str`  | The ID of the project associated with the validation action.                                     |
| `tag`           | `str`  | The tag associated with the published model version.                                             |
| `operation_id`  | `str`  | The operation ID associated with the validation action.                                          |
