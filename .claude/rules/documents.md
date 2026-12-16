---
paths:
  - "packages/uipath-platform/src/uipath/platform/documents/**"
  - "packages/uipath-platform/tests/services/test_documents_service*.py"
---

# Documents services: conventions and gotchas

For `DocumentsService` (DU Framework API v1.1) and `DocumentsServiceV2` (API v2) in `packages/uipath-platform/src/uipath/platform/documents/`.

## Blocking and non-blocking methods

- `start_*` and `retrieve_*` never poll. `start_*` sends its requests and returns. `retrieve_*` makes one check: it raises `OperationNotCompleteException` while the operation runs, and `OperationFailedException` if it failed. Agents suspend between the two.
- Only the blocking methods (`classify`, `extract`, `extract_with_model`, ...) wait, through `_wait_until_complete` / `_start_and_wait` in `_documents_service.py`.
- Before adding a client-side wait, check whether DU already waits on the server. Its extraction worker waits for the digitization on both project and folder routes (`DigitizationApiProxy.GetDigitizationResult` in DU-App, up to 30 minutes by default). So a start method uploads the document and starts the extraction right away.
- Blocking methods poll the untraced private `_retrieve_*`, not the traced public one: a traced retrieve would record every not-complete check as an error span.

## Responses

- DU Framework v2 returns PascalCase or camelCase keys, depending on the organization's `du-enable-v2-pascal-case-responses` flag. Read responses through `_request_json` / `_request_json_async`, which normalize them to camelCase.
- DU contract payloads that the SDK returns or sends back to DU as they are (`extractionResult`, taxonomies, ...) must keep their keys. List them in `_UNNORMALIZED_KEYS`.

## URLs and folders

- Build URLs with `_framework_url` / `_models_url`. Each segment goes through `_url_path`, which percent-encodes it and rejects `""`, `.` and `..`: URL normalization would turn those into another route.
- Folder-model routes (`models/{name}/...`, API v2 only):
  - They take only a GUID `X-UiPath-FolderKey` header, not a folder path.
  - `{name}` is the model's URL name, not its display name.
  - An unknown model doesn't 404 when the extraction starts. It shows up as a failed result.
  - Their results have no data projection.

## Code and tests

- `_documents_service.py` has a file-wide `# type: ignore`, so mypy doesn't check it, including arguments forwarded through lambdas.
- Don't import `action_center` at module level here. There's an import cycle: `documents` → `common` → `interrupt_models` → `documents`. In a fresh interpreter, even `from uipath.platform.documents import ...` fails unless `uipath.platform` is imported first.
- pytest-httpx fails any request that isn't mocked. Leaving a route unmocked is how a test checks that a method doesn't call it.
