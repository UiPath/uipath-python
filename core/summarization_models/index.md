UiPath Summarize.

Summaries of documents, with every claim cited to the pages and passages it comes from, run through the UiPath Documents API; checklists drafted from them, and judgements of a summary against a checklist.

## SectionPath

```
SectionPath = list[str]
```

A section of a summary, as the path of prompt headings above it (`["Amounts", "Totals"]`).

## Checklist

Bases: `BaseModel`

What a good summary of a document says, never says, and how it is written.

The judge scores a summary against it and reports items back by `id`, so ids are unique within each list. Draft one with `draft_checklist`, have a person review it and add forbidden claims, then pass it to `judge`.

## ChecklistCut

Bases: `BaseModel`

How many statements and facts the drafter's caps left out.

## ChecklistDraft

Bases: `BaseModel`

A checklist drafted from Summarize runs, for a person to review before judging.

## ChecklistForbiddenClaim

Bases: `BaseModel`

A claim a good summary of the document never makes.

## ChecklistItem

Bases: `BaseModel`

One item of a prompt checklist: something every summary written to the prompt reports.

Every document's checklist fills the same items, so documents can be compared item by item. Pass a draft's `items` to the next `draft_checklist(items=...)` to keep them.

## ChecklistKeyFact

Bases: `BaseModel`

A fact a good summary of the document states.

## ChecklistRubricRule

Bases: `BaseModel`

A rule for how the summary is written.

## DraftChecklistArguments

Bases: `TypedDict`

The arguments of `SummarizationService.start_checklist_draft` after the run ids, which `draft_checklist` takes too.

See `start_checklist_draft` for what each one means.

## JudgeArguments

Bases: `TypedDict`

The arguments of `SummarizationService.start_judgement` after the run id, which `judge` takes too.

See `start_judgement` for what each one means.

## Judgement

Bases: `BaseModel`

How a summary scored against a checklist.

## JudgementScores

Bases: `BaseModel`

The judge's scores, each from 0 to 1.

## SummarizationRun

Bases: `BaseModel`

A Documents API run, as `GET /runs/{runId}` reports it.

A run keeps going on the server after the SDK stops waiting for it, so a run that is still running is read again with its `run_id`, never started again.

### failure_reason

```
failure_reason
```

The failed run's error code and detail, if it gave one.

### is_finished

```
is_finished
```

Whether the run has finished, successfully or not.

### is_successful

```
is_successful
```

Whether the run finished with a result to read.

## SummarizationService

Bases: `FolderContext`, `BaseService`

Service for summarizing documents with UiPath Summarize.

Summarize writes a summary of a document from a prompt, citing every claim with the pages and regions it comes from. A summary is Markdown, HTML, or text with `[n]` markers, or JSON (optionally following a JSON Schema) that cites each field by its JSON Pointer.

Runs go through the UiPath Documents API (`documents_`) in an Orchestrator folder, or, when no folder is given or set in the environment, in the signed-in user's Personal Workspace. A robot or an app has no Personal Workspace, so it must name a folder. Give a local file and the service uploads it first, or give a document you uploaded with `upload`, or an Orchestrator attachment. Every call to `start` or `summarize` starts a new run. A run keeps going on the server after the SDK stops waiting for it, so read a run that is still running with `wait` or `retrieve_result`, never by starting it again.

Summarize has to be turned on for the tenant; when it is not, starting a run raises `SummarizationNotEnabledError`. Other refusals raise `EnrichedException`; read the API's code, retry hint, and pointer from it with `DocumentsProblem.from_exception`.

Preview

Summarize is in preview, and this service may change.

### draft_checklist

```
draft_checklist(
    run_ids, *, timeout=DEFAULT_TIMEOUT, **arguments
)
```

Draft a checklist from finished Summarize runs, and wait for it.

Takes `start_checklist_draft`'s arguments, plus `timeout`. Have a person review the draft, and add forbidden claims, before judging with it. If the wait runs out, call `wait_checklist_draft` with the error's `run_id`.

Parameters:

