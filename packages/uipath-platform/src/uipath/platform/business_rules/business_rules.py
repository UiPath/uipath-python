"""Models for the UiPath Business Rules service."""

import re
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..common._span_utils import _SpanUtils

_HEX_DIGITS = re.compile(r"^[0-9a-f]+$")


class BusinessRuleStatus(str, Enum):
    """The overall outcome of running a business rule against one input."""

    SUCCESS = "Success"
    PARTIAL_SUCCESS = "PartialSuccess"
    ALL_FAILED = "AllFailed"


class BusinessRuleCaller(BaseModel):
    """Who is running the rule, kept in the deployed run's execution audit.

    Each field defaults to the current job's value from the environment. This
    describes the calling resource, not the rule: ``folder_key`` here is the
    caller's folder, which can differ from the folder the rule runs in.
    """

    resource_key: Optional[str] = Field(
        default=None,
        description="The calling resource's key; for a process, its release key. Defaults to UIPATH_PROCESS_UUID.",
    )
    run_key: Optional[str] = Field(
        default=None,
        description="The calling run, such as its job key. Defaults to UIPATH_JOB_KEY.",
    )
    folder_key: Optional[str] = Field(
        default=None,
        description="The folder the calling resource runs in. Defaults to UIPATH_FOLDER_KEY.",
    )
    is_debug_run: Optional[bool] = Field(
        default=None,
        description=(
            "Whether the calling run is a debug session, such as a process debugged "
            "in Studio Web; such a run may have no resource key to send. This is "
            "about the caller, not the rule: the deployed rule still runs. Defaults "
            "to whether the current job is a debug session."
        ),
    )


class BusinessRuleTraceContext(BaseModel):
    """An existing trace to file the run's spans under.

    Optional on ``run()``: when omitted, the SDK takes the trace from
    ``UIPATH_TRACE_ID`` and the current span, as it does for every service.
    """

    trace_id: str = Field(
        description="The trace id: 32 hex characters, or a UUID with dashes."
    )
    parent_span_id: str = Field(
        description=(
            "The span the run's spans nest under: 16 hex characters, or a UUID "
            "whose last 16 are used."
        )
    )

    @field_validator("trace_id")
    @classmethod
    def _normalize_trace_id(cls, value: str) -> str:
        try:
            trace_id = _SpanUtils.normalize_trace_id(value.strip())
        except ValueError:
            raise ValueError("trace_id must be 32 hex characters or a UUID") from None
        _require_nonzero_hex(trace_id, "trace_id")
        return trace_id

    @field_validator("parent_span_id")
    @classmethod
    def _normalize_parent_span_id(cls, value: str) -> str:
        try:
            span_id = _SpanUtils.normalize_span_id(value.strip())
        except ValueError:
            raise ValueError(
                "parent_span_id must be 16 hex characters or a UUID"
            ) from None
        _require_nonzero_hex(span_id, "parent_span_id")
        return span_id

    def to_traceparent(self) -> str:
        """Return the W3C traceparent value for this context."""
        return f"00-{self.trace_id}-{self.parent_span_id}-01"


def _require_nonzero_hex(trace_part: str, field_name: str) -> None:
    # Checks _SpanUtils leaves out; W3C traceparent requires both.
    if not _HEX_DIGITS.match(trace_part):
        raise ValueError(f"{field_name} must contain only hex characters")
    if not trace_part.strip("0"):
        raise ValueError(f"{field_name} must not be all zeros")


class BusinessRuleChange(str, Enum):
    """What a create-or-upgrade upload did to the rule.

    The service decides this, never the caller: a free name is created at
    version 1.0.0, a taken name gets the upload stored as a new version above
    its highest, and a re-send of bytes the rule already stores changes
    nothing, so a retry can never undo a newer version.
    """

    CREATED = "CREATED"
    NEW_VERSION = "NEW_VERSION"
    EXISTING_VERSION = "EXISTING_VERSION"


