Business Rules service for UiPath Platform.

Runs business rules: a rule deployed to Orchestrator, or, inside a debug session, the undeployed rule from the Studio project being debugged.

## BusinessRulesService

Service for running UiPath Business Rules.

Each call runs one input against a business rule, named like any other resource, and returns the decisions it produced. The service picks the endpoint from the run itself, so the caller never chooses one: inside a debug session the undeployed rule from the project being debugged runs, and otherwise the rule deployed to Orchestrator runs.

### cancel_evaluation_job

```
cancel_evaluation_job(job_id)
```

Stop a bulk evaluation job.

The service answers at once with the job still `running`; it stops shortly after, and its status then reads `cancelled`. Cancelling a cancelled job again returns it unchanged.

Parameters:

| Name     | Type  | Description                              | Default    |
| -------- | ----- | ---------------------------------------- | ---------- |
| `job_id` | `str` | The job's id, as the submit returned it. | *required* |

Returns:

| Name                        | Type                        | Description                             |
| --------------------------- | --------------------------- | --------------------------------------- |
| `BusinessRuleEvaluationJob` | `BusinessRuleEvaluationJob` | The job's status as the cancel left it. |

Raises:

| Type                | Description                                                                                                                                                                                                                      |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ValueError`        | If job_id is not a GUID.                                                                                                                                                                                                         |
| `EnrichedException` | 404 JOB_NOT_FOUND for a job the caller may not see; 409 JOB_NOT_CANCELLABLE once it has completed or failed; 403 FOLDER_FORBIDDEN when the caller may see it but neither submitted it nor may edit business rules in its folder. |

### cancel_evaluation_job_async

```
cancel_evaluation_job_async(job_id)
```

Asynchronously stop a bulk evaluation job.

See `cancel_evaluation_job()` for the arguments.

### create_or_upgrade

```
create_or_upgrade(
    name,
    *,
    file=None,
    dmn_xml=None,
    description=None,
    fail_if_exists=False,
    folder_key=None,
    folder_path=None,
)
```

Create a rule, or upload a new version of one, named by its name.

Send exactly one of `file` and `dmn_xml`. A `.uirule` archive goes up as it is; a `.dmn` file or inline DMN text is packed into an archive by the service. The service decides what happens and says so in the result's `change` field:

- The name is free: the rule is created at version 1.0.0 (`change` is `CREATED`).
- The name is taken: the upload is stored as a new version above the rule's highest, and unversioned callers get it from then on (`change` is `NEW_VERSION`).
- The rule already stores these bytes: nothing changes, so a retry is a safe no-op (`change` is `EXISTING_VERSION`).

Callers never send version numbers; the service picks them.

Parameters:

| Name             | Type   | Description                                                                                                  | Default                                                                                       |
| ---------------- | ------ | ------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------- |
| `name`           | `str`  | The rule's name, unique in its folder without regard to case.                                                | *required*                                                                                    |
| `file`           | \`str  | Path                                                                                                         | bytes                                                                                         |
| `dmn_xml`        | \`str  | None\`                                                                                                       | The DMN document inline, as text; an alternative to file.                                     |
| `description`    | \`str  | None\`                                                                                                       | Stored only when the rule is created; an upgrade keeps the rule's own. Edit it with update(). |
| `fail_if_exists` | `bool` | True makes the call create-only: a taken name is refused with 409 RULE_NAME_CONFLICT and nothing is written. | `False`                                                                                       |
| `folder_key`     | \`str  | None\`                                                                                                       | The key of the folder the rule lives in.                                                      |
| `folder_path`    | \`str  | None\`                                                                                                       | The path of the folder, looked up and sent as its key.                                        |

Returns:

| Name           | Type           | Description                                 |
| -------------- | -------------- | ------------------------------------------- |
| `BusinessRule` | `BusinessRule` | The rule as the grid reads it, plus change. |

Raises:

| Type                      | Description                                                                                                                                                                                                                                                                                                        |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ValueError`              | If the request is invalid or a required folder is missing.                                                                                                                                                                                                                                                         |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                                                                                                                                                                                                                                  |
| `EnrichedException`       | If the service refuses the upload. Notably 409 RULE_NAME_CONFLICT (with fail_if_exists), 409 RULE_SOLUTION_MANAGED (a solution installed the rule), 400 ARTEFACT_INVALID or DMN_INVALID (the engine's issues are in error.details.issues), and 424 VALIDATION_UNAVAILABLE (retryable: the engine gave no verdict). |

Examples:

```
from uipath.platform import UiPath

client = UiPath()

rule = client.business_rules.create_or_upgrade(
    "Loan Pricing", file="rules/loan-pricing.uirule", folder_path="Finance"
)
print(rule.change, rule.default_version.version)
```

### create_or_upgrade_async

```
create_or_upgrade_async(
    name,
    *,
    file=None,
    dmn_xml=None,
    description=None,
    fail_if_exists=False,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously create a rule, or upload a new version of one.

See `create_or_upgrade()` for the arguments and the outcomes.

### delete

```
delete(rule_key, *, folder_key=None, folder_path=None)
```

Delete a rule and every version it has.

The rule is soft-deleted: nothing is recoverable through the API afterwards, the name is free from this moment, and every read of the rule answers 404 from here on — deleting it again included.

Parameters:

| Name          | Type  | Description             | Default                                                |
| ------------- | ----- | ----------------------- | ------------------------------------------------------ |
| `rule_key`    | `str` | The rule's key, a GUID. | *required*                                             |
| `folder_key`  | \`str | None\`                  | The key of the folder the rule lives in.               |
| `folder_path` | \`str | None\`                  | The path of the folder, looked up and sent as its key. |

Raises:

| Type                      | Description                                                                                                    |
| ------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `ValueError`              | If rule_key is not a GUID or a required folder is missing.                                                     |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                              |
| `EnrichedException`       | 404 RULE_NOT_FOUND alike for an unknown key, an already deleted rule, and a rule that lives in another folder. |

### delete_async

```
delete_async(
    rule_key, *, folder_key=None, folder_path=None
)
```

Asynchronously delete a rule and every version it has.

See `delete()` for the arguments.

### download

```
download(
    rule_key,
    destination_path,
    *,
    version=None,
    folder_key=None,
    folder_path=None,
)
```

Download a rule version's `.uirule` archive to a local file.

Only rules in the Business Rules store have keys. A tenant whose rules are still served from Orchestrator answers 404 for every key; use `download_by_name()` there.

Parameters:

| Name               | Type  | Description             | Default                                                          |
| ------------------ | ----- | ----------------------- | ---------------------------------------------------------------- |
| `rule_key`         | `str` | The rule's key, a GUID. | *required*                                                       |
| `destination_path` | \`str | Path\`                  | The local file to write the archive to.                          |
| `version`          | \`str | None\`                  | The version to download; defaults to the rule's default version. |
| `folder_key`       | \`str | None\`                  | The key of the folder the rule lives in.                         |
| `folder_path`      | \`str | None\`                  | The path of the folder, looked up and sent as its key.           |

Returns:

| Name                   | Type                   | Description                      |
| ---------------------- | ---------------------- | -------------------------------- |
| `BusinessRuleDownload` | `BusinessRuleDownload` | The version that was downloaded. |

Raises:

| Type                      | Description                                                                                                 |
| ------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `ValueError`              | If rule_key is not a GUID or a required folder is missing.                                                  |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                           |
| `EnrichedException`       | 404 RULE_NOT_FOUND (unknown key, or the tenant's rules are not in the store yet) or RULE_VERSION_NOT_FOUND. |
| `RuntimeError`            | If fetching the archive from the signed link fails.                                                         |

Examples:

```
from uipath.platform import UiPath

client = UiPath()

link = client.business_rules.download(
    rule.key, "loan-pricing.uirule", folder_path="Finance"
)
print(link.version)
```

### download_async

```
download_async(
    rule_key,
    destination_path,
    *,
    version=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously download a rule version's `.uirule` archive.

See `download()` for the arguments.

### download_by_name

```
download_by_name(
    name,
    destination_path,
    *,
    version=None,
    folder_key=None,
    folder_path=None,
)
```

Download the file of the rule a folder knows by name.

Works whether the rule is in the Business Rules store or still served from Orchestrator. A store rule's file is a `.uirule` archive; one Orchestrator serves may be the DMN document itself, and its result may carry no `rule_key` and no `expires_at`.

A `businessRule` binding remaps `name` and the folder, as it does for `run()`.

Parameters:

| Name               | Type  | Description                              | Default                                                          |
| ------------------ | ----- | ---------------------------------------- | ---------------------------------------------------------------- |
| `name`             | `str` | The rule's name, compared ignoring case. | *required*                                                       |
| `destination_path` | \`str | Path\`                                   | The local file to write the rule's file to.                      |
| `version`          | \`str | None\`                                   | The version to download; defaults to the rule's default version. |
| `folder_key`       | \`str | None\`                                   | The key of the folder the rule lives in.                         |
| `folder_path`      | \`str | None\`                                   | The path of the folder, looked up and sent as its key.           |

Returns:

| Name                   | Type                   | Description                      |
| ---------------------- | ---------------------- | -------------------------------- |
| `BusinessRuleDownload` | `BusinessRuleDownload` | The version that was downloaded. |

Raises:

| Type                      | Description                                         |
| ------------------------- | --------------------------------------------------- |
| `ValueError`              | If name is blank or a required folder is missing.   |
| `FolderNotFoundException` | If no folder matches folder_path.                   |
| `EnrichedException`       | 404 RULE_NOT_FOUND or RULE_VERSION_NOT_FOUND.       |
| `RuntimeError`            | If fetching the archive from the signed link fails. |

### download_by_name_async

```
download_by_name_async(
    name,
    destination_path,
    *,
    version=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously download the file of the rule a folder knows by name.

See `download_by_name()` for the arguments.

### inline_evaluation_job_results

```
inline_evaluation_job_results(
    job_id, *, limit=None, continuation_token=None
)
```

List one page of an inline job's result lines, in input order.

Use it when the job's status carries no `results.items`: too many lines to embed, or not read in time. Results can be read for 7 days after the job was accepted (the service's default).

Parameters:

| Name                 | Type  | Description                              | Default                                                                                 |
| -------------------- | ----- | ---------------------------------------- | --------------------------------------------------------------------------------------- |
| `job_id`             | `str` | The job's id, as the submit returned it. | *required*                                                                              |
| `limit`              | \`int | None\`                                   | Lines per page; the service defaults to 1000, at most 5000.                             |
| `continuation_token` | \`str | None\`                                   | The previous page's continuation_token, for the page after it; omit for the first page. |

Returns:

| Type                                     | Description                                              |
| ---------------------------------------- | -------------------------------------------------------- |
| `PagedResult[BusinessRuleJobResultLine]` | PagedResult\[BusinessRuleJobResultLine\]: The page, with |
| `PagedResult[BusinessRuleJobResultLine]` | continuation_token set while another follows.            |

Raises:

| Type                | Description                                                                                                                                                                                                      |
| ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ValueError`        | If job_id is not a GUID, limit is below 1, or the service's next-page link carries no cursor.                                                                                                                    |
| `EnrichedException` | 404 JOB_NOT_FOUND; 409 JOB_RESULTS_IN_BUCKET for a bucket job, whose results are files in its output bucket; 400 INVALID_REQUEST for a limit over the service's maximum; 410 JOB_RESULTS_EXPIRED past retention. |

Examples:

```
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

### inline_evaluation_job_results_async

```
inline_evaluation_job_results_async(
    job_id, *, limit=None, continuation_token=None
)
```

Asynchronously list one page of an inline job's result lines.

See `inline_evaluation_job_results()` for the arguments.

### list

```
list(
    *,
    search=None,
    skip=0,
    top=25,
    order_by=None,
    order=None,
    folder_key=None,
    folder_path=None,
)
```

List one page of a folder's rules.

Parameters:

| Name          | Type  | Description                                          | Default                                                         |
| ------------- | ----- | ---------------------------------------------------- | --------------------------------------------------------------- |
| `search`      | \`str | None\`                                               | Infix match on the rule name or its description, ignoring case. |
| `skip`        | `int` | Rows before this page; defaults to 0, at most 10000. | `0`                                                             |
| `top`         | `int` | Page size; defaults to 25, at most 100.              | `25`                                                            |
| `order_by`    | \`str | None\`                                               | NAME or CREATION_TIME; the service defaults to NAME.            |
| `order`       | \`str | None\`                                               | ASC or DESC; the service defaults to ASC.                       |
| `folder_key`  | \`str | None\`                                               | The key of the folder whose rules are listed.                   |
| `folder_path` | \`str | None\`                                               | The path of the folder, looked up and sent as its key.          |

Returns:

| Type                        | Description                                                 |
| --------------------------- | ----------------------------------------------------------- |
| `PagedResult[BusinessRule]` | PagedResult\[BusinessRule\]: The page, with has_more saying |
| `PagedResult[BusinessRule]` | whether another follows.                                    |

Raises:

| Type                      | Description                                                               |
| ------------------------- | ------------------------------------------------------------------------- |
| `ValueError`              | If the paging arguments are out of range or a required folder is missing. |
| `FolderNotFoundException` | If no folder matches folder_path.                                         |
| `EnrichedException`       | If the service rejects the request.                                       |

### list_async

```
list_async(
    *,
    search=None,
    skip=0,
    top=25,
    order_by=None,
    order=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously list one page of a folder's rules.

See `list()` for the arguments.

### list_execution_summary

```
list_execution_summary(*, search=None)
```

List every rule that has run, once per folder it ran in, with counts.

Covers the folders where the caller may view business rules, so no folder is sent. Unpaginated. Not available to an external application acting as itself (S2S): the service needs a user.

Parameters:

| Name     | Type  | Description | Default                                                  |
| -------- | ----- | ----------- | -------------------------------------------------------- |
| `search` | \`str | None\`      | Infix match on the rule name, ignoring case and accents. |

Returns:

| Type                                 | Description                                                        |
| ------------------------------------ | ------------------------------------------------------------------ |
| `list[BusinessRuleExecutionSummary]` | List\[BusinessRuleExecutionSummary\]: One row per rule and folder; |
| `list[BusinessRuleExecutionSummary]` | empty when the caller may view none.                               |

Raises:

| Type                | Description                         |
| ------------------- | ----------------------------------- |
| `EnrichedException` | If the service rejects the request. |

### list_execution_summary_async

```
list_execution_summary_async(*, search=None)
```

Asynchronously list every rule that has run, with counts.

See `list_execution_summary()` for the arguments.

### list_executions

```
list_executions(
    rule_key,
    *,
    page_size=None,
    continuation_token=None,
    rule_version=None,
    results=None,
    started_from=None,
    started_to=None,
    folder_key=None,
    folder_path=None,
)
```

List one page of a rule's executions in one folder, newest first.

Not available to an external application acting as itself (S2S): the service needs a user.

Parameters:

| Name                 | Type  | Description             | Default                                                                                 |
| -------------------- | ----- | ----------------------- | --------------------------------------------------------------------------------------- |
| `rule_key`           | `str` | The rule's key, a GUID. | *required*                                                                              |
| `page_size`          | \`int | None\`                  | Rows per page; the service defaults to 200, at most 500.                                |
| `continuation_token` | \`str | None\`                  | The previous page's continuation_token, for the page after it; omit for the first page. |
| `rule_version`       | \`str | None\`                  | Only executions of this version, matched exactly.                                       |
| `results`            | \`str | list[str]               | None\`                                                                                  |
| `started_from`       | \`str | datetime                | None\`                                                                                  |
| `started_to`         | \`str | datetime                | None\`                                                                                  |
| `folder_key`         | \`str | None\`                  | The key of the folder the rule ran in.                                                  |
| `folder_path`        | \`str | None\`                  | The path of the folder, looked up and sent as its key.                                  |

Returns:

| Type                                 | Description                                          |
| ------------------------------------ | ---------------------------------------------------- |
| `PagedResult[BusinessRuleExecution]` | PagedResult\[BusinessRuleExecution\]: The page, with |
| `PagedResult[BusinessRuleExecution]` | continuation_token set while another follows.        |

Raises:

| Type                      | Description                                                                                                        |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `ValueError`              | If rule_key is not a GUID, page_size is out of range, a datetime has no timezone, or a required folder is missing. |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                                  |
| `EnrichedException`       | 403 FOLDER_FORBIDDEN when the caller may not view business rules in the folder.                                    |

Examples:

```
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

### list_executions_async

```
list_executions_async(
    rule_key,
    *,
    page_size=None,
    continuation_token=None,
    rule_version=None,
    results=None,
    started_from=None,
    started_to=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously list one page of a rule's executions in one folder.

See `list_executions()` for the arguments.

### list_versions

```
list_versions(
    rule_key,
    *,
    is_default=None,
    skip=0,
    top=25,
    order_by=None,
    order=None,
    folder_key=None,
    folder_path=None,
)
```

List one page of a rule's version history.

Parameters:

| Name          | Type   | Description                                          | Default                                                                         |
| ------------- | ------ | ---------------------------------------------------- | ------------------------------------------------------------------------------- |
| `rule_key`    | `str`  | The rule's key, a GUID.                              | *required*                                                                      |
| `is_default`  | \`bool | None\`                                               | True lists the default version alone, False every other one; omitted lists all. |
| `skip`        | `int`  | Rows before this page; defaults to 0, at most 10000. | `0`                                                                             |
| `top`         | `int`  | Page size; defaults to 25, at most 100.              | `25`                                                                            |
| `order_by`    | \`str  | None\`                                               | VERSION or CREATION_TIME; the service defaults to VERSION.                      |
| `order`       | \`str  | None\`                                               | ASC or DESC; the service defaults to DESC, the newest version first.            |
| `folder_key`  | \`str  | None\`                                               | The key of the folder the rule lives in.                                        |
| `folder_path` | \`str  | None\`                                               | The path of the folder, looked up and sent as its key.                          |

Returns:

| Type                               | Description                                                        |
| ---------------------------------- | ------------------------------------------------------------------ |
| `PagedResult[BusinessRuleVersion]` | PagedResult\[BusinessRuleVersion\]: The page, with has_more saying |
| `PagedResult[BusinessRuleVersion]` | whether another follows.                                           |

Raises:

| Type                      | Description                                                                                           |
| ------------------------- | ----------------------------------------------------------------------------------------------------- |
| `ValueError`              | If rule_key is not a GUID, the paging arguments are out of range, or a required folder is missing.    |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                     |
| `EnrichedException`       | 404 RULE_NOT_FOUND alike for an unknown key, a deleted rule, and a rule that lives in another folder. |

### list_versions_async

```
list_versions_async(
    rule_key,
    *,
    is_default=None,
    skip=0,
    top=25,
    order_by=None,
    order=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously list one page of a rule's version history.

See `list_versions()` for the arguments.

### retrieve

```
retrieve(rule_key, *, folder_key=None, folder_path=None)
```

Retrieve one rule by its key.

Parameters:

| Name          | Type  | Description             | Default                                                |
| ------------- | ----- | ----------------------- | ------------------------------------------------------ |
| `rule_key`    | `str` | The rule's key, a GUID. | *required*                                             |
| `folder_key`  | \`str | None\`                  | The key of the folder the rule lives in.               |
| `folder_path` | \`str | None\`                  | The path of the folder, looked up and sent as its key. |

Returns:

| Name           | Type           | Description                    |
| -------------- | -------------- | ------------------------------ |
| `BusinessRule` | `BusinessRule` | The rule as the grid reads it. |

Raises:

| Type                      | Description                                                                                           |
| ------------------------- | ----------------------------------------------------------------------------------------------------- |
| `ValueError`              | If rule_key is not a GUID or a required folder is missing.                                            |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                     |
| `EnrichedException`       | 404 RULE_NOT_FOUND alike for an unknown key, a deleted rule, and a rule that lives in another folder. |

### retrieve_async

```
retrieve_async(
    rule_key, *, folder_key=None, folder_path=None
)
```

Asynchronously retrieve one rule by its key.

See `retrieve()` for the arguments.

### retrieve_by_name

```
retrieve_by_name(
    name, *, folder_key=None, folder_path=None
)
```

Retrieve one rule by its name, as the folder knows it.

The rules list is searched for the name and the row matching it exactly, ignoring case, is returned.

A `businessRule` binding remaps `name` and the folder, as it does for `run()`, so both find the same rule.

Parameters:

| Name          | Type  | Description      | Default                                                |
| ------------- | ----- | ---------------- | ------------------------------------------------------ |
| `name`        | `str` | The rule's name. | *required*                                             |
| `folder_key`  | \`str | None\`           | The key of the folder the rule lives in.               |
| `folder_path` | \`str | None\`           | The path of the folder, looked up and sent as its key. |

Returns:

| Name           | Type           | Description                    |
| -------------- | -------------- | ------------------------------ |
| `BusinessRule` | `BusinessRule` | The rule as the grid reads it. |

Raises:

| Type                      | Description                                                                                                                                                 |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ValueError`              | If name is blank, a required folder is missing, or the folder holds more matches than the list can page through, so whether the rule exists cannot be told. |
| `LookupError`             | If the folder holds no rule with the name.                                                                                                                  |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                                                                           |
| `EnrichedException`       | If the service rejects the request.                                                                                                                         |

### retrieve_by_name_async

```
retrieve_by_name_async(
    name, *, folder_key=None, folder_path=None
)
```

Asynchronously retrieve one rule by its name.

See `retrieve_by_name()` for the arguments.

### retrieve_evaluation_job

```
retrieve_evaluation_job(job_id)
```

Retrieve a bulk evaluation job's status, and its results once finished.

No folder is sent: the job carries its own.

Parameters:

| Name     | Type  | Description                              | Default    |
| -------- | ----- | ---------------------------------------- | ---------- |
| `job_id` | `str` | The job's id, as the submit returned it. | *required* |

Returns:

| Name                        | Type                        | Description                                               |
| --------------------------- | --------------------------- | --------------------------------------------------------- |
| `BusinessRuleEvaluationJob` | `BusinessRuleEvaluationJob` | progress while it runs; stats                             |
|                             | `BusinessRuleEvaluationJob` | and results once completed_at is set; error if it failed. |

Raises:

| Type                | Description                                                                                     |
| ------------------- | ----------------------------------------------------------------------------------------------- |
| `ValueError`        | If job_id is not a GUID.                                                                        |
| `EnrichedException` | 404 JOB_NOT_FOUND alike for an unknown job, one past retention, and one the caller may not see. |

### retrieve_evaluation_job_async

```
retrieve_evaluation_job_async(job_id)
```

Asynchronously retrieve a bulk evaluation job.

See `retrieve_evaluation_job()` for the arguments.

### run

```
run(
    name,
    input_arguments,
    *,
    version=None,
    decision_names=None,
    folder_key=None,
    folder_path=None,
    caller=None,
    trace_context=None,
)
```

Run a business rule against one input.

Parameters:

| Name              | Type                       | Description                                                                                     | Default                                                                                                                               |
| ----------------- | -------------------------- | ----------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `name`            | `str`                      | The name of the business rule.                                                                  | *required*                                                                                                                            |
| `input_arguments` | `dict[str, Any]`           | The input to run, keyed by the rule's input names. Declared inputs absent from it bind to null. | *required*                                                                                                                            |
| `version`         | \`str                      | None\`                                                                                          | The rule version to run; defaults to the active version. Ignored on a debug run.                                                      |
| `decision_names`  | \`list[str]                | None\`                                                                                          | The decisions to evaluate; defaults to the whole model.                                                                               |
| `folder_key`      | \`str                      | None\`                                                                                          | The key of the folder the rule is deployed in.                                                                                        |
| `folder_path`     | \`str                      | None\`                                                                                          | The path of the folder the rule is deployed in. Looked up and sent as its key.                                                        |
| `caller`          | \`BusinessRuleCaller       | None\`                                                                                          | Who is running the rule, for the deployed run's audit. Fields left unset default to the current job's values. Ignored on a debug run. |
| `trace_context`   | \`BusinessRuleTraceContext | None\`                                                                                          | The trace to file the run's spans under. Defaults to the ambient trace: UIPATH_TRACE_ID and the current span.                         |

Which rule runs is decided in this order, first match winning:

1. `folder_key` or `folder_path` given: the rule deployed in that folder.
1. Inside a debug session (`UIPATH_PROJECT_ID` is set, or the job is rooted to a debug job) with a job key in `UIPATH_JOB_KEY`: the undeployed rule from the project being debugged. The service finds the project and its folders from the job's lineage.
1. Otherwise: the rule deployed in `UIPATH_FOLDER_KEY`, or else `UIPATH_FOLDER_PATH`.

A deployed run needs a folder key: `folder_key` is sent as is, and `folder_path` is looked up and sent as its key; the two are exclusive. A `businessRule` binding can remap `name` and the folder per environment; its folder then replaces `folder_key` or `folder_path`.

Returns:

| Name                    | Type                    | Description                           |
| ----------------------- | ----------------------- | ------------------------------------- |
| `BusinessRuleRunResult` | `BusinessRuleRunResult` | The decisions produced for the input. |

Raises:

| Type                      | Description                                                |
| ------------------------- | ---------------------------------------------------------- |
| `ValueError`              | If the request is invalid or a required folder is missing. |
| `FolderNotFoundException` | If no folder matches folder_path.                          |
| `EnrichedException`       | If the service rejects the request.                        |

Examples:

```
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

### run_async

```
run_async(
    name,
    input_arguments,
    *,
    version=None,
    decision_names=None,
    folder_key=None,
    folder_path=None,
    caller=None,
    trace_context=None,
)
```

Asynchronously run a business rule against one input.

Parameters:

| Name              | Type                       | Description                                                                                     | Default                                                                                                                               |
| ----------------- | -------------------------- | ----------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `name`            | `str`                      | The name of the business rule.                                                                  | *required*                                                                                                                            |
| `input_arguments` | `dict[str, Any]`           | The input to run, keyed by the rule's input names. Declared inputs absent from it bind to null. | *required*                                                                                                                            |
| `version`         | \`str                      | None\`                                                                                          | The rule version to run; defaults to the active version. Ignored on a debug run.                                                      |
| `decision_names`  | \`list[str]                | None\`                                                                                          | The decisions to evaluate; defaults to the whole model.                                                                               |
| `folder_key`      | \`str                      | None\`                                                                                          | The key of the folder the rule is deployed in.                                                                                        |
| `folder_path`     | \`str                      | None\`                                                                                          | The path of the folder the rule is deployed in. Looked up and sent as its key.                                                        |
| `caller`          | \`BusinessRuleCaller       | None\`                                                                                          | Who is running the rule, for the deployed run's audit. Fields left unset default to the current job's values. Ignored on a debug run. |
| `trace_context`   | \`BusinessRuleTraceContext | None\`                                                                                          | The trace to file the run's spans under. Defaults to the ambient trace: UIPATH_TRACE_ID and the current span.                         |

Returns:

| Name                    | Type                    | Description                           |
| ----------------------- | ----------------------- | ------------------------------------- |
| `BusinessRuleRunResult` | `BusinessRuleRunResult` | The decisions produced for the input. |

Raises:

| Type                      | Description                                                |
| ------------------------- | ---------------------------------------------------------- |
| `ValueError`              | If the request is invalid or a required folder is missing. |
| `FolderNotFoundException` | If no folder matches folder_path.                          |
| `EnrichedException`       | If the service rejects the request.                        |

### submit_evaluation_job

```
submit_evaluation_job(
    name,
    input_file,
    *,
    output_location=None,
    version=None,
    decision_names=None,
    caller=None,
    idempotency_key=None,
    folder_key=None,
    folder_path=None,
)
```

Start a bulk evaluation of a JSON Lines file in a storage bucket.

Each line of the file is one evaluation, carrying the rule's inputs by name. The job runs asynchronously: poll `retrieve_evaluation_job()` until `completed_at` is set, then read the result files from the output bucket. A `businessRule` binding remaps `name` and the folder, as it does for `run()`.

Parameters:

| Name              | Type                    | Description                                                                                | Default                                                                                                                                                                               |
| ----------------- | ----------------------- | ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`            | `str`                   | The name of the deployed rule to run.                                                      | *required*                                                                                                                                                                            |
| `input_file`      | `BusinessRuleJobFile`   | The input bucket's key (its GUID, not its id) and the file's path in it, no leading slash. | *required*                                                                                                                                                                            |
| `output_location` | \`BusinessRuleJobOutput | None\`                                                                                     | Where the results go: bucket_key defaults to the input's bucket, path (a folder in it) to business-rules/jobs/, and layout to perChunk, one file per chunk; single asks for one file. |
| `version`         | \`str                   | None\`                                                                                     | The rule version to run; defaults to the active version.                                                                                                                              |
| `decision_names`  | \`list[str]             | None\`                                                                                     | The decisions to evaluate; defaults to the whole model.                                                                                                                               |
| `caller`          | \`BusinessRuleCaller    | None\`                                                                                     | Who is submitting, for the execution audit. Fields left unset default to the current job's values.                                                                                    |
| `idempotency_key` | \`str                   | None\`                                                                                     | Sending the same key with the same request returns the existing job instead of starting another. Defaults to a new key per call, so a retried request never starts two jobs.          |
| `folder_key`      | \`str                   | None\`                                                                                     | The key of the folder the job runs in.                                                                                                                                                |
| `folder_path`     | \`str                   | None\`                                                                                     | The path of the folder, looked up and sent as its key.                                                                                                                                |

Returns:

| Name                        | Type                        | Description                             |
| --------------------------- | --------------------------- | --------------------------------------- |
| `BusinessRuleEvaluationJob` | `BusinessRuleEvaluationJob` | The job's id, status and creation time. |

Raises:

| Type                      | Description                                                                                                 |
| ------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `ValueError`              | If name is blank, input_file lacks a bucket key or a path, or a required folder is missing.                 |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                           |
| `EnrichedException`       | If the service refuses the job; notably 422 IDEMPOTENCY_KEY_REUSED for a key sent with a different request. |

Examples:

```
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

### submit_evaluation_job_async

```
submit_evaluation_job_async(
    name,
    input_file,
    *,
    output_location=None,
    version=None,
    decision_names=None,
    caller=None,
    idempotency_key=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously start a bulk evaluation of a file in a storage bucket.

See `submit_evaluation_job()` for the arguments.

### submit_inline_evaluation_job

```
submit_inline_evaluation_job(
    name,
    inputs,
    *,
    version=None,
    decision_names=None,
    caller=None,
    idempotency_key=None,
    folder_key=None,
    folder_path=None,
)
```

Start a bulk evaluation of inputs sent in the request.

No bucket is involved. The job runs asynchronously: poll `retrieve_evaluation_job()` until `completed_at` is set; its `results.items` then holds the result lines when they are few enough to carry there. A `businessRule` binding remaps `name` and the folder, as it does for `run()`.

Parameters:

| Name              | Type                             | Description                           | Default                                                                                                                                                                      |
| ----------------- | -------------------------------- | ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`            | `str`                            | The name of the deployed rule to run. | *required*                                                                                                                                                                   |
| `inputs`          | \`Sequence\[BusinessRuleJobInput | dict[str, Any]\]\`                    | At least one input. A dict is the rule's inputs by name; a BusinessRuleJobInput adds an id echoed on its result. An invalid input fails alone when the job runs.             |
| `version`         | \`str                            | None\`                                | The rule version to run; defaults to the active version.                                                                                                                     |
| `decision_names`  | \`list[str]                      | None\`                                | The decisions to evaluate; defaults to the whole model.                                                                                                                      |
| `caller`          | \`BusinessRuleCaller             | None\`                                | Who is submitting, for the execution audit. Fields left unset default to the current job's values.                                                                           |
| `idempotency_key` | \`str                            | None\`                                | Sending the same key with the same request returns the existing job instead of starting another. Defaults to a new key per call, so a retried request never starts two jobs. |
| `folder_key`      | \`str                            | None\`                                | The key of the folder the rule is deployed in.                                                                                                                               |
| `folder_path`     | \`str                            | None\`                                | The path of the folder, looked up and sent as its key.                                                                                                                       |

Returns:

| Name                        | Type                        | Description                             |
| --------------------------- | --------------------------- | --------------------------------------- |
| `BusinessRuleEvaluationJob` | `BusinessRuleEvaluationJob` | The job's id, status, creation time and |
|                             | `BusinessRuleEvaluationJob` | inputs_total.                           |

Raises:

| Type                      | Description                                                         |
| ------------------------- | ------------------------------------------------------------------- |
| `ValueError`              | If name is blank, inputs is empty, or a required folder is missing. |
| `FolderNotFoundException` | If no folder matches folder_path.                                   |
| `EnrichedException`       | If the service refuses the job.                                     |

Examples:

```
from uipath.platform import UiPath
from uipath.platform.business_rules import BusinessRuleJobInput

client = UiPath()

job = client.business_rules.submit_inline_evaluation_job(
    "Loan Pricing",
    [{"amount": 500}, BusinessRuleJobInput(id="loan-2", input={"amount": 5000})],
    folder_path="Finance",
)
```

### submit_inline_evaluation_job_async

```
submit_inline_evaluation_job_async(
    name,
    inputs,
    *,
    version=None,
    decision_names=None,
    caller=None,
    idempotency_key=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously start a bulk evaluation of inputs sent in the request.

See `submit_inline_evaluation_job()` for the arguments.

### update

```
update(
    rule_key,
    *,
    name,
    description=None,
    folder_key=None,
    folder_path=None,
)
```

Edit a rule's name and description.

A full replace of the two fields: a `description` left out is a description cleared, never one quietly kept. The rule's folder, its versions and its default version cannot be changed here.

Parameters:

| Name          | Type  | Description                                                       | Default                                                 |
| ------------- | ----- | ----------------------------------------------------------------- | ------------------------------------------------------- |
| `rule_key`    | `str` | The rule's key, a GUID.                                           | *required*                                              |
| `name`        | `str` | The rule's new name, unique in its folder without regard to case. | *required*                                              |
| `description` | \`str | None\`                                                            | The rule's new description; omitted or blank clears it. |
| `folder_key`  | \`str | None\`                                                            | The key of the folder the rule lives in.                |
| `folder_path` | \`str | None\`                                                            | The path of the folder, looked up and sent as its key.  |

Returns:

| Name           | Type           | Description                                   |
| -------------- | -------------- | --------------------------------------------- |
| `BusinessRule` | `BusinessRule` | The rule as the grid reads it after the edit. |

Raises:

| Type                      | Description                                                                                                                                                                                |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ValueError`              | If the request is invalid or a required folder is missing.                                                                                                                                 |
| `FolderNotFoundException` | If no folder matches folder_path.                                                                                                                                                          |
| `EnrichedException`       | 409 RULE_NAME_CONFLICT when another rule in the folder already carries the name, and 404 RULE_NOT_FOUND alike for an unknown key, a deleted rule, and a rule that lives in another folder. |

### update_async

```
update_async(
    rule_key,
    *,
    name,
    description=None,
    folder_key=None,
    folder_path=None,
)
```

Asynchronously edit a rule's name and description.

See `update()` for the arguments and the full-replace semantics.

### validate

```
validate(*, file=None, dmn_xml=None)
```

Check a DMN without evaluating or storing it, and list every problem.

Send exactly one of `file` and `dmn_xml`. The service runs the same checks an upload runs, so a DMN reported valid here is one `create_or_upgrade()` accepts. No folder is involved.

Parameters:

| Name      | Type  | Description | Default                                                   |
| --------- | ----- | ----------- | --------------------------------------------------------- |
| `file`    | \`str | Path        | bytes                                                     |
| `dmn_xml` | \`str | None\`      | The DMN document inline, as text; an alternative to file. |

Returns:

| Name                           | Type                           | Description                               |
| ------------------------------ | ------------------------------ | ----------------------------------------- |
| `BusinessRuleValidationResult` | `BusinessRuleValidationResult` | is_valid and the issues found;            |
|                                | `BusinessRuleValidationResult` | an invalid DMN is a result, not an error. |

Raises:

| Type                | Description                                                                                                                                                                        |
| ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ValueError`        | If neither or both of file and dmn_xml are given, or dmn_xml is blank.                                                                                                             |
| `EnrichedException` | When there was nothing to examine: 400 INVALID_REQUEST or NOT_A_DMN_FILE, 413 PAYLOAD_TOO_LARGE (over 5 MB), 503 EVALUATION_CAPACITY_EXHAUSTED (retryable) or 504 REQUEST_TIMEOUT. |

Examples:

```
from uipath.platform import UiPath

client = UiPath()

result = client.business_rules.validate(file="rules/loan-pricing.dmn")
for issue in result.issues:
    print(issue.code, issue.element_id, issue.message)
```

### validate_async

```
validate_async(*, file=None, dmn_xml=None)
```

Asynchronously check a DMN without evaluating or storing it.

See `validate()` for the arguments.
