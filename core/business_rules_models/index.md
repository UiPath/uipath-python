Models for the UiPath Business Rules service.

## BusinessRule

Bases: `BaseModel`

One deployed rule, as the folder's rules grid shows it.

`change` is set only on the answer to a create-or-upgrade upload, naming what the upload did; every read leaves it unset.

## BusinessRuleCaller

Bases: `BaseModel`

Who is running the rule, kept in the deployed run's execution audit.

Each field defaults to the current job's value from the environment. This describes the calling resource, not the rule: `folder_key` here is the caller's folder, which can differ from the folder the rule runs in.

## BusinessRuleChange

Bases: `str`, `Enum`

What a create-or-upgrade upload did to the rule.

The service decides this, never the caller: a free name is created at version 1.0.0, a taken name gets the upload stored as a new version above its highest, and a re-send of bytes the rule already stores changes nothing, so a retry can never undo a newer version.

## BusinessRuleDecision

Bases: `BaseModel`

The result of evaluating a single decision.

## BusinessRuleDownload

Bases: `BaseModel`

Which rule version a download fetched, and the link it came from.

## BusinessRuleError

Bases: `BaseModel`

A code/message pair describing an input-level or decision-level error.

## BusinessRuleEvaluationJob

Bases: `BaseModel`

A bulk evaluation job.

A submit fills `job_id`, `status` and `created_at` (and, for an inline job, `inputs_total`); `retrieve_evaluation_job()` fills the rest as the job gets there.

## BusinessRuleExecution

Bases: `BaseModel`

One recorded evaluation of a rule.

## BusinessRuleExecutionCaller

Bases: `BaseModel`

What invoked an evaluation, as the caller named it.

## BusinessRuleExecutionIdentity

Bases: `BaseModel`

Who ran an evaluation.

## BusinessRuleExecutionSummary

Bases: `BaseModel`

One rule as it has run in one folder, with execution counts by outcome.

## BusinessRuleJobFile

Bases: `BaseModel`

A bucket and a path in it: the JSON Lines file a bucket job reads.

## BusinessRuleJobInput

Bases: `BaseModel`

One evaluation of an inline job: the rule's inputs, and an optional id.

A plain dict passed to `submit_inline_evaluation_job()` is the rule's inputs with no id.

## BusinessRuleJobOutput

Bases: `BusinessRuleJobFile`

Where a bucket job writes its results, and in what shape.

`bucket_key` defaults to the input's bucket and `path`, a folder in it, to `business-rules/jobs/`.

## BusinessRuleJobProgress

Bases: `BaseModel`

How far a running job has got.

## BusinessRuleJobResultFile

Bases: `BaseModel`

One result file a bucket job wrote, one per chunk of the input.

## BusinessRuleJobResultLine

Bases: `BaseModel`

One input's result in an inline job.

## BusinessRuleJobResultOutput

Bases: `BaseModel`

What the rule decided for one input of a job.

## BusinessRuleJobResults

Bases: `BaseModel`

What a finished job wrote, and how to read it.

## BusinessRuleJobStats

Bases: `BaseModel`

A job's, or one result file's, inputs by outcome.

## BusinessRuleRunResult

Bases: `BaseModel`

The outcome of running a business rule against one input.

The shape is the same for deployed and debug runs.

## BusinessRuleSolutionContext

Bases: `BaseModel`

Which Solutions deployment installed the rule.

Absent on a rule a user created. A rule with one refuses uploads with 409 RULE_SOLUTION_MANAGED: the installing solution owns its versions.

## BusinessRuleStatus

Bases: `str`, `Enum`

The overall outcome of running a business rule against one input.

## BusinessRuleTag

Bases: `BaseModel`

One label or property on a rule, as Orchestrator's tag components show it.

## BusinessRuleTraceContext

Bases: `BaseModel`

An existing trace to file the run's spans under.

Optional on `run()`: when omitted, the SDK takes the trace from `UIPATH_TRACE_ID` and the current span, as it does for every service.

### to_traceparent

```
to_traceparent()
```

Return the W3C traceparent value for this context.

## BusinessRuleValidationIssue

Bases: `BaseModel`

One problem the service found in a DMN.

## BusinessRuleValidationResult

Bases: `BaseModel`

Whether a DMN would be accepted for evaluation, and if not, why.

## BusinessRuleVersion

Bases: `BaseModel`

One version of a deployed rule.