class BusinessRuleTag(BaseModel):
    """One label or property on a rule, as Orchestrator's tag components show it."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    name: str = Field(default="", alias="name")
    display_name: Optional[str] = Field(default=None, alias="displayName")
    value: Optional[str] = Field(
        default=None, alias="value", description="Empty for a label."
    )
    display_value: Optional[str] = Field(
        default=None, alias="displayValue", description="Absent for a label."
    )


class BusinessRuleSolutionContext(BaseModel):
    """Which Solutions deployment installed the rule.

    Absent on a rule a user created. A rule with one refuses uploads with
    409 RULE_SOLUTION_MANAGED: the installing solution owns its versions.
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    deployment_key: Optional[str] = Field(default=None, alias="deploymentKey")
    resource_key: Optional[str] = Field(default=None, alias="resourceKey")


class BusinessRuleVersion(BaseModel):
    """One version of a deployed rule."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    key: Optional[str] = Field(default=None, alias="key")
    rule_key: Optional[str] = Field(default=None, alias="ruleKey")
    version: Optional[str] = Field(
        default=None,
        alias="version",
        description="The semantic version as written, e.g. 1.2.3.",
    )
    is_default: bool = Field(
        default=False,
        alias="isDefault",
        description="Whether unversioned callers get this version.",
    )
    is_active: bool = Field(default=False, alias="isActive")
    file_name: Optional[str] = Field(default=None, alias="fileName")
    size_bytes: Optional[int] = Field(default=None, alias="sizeBytes")
    creation_time: Optional[str] = Field(default=None, alias="creationTime")
    creator_user_key: Optional[str] = Field(default=None, alias="creatorUserKey")


class BusinessRule(BaseModel):
    """One deployed rule, as the folder's rules grid shows it.

    ``change`` is set only on the answer to a create-or-upgrade upload, naming
    what the upload did; every read leaves it unset.
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    key: Optional[str] = Field(default=None, alias="key")
    name: Optional[str] = Field(default=None, alias="name")
    description: Optional[str] = Field(default=None, alias="description")
    type: Optional[str] = Field(default=None, alias="type")
    folder_key: Optional[str] = Field(default=None, alias="folderKey")
    solution_context: Optional[BusinessRuleSolutionContext] = Field(
        default=None, alias="solutionContext"
    )
    default_version: Optional[BusinessRuleVersion] = Field(
        default=None,
        alias="defaultVersion",
        description="The version unversioned callers get.",
    )
    tags: List[BusinessRuleTag] = Field(default_factory=list, alias="tags")
    creation_time: Optional[str] = Field(default=None, alias="creationTime")
    creator_user_key: Optional[str] = Field(default=None, alias="creatorUserKey")
    last_modification_time: Optional[str] = Field(
        default=None, alias="lastModificationTime"
    )
    last_modifier_user_key: Optional[str] = Field(
        default=None, alias="lastModifierUserKey"
    )
    change: Optional[BusinessRuleChange] = Field(
        default=None,
        alias="change",
        description="What a create-or-upgrade upload did; unset on reads.",
    )


class BusinessRuleValidationIssue(BaseModel):
    """One problem the service found in a DMN."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    code: str = Field(default="", alias="code", description="E.g. ``DMN_ERROR``.")
    message: str = Field(default="", alias="message")
    element_id: Optional[str] = Field(
        default=None,
        alias="elementId",
        description="The element the problem is about, when it is about one.",
    )


class BusinessRuleValidationResult(BaseModel):
    """Whether a DMN would be accepted for evaluation, and if not, why."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    is_valid: bool = Field(alias="isValid")
    issues: List[BusinessRuleValidationIssue] = Field(
        default_factory=list, alias="issues"
    )