| Name          | Type                              | Description                                                                                          | Default           |
| ------------- | --------------------------------- | ---------------------------------------------------------------------------------------------------- | ----------------- |
| `run_ids`     | `list[str]`                       | One to five succeeded Summarize runs of the same document.                                           | *required*        |
| `timeout`     | `float`                           | Seconds to wait for the drafting run. Defaults to 600.                                               | `DEFAULT_TIMEOUT` |
| `**arguments` | `Unpack[DraftChecklistArguments]` | start_checklist_draft's arguments: prompt, items, max_facts_per_slot, and folder_key or folder_path. | `{}`              |

Returns:

| Name             | Type             | Description                                    |
| ---------------- | ---------------- | ---------------------------------------------- |
| `ChecklistDraft` | `ChecklistDraft` | The drafted checklist, for a person to review. |

Raises:

| Type                           | Description                                                                                |
| ------------------------------ | ------------------------------------------------------------------------------------------ |
| `ValueError`                   | If there are no runs or more than five, or the items or max_facts_per_slot cannot be used. |
| `SummarizationNotEnabledError` | If Summarize is turned off for the tenant.                                                 |
| `SummarizationTimeoutError`    | If the drafting run is still running after timeout.                                        |
| `OperationFailedException`     | If the drafting run failed.                                                                |
| `EnrichedException`            | If the API refuses the run; read the code with DocumentsProblem.from_exception.            |

### draft_checklist_async

```
draft_checklist_async(
    run_ids, *, timeout=DEFAULT_TIMEOUT, **arguments
)
```

Asynchronously draft a checklist from finished Summarize runs, and wait.

See `draft_checklist` for the arguments, return value, and errors.

### judge

```
judge(
    summary_run_id, *, timeout=DEFAULT_TIMEOUT, **arguments
)
```

Judge a finished summary against a checklist, and wait for the judgement.

Takes `start_judgement`'s arguments, plus `timeout`. Pass the `prompt` the summary was written from, and the `output_schema` of a JSON summary, so the judge reads the summary as it was asked for and checks its sections. If the wait runs out, call `wait_judgement` with the error's `run_id` instead of judging again.

Parameters:

| Name             | Type                     | Description                                                                                                                                          | Default           |
| ---------------- | ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------- |
| `summary_run_id` | `str`                    | The id of a succeeded Summarize run.                                                                                                                 | *required*        |
| `timeout`        | `float`                  | Seconds to wait for the judge run. Defaults to 600.                                                                                                  | `DEFAULT_TIMEOUT` |
| `**arguments`    | `Unpack[JudgeArguments]` | start_judgement's arguments: checklist (required), prompt, output_schema, coverage_threshold, faithfulness_threshold, and folder_key or folder_path. | `{}`              |

Returns:

| Name        | Type        | Description                                                         |
| ----------- | ----------- | ------------------------------------------------------------------- |
| `Judgement` | `Judgement` | Whether the summary passed, its scores, and the ids of what failed. |

Raises:

| Type                           | Description                                                                     |
| ------------------------------ | ------------------------------------------------------------------------------- |
| `ValueError`                   | If the checklist or output schema cannot be read.                               |
| `SummarizationNotEnabledError` | If Summarize is turned off for the tenant.                                      |
| `SummarizationTimeoutError`    | If the judge run is still running after timeout.                                |
| `OperationFailedException`     | If the judge run failed.                                                        |
| `EnrichedException`            | If the API refuses the run; read the code with DocumentsProblem.from_exception. |

Examples:

```
from pathlib import Path

from uipath.platform import UiPath

sdk = UiPath()
prompt = Path("invoice-prompt.md").read_text()
summary = sdk.summarization.summarize(
    prompt=prompt, source_path="invoice.pdf", folder_path="Finance"
)
draft = sdk.summarization.draft_checklist(
    [summary.run_id], prompt=prompt, folder_path="Finance"
)
# Have a person review draft.checklist and add forbidden claims first.
judgement = sdk.summarization.judge(
    summary.run_id,
    checklist=draft.checklist,
    prompt=prompt,
    folder_path="Finance",
)
print(judgement.passed, judgement.scores, judgement.must_have_missed)
```