class BusinessRuleDownload(BaseModel):
    """Which rule version a download fetched, and the link it came from."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    rule_key: Optional[str] = Field(
        default=None,
        alias="ruleKey",
        description="Absent when the tenant's rules are still served from Orchestrator.",
    )
    name: Optional[str] = Field(
        default=None, alias="name", description="The name as stored."
    )
    version: Optional[str] = Field(default=None, alias="version")
    # Kept out of repr: the query string is the access grant.
    download_uri: Optional[str] = Field(default=None, alias="downloadUri", repr=False)
    expires_at: Optional[str] = Field(
        default=None,
        alias="expiresAt",
        description="When the link stops working; absent when the source states none.",
    )
    requires_auth: bool = Field(default=False, alias="requiresAuth")


class BusinessRuleExecutionSummary(BaseModel):
    """One rule as it has run in one folder, with execution counts by outcome."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    rule_key: Optional[str] = Field(default=None, alias="ruleKey")
    rule_name: Optional[str] = Field(
        default=None,
        alias="ruleName",
        description="The name at the rule's most recent execution in this folder.",
    )
    folder_key: Optional[str] = Field(default=None, alias="folderKey")
    folder_name: Optional[str] = Field(
        default=None, alias="folderName", description="The fully qualified name."
    )
    success_count: int = Field(default=0, alias="successCount")
    no_match_count: int = Field(default=0, alias="noMatchCount")
    error_count: int = Field(default=0, alias="errorCount")
    total_count: int = Field(default=0, alias="totalCount")
    version_count: int = Field(
        default=0,
        alias="versionCount",
        description="How many distinct versions ran in this folder.",
    )


class BusinessRuleExecutionIdentity(BaseModel):
    """Who ran an evaluation."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    type: Optional[str] = Field(
        default=None, alias="type", description="``User``, ``Robot`` or ``Service``."
    )
    key: Optional[str] = Field(
        default=None,
        alias="key",
        description="A user or robot id, or an application's client id.",
    )


class BusinessRuleExecutionCaller(BaseModel):
    """What invoked an evaluation, as the caller named it."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    type: Optional[str] = Field(default=None, alias="type")
    sub_type: Optional[str] = Field(default=None, alias="subType")
    resource_key: Optional[str] = Field(default=None, alias="resourceKey")
    run_key: Optional[str] = Field(default=None, alias="runKey")
    folder_key: Optional[str] = Field(default=None, alias="folderKey")
    is_debug_run: bool = Field(default=False, alias="isDebugRun")


class BusinessRuleExecution(BaseModel):
    """One recorded evaluation of a rule."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    instance_id: Optional[str] = Field(default=None, alias="instanceId")
    trace_id: Optional[str] = Field(
        default=None,
        alias="traceId",
        description="Absent when the evaluation recorded no spans.",
    )
    root_span_id: Optional[str] = Field(
        default=None, alias="rootSpanId", description="The business rule span."
    )
    rule_name: Optional[str] = Field(default=None, alias="ruleName")
    rule_version: Optional[str] = Field(default=None, alias="ruleVersion")
    result: Optional[str] = Field(
        default=None,
        alias="result",
        description="``Success``, ``NoMatch`` or ``Error``.",
    )
    started_time_utc: Optional[str] = Field(default=None, alias="startedTimeUtc")
    duration_ms: int = Field(default=0, alias="durationMs")
    identity: Optional[BusinessRuleExecutionIdentity] = Field(
        default=None, alias="identity"
    )
    caller: Optional[BusinessRuleExecutionCaller] = Field(default=None, alias="caller")
    input_count: int = Field(default=0, alias="inputCount")
    failed_count: int = Field(default=0, alias="failedCount")
    error_code: Optional[str] = Field(default=None, alias="errorCode")
    error_message: Optional[str] = Field(default=None, alias="errorMessage")


class _WireRuleList(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="ignore"
    )

    items: List[BusinessRule] = Field(default_factory=list)
    total_count: int = Field(default=0, alias="totalCount")


class _WireVersionList(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="ignore"
    )

    items: List[BusinessRuleVersion] = Field(default_factory=list)
    total_count: int = Field(default=0, alias="totalCount")


class _WireExecutionSummary(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="ignore"
    )

    rules: List[BusinessRuleExecutionSummary] = Field(default_factory=list)


class _WireExecutionPage(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="ignore"
    )

    instances: List[BusinessRuleExecution] = Field(default_factory=list)
    next_page: Optional[str] = Field(default=None, alias="nextPage")
    has_more_results: bool = Field(default=False, alias="hasMoreResults")


class BusinessRuleError(BaseModel):
    """A code/message pair describing an input-level or decision-level error."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    code: str = Field(default="", alias="code")
    message: str = Field(default="", alias="message")