### judge_async

```
judge_async(
    summary_run_id, *, timeout=DEFAULT_TIMEOUT, **arguments
)
```

Asynchronously judge a finished summary against a checklist, and wait.

See `judge` for the arguments, return value, and errors.

### retrieve

```
retrieve(run_id, *, folder_key=None, folder_path=None)
```

Read a run's status, without waiting for it.

Parameters:

| Name          | Type  | Description               | Default                               |
| ------------- | ----- | ------------------------- | ------------------------------------- |
| `run_id`      | `str` | The run's id, from start. | *required*                            |
| `folder_key`  | \`str | None\`                    | The key of the folder the run is in.  |
| `folder_path` | \`str | None\`                    | The path of the folder the run is in. |

Returns:

| Name               | Type               | Description                        |
| ------------------ | ------------------ | ---------------------------------- |
| `SummarizationRun` | `SummarizationRun` | The run as the API reports it now. |

Raises:

| Type                      | Description                                   |
| ------------------------- | --------------------------------------------- |
| `ValueError`              | If both folder_key and folder_path are given. |
| `FolderNotFoundException` | If folder_path names no folder.               |

### retrieve_async

```
retrieve_async(
    run_id, *, folder_key=None, folder_path=None
)
```

Asynchronously read a run's status, without waiting for it.

See `retrieve` for the arguments and return value.

### retrieve_checklist_draft

```
retrieve_checklist_draft(
    run_id, *, folder_key=None, folder_path=None
)
```

Read the checklist a finished drafting run wrote, without waiting for it.

Parameters:

| Name          | Type  | Description                                        | Default                               |
| ------------- | ----- | -------------------------------------------------- | ------------------------------------- |
| `run_id`      | `str` | The drafting run's id, from start_checklist_draft. | *required*                            |
| `folder_key`  | \`str | None\`                                             | The key of the folder the run is in.  |
| `folder_path` | \`str | None\`                                             | The path of the folder the run is in. |

Returns:

| Name             | Type             | Description                                    |
| ---------------- | ---------------- | ---------------------------------------------- |
| `ChecklistDraft` | `ChecklistDraft` | The drafted checklist, for a person to review. |

Raises:

| Type                            | Description                  |
| ------------------------------- | ---------------------------- |
| `OperationNotCompleteException` | If the run is still running. |
| `OperationFailedException`      | If the run failed.           |

### retrieve_checklist_draft_async

```
retrieve_checklist_draft_async(
    run_id, *, folder_key=None, folder_path=None
)
```

Asynchronously read the checklist a finished drafting run wrote.

See `retrieve_checklist_draft` for the arguments, return value, and errors.

### retrieve_judgement

```
retrieve_judgement(
    run_id, *, folder_key=None, folder_path=None
)
```

Read the judgement of a finished judge run, without waiting for it.

Parameters:

| Name          | Type  | Description                               | Default                               |
| ------------- | ----- | ----------------------------------------- | ------------------------------------- |
| `run_id`      | `str` | The judge run's id, from start_judgement. | *required*                            |
| `folder_key`  | \`str | None\`                                    | The key of the folder the run is in.  |
| `folder_path` | \`str | None\`                                    | The path of the folder the run is in. |

Returns:

| Name        | Type        | Description                                                         |
| ----------- | ----------- | ------------------------------------------------------------------- |
| `Judgement` | `Judgement` | Whether the summary passed, its scores, and the ids of what failed. |

Raises:

| Type                            | Description                  |
| ------------------------------- | ---------------------------- |
| `OperationNotCompleteException` | If the run is still running. |
| `OperationFailedException`      | If the run failed.           |

### retrieve_judgement_async

```
retrieve_judgement_async(
    run_id, *, folder_key=None, folder_path=None
)
```

Asynchronously read the judgement of a finished judge run.

See `retrieve_judgement` for the arguments, return value, and errors.

### retrieve_result

```
retrieve_result(
    run_id, *, folder_key=None, folder_path=None
)
```

Read the summary of a finished Summarize run, without waiting for it.

Parameters:

| Name          | Type  | Description               | Default                               |
| ------------- | ----- | ------------------------- | ------------------------------------- |
| `run_id`      | `str` | The run's id, from start. | *required*                            |
| `folder_key`  | \`str | None\`                    | The key of the folder the run is in.  |
| `folder_path` | \`str | None\`                    | The path of the folder the run is in. |

Returns:

| Name      | Type      | Description                    |
| --------- | --------- | ------------------------------ |
| `Summary` | `Summary` | The summary and its citations. |

Raises:

| Type                            | Description                                   |
| ------------------------------- | --------------------------------------------- |
| `OperationNotCompleteException` | If the run is still running.                  |
| `OperationFailedException`      | If the run failed.                            |
| `ValueError`                    | If both folder_key and folder_path are given. |
| `FolderNotFoundException`       | If folder_path names no folder.               |

### retrieve_result_async

```
retrieve_result_async(
    run_id, *, folder_key=None, folder_path=None
)
```

Asynchronously read the summary of a finished Summarize run, without waiting for it.

See `retrieve_result` for the arguments, return value, and errors.

### start

```
start(
    *,
    prompt,
    source_path=None,
    document_id=None,
    attachment_id=None,
    output_format=SummaryFormat.MARKDOWN,
    output_schema=None,
    page_range=None,
    folder_key=None,
    folder_path=None,
)
```

Start a Summarize run on a document, without waiting for it.

Every call starts a new run. Read it with `wait` or `retrieve_result`.

Parameters:

| Name            | Type            | Description                                                                                                | Default                                                                                            |
| --------------- | --------------- | ---------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `prompt`        | `str`           | What the summary is for and what it covers. Markdown headings in the prompt become the summary's sections. | *required*                                                                                         |
| `source_path`   | \`str           | None\`                                                                                                     | A local file to summarize, uploaded first. Give one of source_path, document_id, or attachment_id. |
| `document_id`   | \`str           | None\`                                                                                                     | A document uploaded with upload.                                                                   |
| `attachment_id` | \`str           | UUID                                                                                                       | None\`                                                                                             |
| `output_format` | `SummaryFormat` | The summary's format. Defaults to Markdown.                                                                | `MARKDOWN`                                                                                         |
| `output_schema` | \`str           | Mapping[str, Any]                                                                                          | None\`                                                                                             |
| `page_range`    | \`str           | None\`                                                                                                     | The pages to summarize, for example 1-3,5.                                                         |
| `folder_key`    | \`str           | None\`                                                                                                     | The key of the folder to run in.                                                                   |
| `folder_path`   | \`str           | None\`                                                                                                     | The path of the folder to run in.                                                                  |

Returns:

| Name               | Type               | Description               |
| ------------------ | ------------------ | ------------------------- |
| `SummarizationRun` | `SummarizationRun` | The run that was started. |

Raises:

| Type                           | Description                                                                                 |
| ------------------------------ | ------------------------------------------------------------------------------------------- |
| `ValueError`                   | If the arguments do not make a valid run, or give both folder_key and folder_path.          |
| `FolderNotFoundException`      | If folder_path names no folder.                                                             |
| `SummarizationNotEnabledError` | If Summarize is turned off for the tenant.                                                  |
| `EnrichedException`            | If the API refuses the run; read its code and pointer with DocumentsProblem.from_exception. |

Examples:

```
from uipath.platform import UiPath