class BusinessRuleDecision(BaseModel):
    """The result of evaluating a single decision."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    decision_name: str = Field(default="", alias="decisionName")
    outputs: Optional[Dict[str, Any]] = Field(default=None, alias="outputs")
    error: Optional[BusinessRuleError] = Field(default=None, alias="error")


class BusinessRuleRunResult(BaseModel):
    """The outcome of running a business rule against one input.

    The shape is the same for deployed and debug runs.
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
    )

    status: BusinessRuleStatus
    decisions: List[BusinessRuleDecision] = Field(default_factory=list)
    errors: List[BusinessRuleError] = Field(
        default_factory=list,
        description="Errors that failed the input as a whole; non-empty means nothing was evaluated.",
    )
    top_level_error: Optional[str] = Field(
        default=None,
        description="The request-level error code, if one was reported.",
    )
    business_rule_name: Optional[str] = Field(
        default=None, description="The deployed rule that ran, when reported."
    )
    version: Optional[str] = Field(
        default=None, description="The rule version that ran, when reported."
    )
    project_id: Optional[str] = Field(
        default=None,
        description="The Studio project the rule was read from, when it came from one.",
    )
    file_name: Optional[str] = Field(
        default=None,
        description="The rule file read from the project, when it came from one.",
    )


class _WireResult(BaseModel):
    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)

    decisions: Optional[List[BusinessRuleDecision]] = None
    errors: Optional[List[BusinessRuleError]] = None


class _WireResponse(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="ignore"
    )

    business_rule_name: Optional[str] = Field(default=None, alias="businessRuleName")
    version: Optional[str] = None
    project_id: Optional[str] = Field(default=None, alias="projectId")
    file_name: Optional[str] = Field(default=None, alias="fileName")
    error: Optional[BusinessRuleError] = None
    result: Optional[_WireResult] = None


class BusinessRuleJobInput(BaseModel):
    """One evaluation of an inline job: the rule's inputs, and an optional id.

    A plain dict passed to ``submit_inline_evaluation_job()`` is the rule's
    inputs with no id.
    """

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)

    input: Dict[str, Any] = Field(description="The rule's inputs by name.")
    id: Optional[str] = Field(
        default=None,
        description="1 to 200 characters, echoed on the result line.",
    )


class BusinessRuleJobStats(BaseModel):
    """A job's, or one result file's, inputs by outcome."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    submitted: int = Field(default=0, alias="submitted")
    succeeded: int = Field(default=0, alias="succeeded")
    failed: int = Field(default=0, alias="failed")
    not_evaluated: int = Field(
        default=0,
        alias="notEvaluated",
        description="Skipped because of an error in the job; can be submitted again.",
    )
    matched: Optional[int] = Field(
        default=None,
        alias="matched",
        description="Inputs where at least one rule matched; on the job's stats only.",
    )


class BusinessRuleJobProgress(BaseModel):
    """How far a running job has got."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    phase: Optional[str] = Field(
        default=None,
        alias="phase",
        description="``planning``, ``executing`` or ``finalizing``.",
    )
    percent: Optional[float] = Field(
        default=None,
        alias="percent",
        description="Absent until planning has finished.",
    )
    inputs_done: int = Field(default=0, alias="inputsDone")


class BusinessRuleJobFile(BaseModel):
    """The JSON Lines file a bucket job reads: a bucket and a path in it."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    bucket_key: Optional[str] = Field(
        default=None,
        alias="bucketKey",
        description="The bucket's key (its GUID, not its id).",
    )
    path: Optional[str] = Field(default=None, alias="path")


class BusinessRuleJobOutput(BaseModel):
    """Where a bucket job writes its results, and in what shape."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    bucket_key: Optional[str] = Field(
        default=None,
        alias="bucketKey",
        description="Defaults to the input's bucket.",
    )
    path: Optional[str] = Field(
        default=None,
        alias="path",
        description="The folder in the bucket; defaults to ``business-rules/jobs/``.",
    )
    layout: Optional[str] = Field(
        default=None,
        alias="layout",
        description="``perChunk`` (the default, one file per chunk) or ``single``.",
    )
    compression: Optional[str] = Field(
        default=None,
        alias="compression",
        description="Read only: present when the result files are compressed.",
    )


class BusinessRuleJobResultFile(BaseModel):
    """One result file a bucket job wrote, one per chunk of the input."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    path: Optional[str] = Field(
        default=None,
        alias="path",
        description="The file's full path in the results bucket; absent for a failed chunk.",
    )
    first_input: int = Field(default=0, alias="firstInput")
    status: Optional[str] = Field(
        default=None, alias="status", description="``completed`` or ``failed``."
    )
    stats: Optional[BusinessRuleJobStats] = Field(default=None, alias="stats")
    sha256: Optional[str] = Field(default=None, alias="sha256")
    reason: Optional[str] = Field(default=None, alias="reason")


class BusinessRuleJobResultOutput(BaseModel):
    """What the rule decided for one input of a job."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    decisions: List[BusinessRuleDecision] = Field(default_factory=list)


class BusinessRuleJobResultLine(BaseModel):
    """One input's result in an inline job."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    index: int = Field(
        default=0, alias="index", description="The input's position, from 0."
    )
    id: Optional[str] = Field(default=None, alias="id")
    status: Optional[str] = Field(default=None, alias="status")
    output: Optional[BusinessRuleJobResultOutput] = Field(default=None, alias="output")
    error: Optional[BusinessRuleError] = Field(default=None, alias="error")
    errors: List[BusinessRuleError] = Field(default_factory=list, alias="errors")


class BusinessRuleJobResults(BaseModel):
    """What a finished job wrote, and how to read it."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    kind: Optional[str] = Field(
        default=None, alias="kind", description="``bucket`` or ``inline``."
    )
    manifest_path: Optional[str] = Field(
        default=None,
        alias="manifestPath",
        description="Bucket only: the job's manifest.json, written last.",
    )
    files: List[BusinessRuleJobResultFile] = Field(
        default_factory=list,
        alias="files",
        description="Bucket only: one file per chunk, in input order.",
    )
    url: Optional[str] = Field(
        default=None,
        alias="url",
        description="Inline only: the results page, relative to the jobs collection.",
    )
    items: Optional[List[BusinessRuleJobResultLine]] = Field(
        default=None,
        alias="items",
        description=(
            "Inline only: every result line, when few enough to carry here; "
            "absent otherwise."
        ),
    )


class BusinessRuleEvaluationJob(BaseModel):
    """A bulk evaluation job.

    A submit fills ``job_id``, ``status`` and ``created_at`` (and, for an
    inline job, ``inputs_total``); ``retrieve_evaluation_job()`` fills the
    rest as the job gets there.
    """

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        extra="allow",
    )

    job_id: str = Field(alias="jobId")
    status: Optional[str] = Field(
        default=None,
        alias="status",
        description=(
            "``accepted``, ``running``, ``completed``, ``completedWithFailures``, "
            "``failed`` or ``cancelled``."
        ),
    )
    business_rule_name: Optional[str] = Field(default=None, alias="businessRuleName")
    version: Optional[str] = Field(default=None, alias="version")
    created_at: Optional[str] = Field(default=None, alias="createdAt")
    started_at: Optional[str] = Field(default=None, alias="startedAt")
    completed_at: Optional[str] = Field(
        default=None,
        alias="completedAt",
        description="When it finished, whichever way; absent until then.",
    )
    duration_ms: Optional[int] = Field(default=None, alias="durationMs")
    inputs_total: Optional[int] = Field(
        default=None,
        alias="inputsTotal",
        description="Inline submit only: how many inputs the service read.",
    )
    progress: Optional[BusinessRuleJobProgress] = Field(default=None, alias="progress")
    input: Optional[BusinessRuleJobFile] = Field(
        default=None, alias="input", description="Bucket jobs only."
    )
    output: Optional[BusinessRuleJobOutput] = Field(
        default=None, alias="output", description="Bucket jobs only."
    )
    stats: Optional[BusinessRuleJobStats] = Field(default=None, alias="stats")
    results: Optional[BusinessRuleJobResults] = Field(default=None, alias="results")
    error: Optional[BusinessRuleError] = Field(
        default=None,
        alias="error",
        description="Once failed: why the job could not run.",
    )


class _WireResultsPage(BaseModel):
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="ignore"
    )

    items: List[BusinessRuleJobResultLine] = Field(default_factory=list)
    next: Optional[str] = None