sdk = UiPath()
run = sdk.summarization.start(
    prompt="Who billed whom, and the total due.",
    source_path="invoice.pdf",
    folder_path="Finance",
)
summary = sdk.summarization.wait(run.run_id, folder_path="Finance")
```

### start_async

```
start_async(
    *,
    prompt,
    source_path=None,
    document_id=None,
    attachment_id=None,
    output_format=SummaryFormat.MARKDOWN,
    output_schema=None,
    page_range=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously start a Summarize run on a document, without waiting for it.

See `start` for the arguments, return value, and errors.

### start_checklist_draft

```
start_checklist_draft(
    run_ids,
    *,
    prompt=None,
    items=None,
    max_facts_per_slot=None,
    folder_key=None,
    folder_path=None,
)
```

Start drafting a checklist from finished Summarize runs, without waiting.

The drafter reads the runs' summaries and the document's pages, and writes the key facts and rubric a good summary meets. It writes no forbidden claims: a person adds those when reviewing the draft.

Parameters:

| Name                 | Type                      | Description                                                                                                 | Default                                                                                                                                                                                     |
| -------------------- | ------------------------- | ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `run_ids`            | `list[str]`               | One to five succeeded Summarize runs, all of the same document. More runs give the drafter more to compare. | *required*                                                                                                                                                                                  |
| `prompt`             | \`str                     | None\`                                                                                                      | The prompt the summaries were written from. The drafter takes its slots and rubric from it and places each fact under one of its Markdown headings. Without it, only key facts are drafted. |
| `items`              | \`Sequence\[ChecklistItem | Mapping[str, Any]\]                                                                                         | None\`                                                                                                                                                                                      |
| `max_facts_per_slot` | \`int                     | None\`                                                                                                      | How many facts the draft keeps for each item, 1 to 10, from its most telling values. Defaults to the drafter's 3.                                                                           |
| `folder_key`         | \`str                     | None\`                                                                                                      | The key of the folder the runs are in.                                                                                                                                                      |
| `folder_path`        | \`str                     | None\`                                                                                                      | The path of the folder the runs are in.                                                                                                                                                     |

Returns:

| Name               | Type               | Description                        |
| ------------------ | ------------------ | ---------------------------------- |
| `SummarizationRun` | `SummarizationRun` | The drafting run that was started. |

Raises:

| Type                           | Description                                                                                                                                                                        |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ValueError`                   | If there are no runs or more than five, an item has no id or text, repeats an id, or there are more than 60, or max_facts_per_slot isn't a whole number from 1 to 10.              |
| `SummarizationNotEnabledError` | If Summarize is turned off for the tenant.                                                                                                                                         |
| `EnrichedException`            | If the API refuses the run, for example run-not-found, run-not-final, or run-failed for one of the Summarize runs; read the code and pointer with DocumentsProblem.from_exception. |

### start_checklist_draft_async

```
start_checklist_draft_async(
    run_ids,
    *,
    prompt=None,
    items=None,
    max_facts_per_slot=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously start drafting a checklist from finished Summarize runs.

See `start_checklist_draft` for the arguments, return value, and errors.

### start_judgement

```
start_judgement(
    summary_run_id,
    *,
    checklist,
    prompt=None,
    output_schema=None,
    coverage_threshold=None,
    faithfulness_threshold=None,
    folder_key=None,
    folder_path=None,
)
```

Start judging a finished summary against a checklist, without waiting.

The judge reads the pages the Summarize run read, so the document is not uploaded or digitized again. Every call starts a new judge run.

Parameters:

| Name                     | Type        | Description                                        | Default                                                                                                                                                                       |
| ------------------------ | ----------- | -------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `summary_run_id`         | `str`       | The id of a succeeded Summarize run in the folder. | *required*                                                                                                                                                                    |
| `checklist`              | \`Checklist | Mapping[str, Any]\`                                | What a good summary says, never says, and how it is written, for example a reviewed draft_checklist result.                                                                   |
| `prompt`                 | \`str       | None\`                                             | The prompt the summary was written from. The judge reads the summary with it, and its Markdown headings become the sections the judge checks the summary's structure against. |
| `output_schema`          | \`str       | Mapping[str, Any]                                  | None\`                                                                                                                                                                        |
| `coverage_threshold`     | \`float     | None\`                                             | The coverage, from 0 to 1, a summary needs to pass. Defaults to the judge's own.                                                                                              |
| `faithfulness_threshold` | \`float     | None\`                                             | The faithfulness, from 0 to 1, a summary needs to pass. Defaults to the judge's own.                                                                                          |
| `folder_key`             | \`str       | None\`                                             | The key of the folder the Summarize run is in.                                                                                                                                |
| `folder_path`            | \`str       | None\`                                             | The path of the folder the Summarize run is in.                                                                                                                               |

Returns:

| Name               | Type               | Description                     |
| ------------------ | ------------------ | ------------------------------- |
| `SummarizationRun` | `SummarizationRun` | The judge run that was started. |

Raises:

| Type                           | Description                                                                                                                                                    |
| ------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ValueError`                   | If the checklist or output schema cannot be read.                                                                                                              |
| `SummarizationNotEnabledError` | If Summarize is turned off for the tenant.                                                                                                                     |
| `EnrichedException`            | If the API refuses the run, for example run-not-found, run-not-final, or run-failed for the Summarize run; read the code with DocumentsProblem.from_exception. |

### start_judgement_async

```
start_judgement_async(
    summary_run_id,
    *,
    checklist,
    prompt=None,
    output_schema=None,
    coverage_threshold=None,
    faithfulness_threshold=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously start judging a finished summary against a checklist.

See `start_judgement` for the arguments, return value, and errors.

### summarize

```
summarize(*, timeout=DEFAULT_TIMEOUT, **arguments)
```

Summarize a document: start a run, wait for it, and read its summary.

Takes `start`'s arguments, plus `timeout`. If the wait runs out, the run keeps going: catch `SummarizationTimeoutError` and call `wait` with its `run_id` instead of calling `summarize` again.

Parameters:

| Name          | Type                         | Description                                                                                                                                                           | Default           |
| ------------- | ---------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------- |
| `timeout`     | `float`                      | Seconds to wait for the run. Defaults to 600.                                                                                                                         | `DEFAULT_TIMEOUT` |
| `**arguments` | `Unpack[SummarizeArguments]` | start's arguments: prompt (required); one of source_path, document_id, or attachment_id; output_format, output_schema, and page_range; and folder_key or folder_path. | `{}`              |

Returns:

| Name      | Type      | Description                    |
| --------- | --------- | ------------------------------ |
| `Summary` | `Summary` | The summary and its citations. |

Raises:

| Type                           | Description                                                                                 |
| ------------------------------ | ------------------------------------------------------------------------------------------- |
| `ValueError`                   | If the arguments do not make a valid run, or give both folder_key and folder_path.          |
| `FolderNotFoundException`      | If folder_path names no folder.                                                             |
| `SummarizationNotEnabledError` | If Summarize is turned off for the tenant.                                                  |
| `SummarizationTimeoutError`    | If the run is still running after timeout.                                                  |
| `OperationFailedException`     | If the run failed.                                                                          |
| `EnrichedException`            | If the API refuses the run; read its code and pointer with DocumentsProblem.from_exception. |

Examples:

```
from uipath.platform import UiPath
from uipath.platform.errors import DocumentsProblem, EnrichedException
from uipath.platform.summarization import SummaryFormat

sdk = UiPath()
try:
    summary = sdk.summarization.summarize(
        prompt="Report the vendor and the invoice total.",
        source_path="invoice.pdf",
        output_format=SummaryFormat.JSON,
        output_schema={
            "type": "object",
            "properties": {
                "vendorName": {"type": "string"},
                "invoiceTotal": {"type": "number"},
            },
        },
        folder_path="Finance",
    )
except EnrichedException as e:
    problem = DocumentsProblem.from_exception(e)
    if problem is not None and problem.code == "settings-invalid":
        print(f"Fix {problem.pointer}: {problem.detail}")
    raise
print(summary.summary["vendorName"])
for citation in summary.citations:
    print(citation.path, citation.pages)
```

### summarize_async

```
summarize_async(*, timeout=DEFAULT_TIMEOUT, **arguments)
```

Asynchronously summarize a document: start a run, wait for it, and read its summary.

See `summarize` for the arguments, return value, and errors.

### upload

```
upload(source_path, *, folder_key=None, folder_path=None)
```

Upload a local file to the Documents API, to summarize by its `document_id`.

Upload once to summarize the same file several times. The upload is read from its folder only, and expires (see `expires_at`).

Parameters:

| Name          | Type  | Description                          | Default                              |
| ------------- | ----- | ------------------------------------ | ------------------------------------ |
| `source_path` | `str` | The file: a PDF, PNG, JPEG, or TIFF. | *required*                           |
| `folder_key`  | \`str | None\`                               | The key of the folder to upload to.  |
| `folder_path` | \`str | None\`                               | The path of the folder to upload to. |

Returns:

| Name               | Type               | Description                                |
| ------------------ | ------------------ | ------------------------------------------ |
| `UploadedDocument` | `UploadedDocument` | The uploaded document and its document_id. |

Raises:

| Type                      | Description                                   |
| ------------------------- | --------------------------------------------- |
| `ValueError`              | If both folder_key and folder_path are given. |
| `FolderNotFoundException` | If folder_path names no folder.               |

### upload_async

```
upload_async(
    source_path, *, folder_key=None, folder_path=None
)
```

Asynchronously upload a local file to the Documents API.

See `upload` for the arguments and return value.

### wait

```
wait(
    run_id,
    *,
    timeout=DEFAULT_TIMEOUT,
    folder_key=None,
    folder_path=None,
)
```

Wait for a Summarize run to finish, then read its summary.

Use it to read a run `start` began, or one a previous wait gave up on.

Parameters:

| Name          | Type    | Description                                        | Default                               |
| ------------- | ------- | -------------------------------------------------- | ------------------------------------- |
| `run_id`      | `str`   | The run's id, from start.                          | *required*                            |
| `timeout`     | `float` | Seconds to wait before giving up. Defaults to 600. | `DEFAULT_TIMEOUT`                     |
| `folder_key`  | \`str   | None\`                                             | The key of the folder the run is in.  |
| `folder_path` | \`str   | None\`                                             | The path of the folder the run is in. |

Returns:

| Name      | Type      | Description                    |
| --------- | --------- | ------------------------------ |
| `Summary` | `Summary` | The summary and its citations. |

Raises:

| Type                        | Description                                                                                      |
| --------------------------- | ------------------------------------------------------------------------------------------------ |
| `SummarizationTimeoutError` | If the run is still running after timeout. The run keeps going: wait for it again by its run_id. |
| `OperationFailedException`  | If the run failed.                                                                               |
| `ValueError`                | If both folder_key and folder_path are given.                                                    |
| `FolderNotFoundException`   | If folder_path names no folder.                                                                  |

### wait_async

```
wait_async(
    run_id,
    *,
    timeout=DEFAULT_TIMEOUT,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously wait for a Summarize run to finish, then read its summary.

See `wait` for the arguments, return value, and errors.

### wait_checklist_draft

```
wait_checklist_draft(
    run_id,
    *,
    timeout=DEFAULT_TIMEOUT,
    folder_key=None,
    folder_path=None,
)
```

Wait for a drafting run to finish, then read its checklist.

Parameters:

| Name          | Type    | Description                                        | Default                               |
| ------------- | ------- | -------------------------------------------------- | ------------------------------------- |
| `run_id`      | `str`   | The drafting run's id, from start_checklist_draft. | *required*                            |
| `timeout`     | `float` | Seconds to wait before giving up. Defaults to 600. | `DEFAULT_TIMEOUT`                     |
| `folder_key`  | \`str   | None\`                                             | The key of the folder the run is in.  |
| `folder_path` | \`str   | None\`                                             | The path of the folder the run is in. |

Returns:

| Name             | Type             | Description                                    |
| ---------------- | ---------------- | ---------------------------------------------- |
| `ChecklistDraft` | `ChecklistDraft` | The drafted checklist, for a person to review. |

Raises:

| Type                        | Description                                                                                      |
| --------------------------- | ------------------------------------------------------------------------------------------------ |
| `SummarizationTimeoutError` | If the run is still running after timeout. The run keeps going: wait for it again by its run_id. |
| `OperationFailedException`  | If the run failed.                                                                               |

### wait_checklist_draft_async

```
wait_checklist_draft_async(
    run_id,
    *,
    timeout=DEFAULT_TIMEOUT,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously wait for a drafting run to finish, then read its checklist.

See `wait_checklist_draft` for the arguments, return value, and errors.

### wait_judgement

```
wait_judgement(
    run_id,
    *,
    timeout=DEFAULT_TIMEOUT,
    folder_key=None,
    folder_path=None,
)
```

Wait for a judge run to finish, then read its judgement.

Parameters:

| Name          | Type    | Description                                        | Default                               |
| ------------- | ------- | -------------------------------------------------- | ------------------------------------- |
| `run_id`      | `str`   | The judge run's id, from start_judgement.          | *required*                            |
| `timeout`     | `float` | Seconds to wait before giving up. Defaults to 600. | `DEFAULT_TIMEOUT`                     |
| `folder_key`  | \`str   | None\`                                             | The key of the folder the run is in.  |
| `folder_path` | \`str   | None\`                                             | The path of the folder the run is in. |

Returns:

| Name        | Type        | Description                                                         |
| ----------- | ----------- | ------------------------------------------------------------------- |
| `Judgement` | `Judgement` | Whether the summary passed, its scores, and the ids of what failed. |

Raises:

| Type                        | Description                                                                                      |
| --------------------------- | ------------------------------------------------------------------------------------------------ |
| `SummarizationTimeoutError` | If the run is still running after timeout. The run keeps going: wait for it again by its run_id. |
| `OperationFailedException`  | If the run failed.                                                                               |

### wait_judgement_async

```
wait_judgement_async(
    run_id,
    *,
    timeout=DEFAULT_TIMEOUT,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously wait for a judge run to finish, then read its judgement.

See `wait_judgement` for the arguments, return value, and errors.

## SummarizationStatus

Bases: `str`, `Enum`

The statuses of a Documents API run, a closed set.

`Queued` and `Running` are in progress; `Succeeded` and `Failed` are final.

## SummarizeArguments

Bases: `TypedDict`

The arguments of `SummarizationService.start`, which `summarize` takes too.

See `start` for what each one means.

## Summary

Bases: `BaseModel`

The summary a successful Summarize run wrote, with its citations.

## SummaryAttribution

Bases: `BaseModel`

A region of the document that a cited claim was drawn from.

## SummaryBox

Bases: `BaseModel`

A rectangle on a page, origin top left, in the units of the page's DOM `Size`.

## SummaryCitation

Bases: `BaseModel`

One cited claim of a summary and the regions behind it.

A Markdown, HTML, or text summary cites a claim by its `[n]` marker, so `marker` is set. A JSON summary cites each field by its JSON Pointer (for example `/line_items/0/amount`), so `path` is set.

### pages

```
pages
```

The pages its regions are on, in order.

## SummaryFormat

Bases: `str`, `Enum`

The format a summary is written in.

### HTML

```
HTML = 'Html'
```

HTML, citing its claims with `[n]` markers.

### JSON

```
JSON = 'Json'
```

JSON, optionally following a JSON Schema, citing each field by its JSON Pointer.

### MARKDOWN

```
MARKDOWN = 'Markdown'
```

Markdown, citing its claims with `[n]` markers. The default.

### TEXT

```
TEXT = 'Text'
```

Plain text, citing its claims with `[n]` markers.

## UploadedDocument

Bases: `BaseModel`

A document uploaded to the Documents API, to summarize by its `document_id`.

An upload is read from the folder it was uploaded to only, and expires at `expires_at`.

## sections_from_prompt

```
sections_from_prompt(prompt)
```

The sections a Summarize prompt lays out, from its Markdown headings.

Each section is the path of headings above it: `## Totals` under `# Amounts` is `["Amounts", "Totals"]`. Headings in fenced code are skipped. The summary follows these headings, so the judge checks its structure against them and the drafter places each fact under one.

Parameters:

| Name     | Type  | Description                              | Default    |
| -------- | ----- | ---------------------------------------- | ---------- |
| `prompt` | `str` | The prompt the summary was written from. | *required* |

Returns:

| Type                | Description                                               |
| ------------------- | --------------------------------------------------------- |
| `list[SectionPath]` | List\[SectionPath\]: The sections, in the prompt's order. |
