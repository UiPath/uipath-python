"""Runtime for executing evaluation sets and runs, with support for parallel execution and resuming from checkpoints."""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from contextlib import contextmanager
from time import time
from typing import (
    Any,
    Awaitable,
    Iterable,
    Iterator,
    Tuple,
)

import coverage
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import (
    NonRecordingSpan,
    SpanContext,
    Status,
    StatusCode,
    TraceFlags,
    use_span,
)
from pydantic import BaseModel, ValidationError

from uipath._utils._dispose import dispose_all
from uipath._utils._managed_workspace import wrap_with_managed_workspace
from uipath.core.events import EventBus
from uipath.core.tracing import UiPathTraceManager
from uipath.runtime import (
    UiPathExecuteOptions,
    UiPathExecutionRuntime,
    UiPathRuntimeFactoryProtocol,
    UiPathRuntimeFactorySettings,
    UiPathRuntimeResult,
    UiPathRuntimeStatus,
    UiPathRuntimeStorageProtocol,
)
from uipath.runtime.errors import (
    UiPathBaseRuntimeError,
    UiPathErrorCategory,
    UiPathErrorContract,
)
from uipath.runtime.logging import UiPathRuntimeExecutionLogHandler
from uipath.runtime.schema import UiPathRuntimeSchema

from .._execution_context import ExecutionSpanCollector
from ..evaluators.base_evaluator import (
    BaseEvaluatorJustification,
    GenericBaseEvaluator,
)
from ..evaluators.binary_classification_evaluator import (
    BinaryClassificationEvaluator,
)
from ..evaluators.dataset_evaluator_factory import (
    build_dataset_evaluator,
    dataset_result_key,
    unique_aggregator_specs,
)
from ..evaluators.exact_match_evaluator import ExactMatchEvaluatorConfig
from ..evaluators.multiclass_classification_evaluator import (
    MulticlassClassificationEvaluator,
)
from ..evaluators.output_evaluator import OutputEvaluationCriteria
from ..helpers import get_agent_model
from ..mocks._cache_manager import CacheManager
from ..mocks._input_mocker import (
    generate_llm_input,
)
from ..mocks._mock_context import cache_manager_context
from ..mocks._mock_runtime import UiPathMockRuntime
from ..mocks._mocker import UiPathInputMockingError, format_exception_message
from ..mocks._simulation_model import (
    get_agent_max_tokens,
    simulation_model_settings,
)
from ..mocks._types import LLMMockingStrategy, MockingContext
from ..models import ErrorEvaluationResult, EvaluationResult
from ..models.evaluation_set import (
    EvaluationItem,
    EvaluationSet,
)
from ..models.models import (
    EvalItemResult,
    EvaluationResultDto,
    ScoreType,
    WorkloadExecution,
)
from ._exporters import (
    ExecutionLogsExporter,
    ExecutionSpanExporter,
    ExecutionSpanProcessor,
)
from ._input_files import check_file_inputs
from ._parallelization import execute_parallel
from ._spans import (
    configure_eval_set_run_span,
    configure_evaluation_span,
    load_execution_spans,
    save_execution_spans,
    set_evaluation_output_span_output,
)
from ._types import (
    EvaluationRuntimeException,
    UiPathEvalOutput,
    UiPathEvalRunExecutionOutput,
    UiPathEvalRunResult,
    UiPathEvalRunResultDto,
    convert_eval_execution_output_to_serializable,
)
from ._utils import apply_input_overrides
from .context import UiPathEvalContext
from .events import (
    EvalItemExceptionDetails,
    EvalRunCreatedEvent,
    EvalRunUpdatedEvent,
    EvalSetRunCreatedEvent,
    EvalSetRunUpdatedEvent,
    EvaluationEvents,
)

logger = logging.getLogger(__name__)


def _is_user_facing_error(exception: BaseException) -> bool:
    """Whether an exception is a correctly-reported workload failure.

    User-category errors (e.g. invalid input, business logic failures) are
    failures of the agent under evaluation, not eval infrastructure crashes,
    so they must not be flagged as runtime exceptions.
    """
    return (
        isinstance(exception, UiPathBaseRuntimeError)
        and exception.error_info.category == UiPathErrorCategory.USER
    )


def _expected_class(
    evaluator: GenericBaseEvaluator[Any, Any, Any], eval_item: EvaluationItem
) -> str | None:
    """The class a classification evaluator expects, or None for other evaluators."""
    if not isinstance(
        evaluator, (BinaryClassificationEvaluator, MulticlassClassificationEvaluator)
    ):
        return None
    criteria = eval_item.evaluation_criterias.get(evaluator.id)
    try:
        if criteria:
            return evaluator.evaluation_criteria_type(**criteria).expected_class
        default = evaluator.evaluator_config.default_evaluation_criteria
        return default.expected_class if default else None
    except ValidationError:
        return None


def compute_evaluator_scores(
    evaluation_set_results: list[UiPathEvalRunResult],
    evaluators: Iterable[GenericBaseEvaluator[Any, Any, Any]],
    evaluator_weights: dict[str, float] | None = None,
    default_weight: float = 1.0,
) -> tuple[float, dict[str, float]]:
    """Aggregate evaluation results with deduplication and weighted scoring.

    Steps:
    1. Flatten nested evaluation_set_results structure
    2. Deduplicate results by (datapoint_id, evaluator_name), averaging duplicates
    3. Reduce results per evaluator across all datapoints
    4. Compute final weighted score across evaluators

    Args:
        evaluation_set_results: The per-datapoint evaluation results
        evaluators: The evaluator instances. Each must have a `name` attribute
            and a `reduce_scores` method.
        evaluator_weights: Optional dict mapping evaluator names to weights
        default_weight: Default weight for evaluators not in evaluator_weights (default: 1.0)

    Returns:
        Tuple of (final_score, agg_metrics_per_evaluator)
        - final_score: Weighted average across evaluators
        - agg_metrics_per_evaluator: Dict mapping evaluator names to their reduced scores
    """
    if not evaluation_set_results:
        return 0.0, {}

    if evaluator_weights is None:
        evaluator_weights = {}

    evaluator_reducers: dict[str, GenericBaseEvaluator[Any, Any, Any]] = {
        e.name: e for e in evaluators
    }

    # Step 1: Flatten and group by (datapoint_id, evaluator_name) for deduplication
    grouped_by_datapoint_evaluator: defaultdict[
        str, defaultdict[str, list[EvaluationResultDto]]
    ] = defaultdict(lambda: defaultdict(list))

    for eval_run_result in evaluation_set_results:
        datapoint_id = eval_run_result.datapoint_key
        for eval_run_result_dto in eval_run_result.evaluation_run_results:
            evaluator_name = eval_run_result_dto.evaluator_name
            # Skip validation for line-by-line sub-results
            # These are individual line results that shouldn't be aggregated
            if eval_run_result_dto.is_line_result:
                continue
            if evaluator_name not in evaluator_reducers:
                known = sorted(evaluator_reducers.keys())
                raise ValueError(
                    f"Evaluator '{evaluator_name}' found in results for "
                    f"datapoint '{eval_run_result.evaluation_name}' but no matching evaluator "
                    f"instance was provided. Known evaluators: {known}"
                )
            grouped_by_datapoint_evaluator[datapoint_id][evaluator_name].append(
                eval_run_result_dto.result
            )

    # Step 2: Deduplicate by averaging same evaluator results for same datapoint
    dedup_results: list[tuple[str, str, EvaluationResultDto]] = []
    for datapoint_id, evaluators_dict in grouped_by_datapoint_evaluator.items():
        for evaluator_name, results_list in evaluators_dict.items():
            if results_list:
                avg_score = sum(r.score for r in results_list) / len(results_list)
                dedup_results.append(
                    (
                        datapoint_id,
                        evaluator_name,
                        EvaluationResultDto(
                            score=avg_score,
                            details=results_list[0].details,
                            missed_class=results_list[0].missed_class,
                        ),
                    )
                )

    # Step 3: Group by evaluator and reduce using the evaluator's reducer
    grouped_by_evaluator: defaultdict[str, list[EvaluationResultDto]] = defaultdict(
        list
    )
    for _datapoint_id, evaluator_name, dp_result in dedup_results:
        grouped_by_evaluator[evaluator_name].append(dp_result)

    agg_metrics_per_evaluator = {}
    for evaluator_name, results_list in grouped_by_evaluator.items():
        reducer = evaluator_reducers[evaluator_name].reduce_scores
        agg_metrics_per_evaluator[evaluator_name] = reducer(results_list)

    # Step 4: Calculate final weighted score
    if not agg_metrics_per_evaluator:
        return 0.0, {}

    total_weighted_score = 0.0
    total_weight = 0.0

    for evaluator_name, avg_score in agg_metrics_per_evaluator.items():
        weight = evaluator_weights.get(evaluator_name, default_weight)
        total_weighted_score += avg_score * weight
        total_weight += weight

    final_score = total_weighted_score / total_weight if total_weight > 0 else 0.0

    return final_score, agg_metrics_per_evaluator


def compute_dataset_evaluator_results(
    evaluation_set_results: list[UiPathEvalRunResult],
    evaluators: Iterable[GenericBaseEvaluator[Any, Any, Any]],
) -> dict[str, EvaluationResultDto]:
    """Run any dataset-level aggregators embedded in per-datapoint evaluator configs.

    Walks ``evaluators`` looking for any whose config carries an ``aggregators``
    list (currently only ExactMatch). For each aggregator spec, builds the
    corresponding dataset evaluator via the factory and runs it over the
    per-datapoint results that came from that source evaluator.

    Args:
        evaluation_set_results: Per-datapoint results from the run.
        evaluators: Per-datapoint evaluator instances that ran during this eval
            set. Their configs may carry ``aggregators`` lists.

    Returns:
        Dict keyed by `dataset_result_key()` (same scheme as the platform
        worker), with each value's ``details`` dumped to the camelCase wire
        shape. Exact-duplicate specs are deduped; aggregators whose source
        produced no results still emit a zeroed result.
    """
    # Deduplicate by (datapoint, evaluator) before aggregating, mirroring
    # compute_evaluator_scores. The partial-failure path (see _execute_eval's
    # except block) can emit a zero-score, details-less DTO for an evaluator
    # that already produced a real result on the success path; and an external
    # retry/resume can re-feed a datapoint. Without dedup those inflate
    # n_total/n_skipped and would double-count real matrix pairs. When a
    # datapoint has multiple DTOs for one evaluator, prefer the one whose
    # details parse into an expected/actual justification.
    latest_by_dp_eval: dict[tuple[str, str], EvaluationResultDto] = {}
    for eval_run_result in evaluation_set_results:
        datapoint_id = eval_run_result.datapoint_key
        for eval_run_result_dto in eval_run_result.evaluation_run_results:
            if eval_run_result_dto.is_line_result:
                continue
            dedup_key = (datapoint_id, eval_run_result_dto.evaluator_name)
            existing = latest_by_dp_eval.get(dedup_key)
            candidate = eval_run_result_dto.result
            # Keep the entry with a parseable justification over one without.
            if existing is not None and (
                BaseEvaluatorJustification.try_from(candidate.details) is None
                or BaseEvaluatorJustification.try_from(existing.details) is not None
            ):
                continue
            latest_by_dp_eval[dedup_key] = candidate

    results_by_evaluator: defaultdict[str, list[EvaluationResultDto]] = defaultdict(
        list
    )
    for (_dp_id, dedup_eval_name), dp_result in latest_by_dp_eval.items():
        results_by_evaluator[dedup_eval_name].append(dp_result)

    dataset_results: dict[str, EvaluationResultDto] = {}
    for evaluator in evaluators:
        # Aggregators currently only live on ExactMatch evaluator configs — the
        # per-datapoint match outcome (with expected/actual labels in the
        # justification) is exactly what the confusion matrix needs. Widen the
        # isinstance tuple if a future evaluator type grows an ``aggregators``
        # field.
        config = getattr(evaluator, "evaluator_config", None)
        if not isinstance(config, ExactMatchEvaluatorConfig):
            continue
        if not config.aggregators or not config.classes:
            continue
        source_name = config.name
        source_results = results_by_evaluator.get(source_name, [])
        specs = unique_aggregator_specs(config.aggregators)
        type_counts: dict[str, int] = defaultdict(int)
        for spec in specs:
            type_counts[spec.type] += 1
        for spec in specs:
            dataset_evaluator = build_dataset_evaluator(
                spec, source_name, config.classes
            )
            key = dataset_result_key(source_name, spec, type_counts[spec.type] > 1)
            result = dataset_evaluator.evaluate(source_results)
            details: str | dict[str, Any] | None
            if isinstance(result.details, BaseModel):
                # Same camelCase wire shape the platform worker ships.
                details = result.details.model_dump(by_alias=True, exclude_none=True)
            else:
                details = result.details
            dataset_results[key] = EvaluationResultDto(
                score=result.score, details=details
            )
    return dataset_results


class UiPathEvalRuntime:
    """Specialized runtime for evaluation runs, with access to the factory."""

    def __init__(
        self,
        context: UiPathEvalContext,
        factory: UiPathRuntimeFactoryProtocol,
        trace_manager: UiPathTraceManager,
        event_bus: EventBus,
    ):
        """Initialize the evaluation runtime."""
        self.context: UiPathEvalContext = context
        self.factory: UiPathRuntimeFactoryProtocol = factory
        self.event_bus: EventBus = event_bus
        self.trace_manager: UiPathTraceManager = trace_manager
        self.span_exporter: ExecutionSpanExporter = ExecutionSpanExporter()
        self.span_collector: ExecutionSpanCollector = ExecutionSpanCollector()

        # Span processor feeds both exporter and collector
        span_processor = ExecutionSpanProcessor(self.span_exporter, self.span_collector)
        self.trace_manager.tracer_span_processors.append(span_processor)
        self.trace_manager.tracer_provider.add_span_processor(span_processor)

        self.logs_exporter: ExecutionLogsExporter = ExecutionLogsExporter()
        logger.debug(
            f"EVAL RUNTIME INIT: job_id={context.job_id}, "
            f"eval_set_run_id={context.eval_set_run_id}"
        )
        self.execution_id = context.execution_id
        logger.debug(f"EVAL RUNTIME: execution_id set to: {self.execution_id}")
        self.coverage = coverage.Coverage(branch=True)

        self._storage: UiPathRuntimeStorageProtocol | None = None
        self._factory_settings: UiPathRuntimeFactorySettings | None = None
        self._factory_settings_loaded = False

    async def __aenter__(self) -> UiPathEvalRuntime:
        """Async context manager entry - initialize storage and start coverage if enabled."""
        if self.context.report_coverage:
            self.coverage.start()
        self._storage = await self.factory.get_storage()

        return self

    async def __aexit__(self, *args: Any) -> None:
        """Async context manager exit - stop coverage and clean up execution context."""
        if self.context.report_coverage:
            self.coverage.stop()
            self.coverage.report(include=["./*"], show_missing=True)

    async def get_schema(self) -> UiPathRuntimeSchema:
        """Get the runtime schema from context."""
        return self.context.runtime_schema

    async def _get_factory_settings(self) -> UiPathRuntimeFactorySettings | None:
        if not self._factory_settings_loaded:
            self._factory_settings = await self.factory.get_settings()
            self._factory_settings_loaded = True
        return self._factory_settings

    @contextmanager
    def _mocker_cache(self) -> Iterator[None]:
        # Create cache manager if enabled
        if self.context.enable_mocker_cache:
            cache_mgr = CacheManager()
            cache_manager_context.set(cache_mgr)
        try:
            yield
        finally:
            # Flush cache to disk at end of eval set and cleanup
            if self.context.enable_mocker_cache:
                cache_manager = cache_manager_context.get()
                if cache_manager is not None:
                    cache_manager.flush()
                cache_manager_context.set(None)

    async def initiate_evaluation(
        self,
    ) -> Tuple[
        EvaluationSet,
        list[GenericBaseEvaluator[Any, Any, Any]],
        Iterable[Awaitable[UiPathEvalRunResult]],
    ]:
        """Initiate the evaluation by publishing the create eval set run event and preparing the evaluation iterable."""
        # Validate that resume mode is not used with multiple evaluations
        if self.context.resume and len(self.context.evaluation_set.evaluations) > 1:
            raise ValueError(
                f"Resume mode is not supported with multiple evaluations. "
                f"Found {len(self.context.evaluation_set.evaluations)} evaluations in the set. "
                f"Please run with a single evaluation using --eval-ids to specify one evaluation."
            )

        factory_settings = await self._get_factory_settings()
        agent_type = factory_settings.agent_type if factory_settings else None

        await self.event_bus.publish(
            EvaluationEvents.CREATE_EVAL_SET_RUN,
            EvalSetRunCreatedEvent(
                execution_id=self.execution_id,
                entrypoint=self.context.entrypoint or "",
                eval_set_run_id=self.context.eval_set_run_id,
                eval_set_id=self.context.evaluation_set.id,
                no_of_evals=len(self.context.evaluation_set.evaluations),
                agent_type=agent_type,
                evaluators=self.context.evaluators,
            ),
        )

        return (
            self.context.evaluation_set,
            self.context.evaluators,
            (
                self._execute_eval(eval_item, self.context.evaluators)
                for eval_item in self.context.evaluation_set.evaluations
            ),
        )

    async def execute(self) -> UiPathRuntimeResult:
        """Execute the evaluation runtime."""
        logger.debug("=" * 80)
        logger.debug("EVAL RUNTIME: Starting evaluation execution")
        logger.debug(f"EVAL RUNTIME: Execution ID: {self.execution_id}")
        logger.debug(f"EVAL RUNTIME: Job ID: {self.context.job_id}")
        logger.debug(f"EVAL RUNTIME: Resume mode: {self.context.resume}")
        logger.debug("=" * 80)

        with self._mocker_cache():
            tracer = self.trace_manager.tracer_provider.get_tracer(__name__)

            # During resume, restore the parent "Evaluation Set Run" span context
            # This prevents creating duplicate eval set run spans across jobs
            eval_set_parent_span = await self._restore_parent_span(
                "eval_set_run", "Evaluation Set Run"
            )

            # Create "Evaluation Set Run" span or use restored parent context
            # NOTE: Do NOT set execution.id on this parent span, as the mixin in
            # UiPathExecutionBatchTraceProcessor propagates execution.id from parent
            # to child spans, which would overwrite the per-eval execution.id
            span_attributes: dict[str, str | bool] = {
                "span_type": "eval_set_run",
                "uipath.custom_instrumentation": True,
            }
            if self.context.eval_set_run_id:
                span_attributes["eval_set_run_id"] = self.context.eval_set_run_id

            eval_set_span_context_manager = (
                use_span(
                    eval_set_parent_span, end_on_exit=False
                )  # Don't end the remote span
                if eval_set_parent_span
                else tracer.start_as_current_span(
                    "Evaluation Set Run", attributes=span_attributes
                )
            )

            with eval_set_span_context_manager as span:
                await self._save_span_context_for_resume(
                    span, "eval_set_run", "Evaluation Set Run"
                )

                try:
                    (
                        evaluation_set,
                        evaluators,
                        evaluation_iterable,
                    ) = await self.initiate_evaluation()
                    workers = self.context.workers or 1
                    assert workers >= 1
                    eval_run_result_list: list[
                        UiPathEvalRunResult
                    ] = await execute_parallel(evaluation_iterable, workers)

                    results = UiPathEvalOutput(
                        evaluation_set_name=evaluation_set.name,
                        evaluation_set_results=eval_run_result_list,
                        evaluator_error_count=sum(
                            score.evaluator_failed
                            for eval_run_result in eval_run_result_list
                            for score in eval_run_result.evaluation_run_results
                        ),
                    )

                    # Compute evaluator averages using each evaluator's reducer
                    _, evaluator_averages = compute_evaluator_scores(
                        results.evaluation_set_results,
                        evaluators,
                    )

                    # Run dataset-level aggregators over the per-datapoint results.
                    results.dataset_evaluator_results = (
                        compute_dataset_evaluator_results(
                            results.evaluation_set_results,
                            evaluators,
                        )
                    )

                    # Configure span with output and metadata
                    await configure_eval_set_run_span(
                        span=span,
                        evaluator_averages=evaluator_averages,
                        execution_id=self.execution_id,
                        schema=await self.get_schema(),
                        success=True,
                    )

                    await self.event_bus.publish(
                        EvaluationEvents.UPDATE_EVAL_SET_RUN,
                        EvalSetRunUpdatedEvent(
                            execution_id=self.execution_id,
                            evaluator_scores=evaluator_averages,
                            success=True,
                        ),
                        wait_for_completion=False,
                    )

                    # Collect triggers from all evaluation runs (pass-through from inner runtime)
                    logger.debug("=" * 80)
                    logger.debug(
                        "EVAL RUNTIME: Collecting triggers from all evaluation runs"
                    )
                    all_triggers = []
                    for eval_run_result in results.evaluation_set_results:
                        if (
                            eval_run_result.agent_execution_output
                            and eval_run_result.agent_execution_output.result
                        ):
                            runtime_result = (
                                eval_run_result.agent_execution_output.result
                            )
                            if runtime_result.triggers:
                                all_triggers.extend(runtime_result.triggers)

                    if all_triggers:
                        logger.debug(
                            f"EVAL RUNTIME: ✅ Passing through {len(all_triggers)} trigger(s) to top-level result"
                        )
                        for i, trigger in enumerate(all_triggers, 1):
                            logger.debug(
                                f"EVAL RUNTIME: Pass-through trigger {i}: {trigger.model_dump(by_alias=True)}"
                            )
                    else:
                        logger.debug("EVAL RUNTIME: No triggers to pass through")
                    logger.debug("=" * 80)

                    # Determine overall status - propagate status from inner runtime
                    # This is critical for serverless executor to know to save state and suspend job
                    # A crashed agent fails its own evaluation, not the whole run
                    overall_status = UiPathRuntimeStatus.SUCCESSFUL
                    for eval_run_result in results.evaluation_set_results:
                        if (
                            eval_run_result.agent_execution_output
                            and eval_run_result.agent_execution_output.result
                        ):
                            inner_status = (
                                eval_run_result.agent_execution_output.result.status
                            )
                            if inner_status == UiPathRuntimeStatus.SUSPENDED:
                                overall_status = UiPathRuntimeStatus.SUSPENDED
                                logger.debug(
                                    "EVAL RUNTIME: Propagating SUSPENDED status from inner runtime"
                                )
                                break

                    result = UiPathRuntimeResult(
                        output={**results.model_dump(by_alias=True)},
                        status=overall_status,
                        triggers=all_triggers if all_triggers else None,
                    )
                    return result
                except Exception as e:
                    # Set span status to ERROR on exception
                    span.set_status(Status(StatusCode.ERROR, str(e)))

                    # Publish failure event for eval set run
                    await self.event_bus.publish(
                        EvaluationEvents.UPDATE_EVAL_SET_RUN,
                        EvalSetRunUpdatedEvent(
                            execution_id=self.execution_id,
                            evaluator_scores={},
                            success=False,
                        ),
                        wait_for_completion=False,
                    )
                    raise

    async def _execute_eval(
        self,
        eval_item: EvaluationItem,
        evaluators: list[GenericBaseEvaluator[Any, Any, Any]],
    ) -> UiPathEvalRunResult:
        execution_id = str(eval_item.id)

        tracer = self.trace_manager.tracer_provider.get_tracer(__name__)

        # During resume, restore the parent span context from the previous execution
        # This allows evaluators to be properly parented to the original "Evaluation" span
        parent_span = await self._restore_parent_span(eval_item.id, "Evaluation")

        # Create "Evaluation" span or use restored parent context
        # use_span() handles context management automatically (no manual attach/detach)
        span_context_manager = (
            use_span(parent_span, end_on_exit=False)  # Don't end the remote span
            if parent_span
            else tracer.start_as_current_span(
                "Evaluation",
                attributes={
                    "execution.id": execution_id,
                    "span_type": "evaluation",
                    "eval_item_id": eval_item.id,
                    "eval_item_name": eval_item.name,
                    "uipath.custom_instrumentation": True,
                },
            )
        )

        with span_context_manager as span:
            await self._save_span_context_for_resume(span, eval_item.id, "Evaluation")

            evaluation_run_results = UiPathEvalRunResult(
                evaluation_name=eval_item.name,
                evaluation_id=execution_id,
                evaluation_run_results=[],
            )

            try:
                try:
                    # Generate LLM-based input if input_mocking_strategy is defined
                    # The run is created also when that fails, so the failure is reported
                    try:
                        if eval_item.input_mocking_strategy:
                            eval_item = await self._generate_input_for_eval(eval_item)
                    finally:
                        # Only create eval run entry if NOT resuming from a checkpoint
                        # When resuming, the entry already exists from the suspend phase
                        # The progress reporter will load the eval_run_id from persisted state
                        if not self.context.resume:
                            await self.event_bus.publish(
                                EvaluationEvents.CREATE_EVAL_RUN,
                                EvalRunCreatedEvent(
                                    execution_id=execution_id,
                                    eval_item=eval_item,
                                ),
                            )
                    # Set agent model on the mocking strategy if not already set
                    mocking_strategy = eval_item.mocking_strategy
                    if (
                        mocking_strategy
                        and isinstance(mocking_strategy, LLMMockingStrategy)
                        and not mocking_strategy.model
                    ):
                        mocking_model = get_agent_model(self.context.runtime_schema)
                        if mocking_model:
                            mocking_strategy = mocking_strategy.model_copy(
                                update={
                                    "model": simulation_model_settings(
                                        mocking_model,
                                        get_agent_max_tokens(
                                            self.context.runtime_schema
                                        ),
                                    )
                                }
                            )

                    if not self.context.resume:
                        entrypoint = self.context.entrypoint or ""
                        check_file_inputs(
                            apply_input_overrides(
                                eval_item.inputs,
                                self.context.input_overrides or {},
                                eval_id=eval_item.id,
                            ),
                            (await self.get_schema()).input,
                            low_code=entrypoint.endswith(".json"),
                        )

                    agent_execution_output = await self.execute_runtime(
                        eval_item,
                        execution_id,
                        input_overrides=self.context.input_overrides,
                        mocking_context=MockingContext(
                            strategy=mocking_strategy,
                            name=eval_item.name,
                            inputs=eval_item.inputs,
                        ),
                        eval_set_run_id=self.context.eval_set_run_id,
                    )

                    logger.debug(
                        f"DEBUG: Workload execution result status: {agent_execution_output.result.status}"
                    )
                    logger.debug(
                        f"DEBUG: Workload execution result trigger: {agent_execution_output.result.trigger}"
                    )

                except Exception as e:
                    if self.context.verbose:
                        if isinstance(e, EvaluationRuntimeException):
                            spans = e.spans
                            logs = e.logs
                            execution_time = e.execution_time
                            loggable_error = e.root_exception
                        else:
                            spans = []
                            logs = []
                            execution_time = 0
                            loggable_error = e

                        error_info = UiPathErrorContract(
                            code="RUNTIME_SHUTDOWN_ERROR",
                            title="Runtime shutdown failed",
                            detail=f"Error: {str(loggable_error)}",
                            category=UiPathErrorCategory.UNKNOWN,
                        )
                        error_result = UiPathRuntimeResult(
                            status=UiPathRuntimeStatus.FAULTED,
                            error=error_info,
                        )
                        evaluation_run_results.agent_execution_output = (
                            convert_eval_execution_output_to_serializable(
                                UiPathEvalRunExecutionOutput(
                                    execution_time=execution_time,
                                    result=error_result,
                                    spans=spans,
                                    logs=logs,
                                )
                            )
                        )
                    raise

                # Check if execution was suspended (e.g., waiting for RPA job completion)
                if (
                    agent_execution_output.result.status
                    == UiPathRuntimeStatus.SUSPENDED
                ):
                    # For suspended executions, we don't run evaluators yet
                    # The serverless executor should save the triggers and resume later
                    logger.debug("=" * 80)
                    logger.debug(
                        f"🔴 EVAL RUNTIME: DETECTED SUSPENSION for eval '{eval_item.name}' (id: {eval_item.id})"
                    )
                    logger.debug("EVAL RUNTIME: Agent returned SUSPENDED status")

                    # Extract triggers from result
                    triggers = []
                    if agent_execution_output.result.trigger:
                        triggers.append(agent_execution_output.result.trigger)
                    if agent_execution_output.result.triggers:
                        triggers.extend(agent_execution_output.result.triggers)

                    logger.debug(
                        f"EVAL RUNTIME: Extracted {len(triggers)} trigger(s) from suspended execution"
                    )
                    for i, trigger in enumerate(triggers, 1):
                        logger.debug(
                            f"EVAL RUNTIME: Trigger {i}: {trigger.model_dump(by_alias=True)}"
                        )

                    logger.debug("=" * 80)

                    # IMPORTANT: Always include execution output with triggers when suspended
                    # This ensures triggers are visible in the output JSON for serverless executor
                    evaluation_run_results.agent_execution_output = (
                        convert_eval_execution_output_to_serializable(
                            agent_execution_output
                        )
                    )

                    # DO NOT update evalRun status when suspended!
                    # The evalRun should remain in IN_PROGRESS state until the agent completes
                    # and evaluators run. When the execution resumes, the evaluators will run
                    # and the evalRun will be properly updated with results.
                    logger.debug(
                        "EVAL RUNTIME: Skipping evalRun update - keeping status as IN_PROGRESS until resume"
                    )

                    # Return partial results with trigger information
                    # The evaluation will be completed when resumed
                    return evaluation_run_results

                if self.context.verbose:
                    evaluation_run_results.agent_execution_output = (
                        convert_eval_execution_output_to_serializable(
                            agent_execution_output
                        )
                    )
                evaluation_item_results: list[EvalItemResult] = []

                for evaluator in evaluators:
                    if evaluator.id not in eval_item.evaluation_criterias:
                        # Skip!
                        continue
                    evaluation_result = await self._score_with_evaluator(
                        evaluator, agent_execution_output, eval_item
                    )

                    scored = [evaluation_result]
                    # Check if this is a line-by-line evaluation result
                    if hasattr(evaluation_result, "_line_by_line_results"):
                        line_by_line_container = evaluation_result._line_by_line_results

                        # Store each line result as a separate entry
                        for (
                            line_number,
                            line_result,
                        ) in line_by_line_container.line_results:
                            scored.append(line_result)
                            line_dto_result = (
                                EvaluationResultDto.from_evaluation_result(line_result)
                            )

                            # Add line number to the evaluator name for identification
                            line_evaluator_name = (
                                f"{evaluator.name} (Line {line_number})"
                            )

                            evaluation_run_results.evaluation_run_results.append(
                                UiPathEvalRunResultDto(
                                    evaluator_name=line_evaluator_name,
                                    result=line_dto_result,
                                    evaluator_id=f"{evaluator.id}_line_{line_number}",
                                    is_line_result=True,
                                )
                            )

                    # Store the aggregated result
                    dto_result = EvaluationResultDto.from_evaluation_result(
                        evaluation_result
                    )
                    if evaluation_result.score_type == ScoreType.ERROR:
                        dto_result.missed_class = _expected_class(evaluator, eval_item)

                    evaluation_run_results.evaluation_run_results.append(
                        UiPathEvalRunResultDto(
                            evaluator_name=evaluator.name,
                            result=dto_result,
                            evaluator_id=evaluator.id,
                            # A failed agent is not an evaluator error.
                            evaluator_failed=agent_execution_output.result.status
                            != UiPathRuntimeStatus.FAULTED
                            and any(r.score_type == ScoreType.ERROR for r in scored),
                        )
                    )
                    evaluation_item_results.append(
                        EvalItemResult(
                            evaluator_id=evaluator.id,
                            result=evaluation_result,
                        )
                    )

                exception_details = None
                agent_output = agent_execution_output.result.output
                if agent_execution_output.result.status == UiPathRuntimeStatus.FAULTED:
                    error = agent_execution_output.result.error
                    if error is not None:
                        # we set the exception details for the run event
                        # Convert error contract to exception
                        error_exception = Exception(
                            f"{error.title}: {error.detail} (code: {error.code})"
                        )
                        exception_details = EvalItemExceptionDetails(
                            exception=error_exception
                        )
                        agent_output = error.model_dump()

                await self.event_bus.publish(
                    EvaluationEvents.UPDATE_EVAL_RUN,
                    EvalRunUpdatedEvent(
                        execution_id=execution_id,
                        eval_item=eval_item,
                        eval_results=evaluation_item_results,
                        success=not agent_execution_output.result.error,
                        agent_output=agent_output,
                        agent_execution_time=agent_execution_output.execution_time,
                        spans=agent_execution_output.spans,
                        logs=agent_execution_output.logs,
                        exception_details=exception_details,
                    ),
                    wait_for_completion=False,
                )

            except Exception as e:
                root_exception: Exception = (
                    e.root_exception if isinstance(e, EvaluationRuntimeException) else e
                )
                exception_details = EvalItemExceptionDetails(
                    exception=root_exception,
                    runtime_exception=not _is_user_facing_error(root_exception),
                )

                scored_ids = {
                    dto.evaluator_id
                    for dto in evaluation_run_results.evaluation_run_results
                }
                for evaluator in evaluators:
                    if (
                        evaluator.id not in eval_item.evaluation_criterias
                        or evaluator.id in scored_ids
                    ):
                        continue
                    evaluation_run_results.evaluation_run_results.append(
                        UiPathEvalRunResultDto(
                            evaluator_name=evaluator.name,
                            evaluator_id=evaluator.id,
                            result=EvaluationResultDto(
                                score=0,
                                missed_class=_expected_class(evaluator, eval_item),
                            ),
                        )
                    )

                eval_run_updated_event = EvalRunUpdatedEvent(
                    execution_id=execution_id,
                    eval_item=eval_item,
                    eval_results=[],
                    success=False,
                    agent_output={},
                    agent_execution_time=0.0,
                    exception_details=exception_details,
                    spans=[],
                    logs=[],
                )
                if isinstance(e, EvaluationRuntimeException):
                    eval_run_updated_event.spans = e.spans
                    eval_run_updated_event.logs = e.logs

                await self.event_bus.publish(
                    EvaluationEvents.UPDATE_EVAL_RUN,
                    eval_run_updated_event,
                    wait_for_completion=False,
                )
            # Configure span with output and metadata
            await configure_evaluation_span(
                span=span,
                evaluation_run_results=evaluation_run_results,
                execution_id=execution_id,
                input_data=eval_item.inputs,
                agent_execution_output=agent_execution_output
                if "agent_execution_output" in locals()
                else None,
            )

            return evaluation_run_results

    async def _generate_input_for_eval(
        self,
        eval_item: EvaluationItem,
    ) -> EvaluationItem:
        """Use LLM to generate a mock input for an evaluation item."""
        expected_output = (
            getattr(eval_item, "evaluation_criterias", None)
            or getattr(eval_item, "expected_output", None)
            or {}
        )
        # Set agent model on the input mocking strategy if not already set
        input_strategy = eval_item.input_mocking_strategy
        # If input strategy does not specify a model, extract it
        if input_strategy and not input_strategy.model:
            input_generation_model = get_agent_model(self.context.runtime_schema)
            if input_generation_model:
                input_strategy = input_strategy.model_copy(
                    update={
                        "model": simulation_model_settings(
                            input_generation_model,
                            get_agent_max_tokens(self.context.runtime_schema),
                        )
                    }
                )

        generated_input = await generate_llm_input(
            input_strategy,
            (await self.get_schema()).input,
            expected_behavior=eval_item.expected_agent_behavior or "",
            expected_output=expected_output,
        )
        # model_copy(update=...) skips validation, so a malformed generated input
        # would only surface later as an opaque MockingContext error. Re-validate
        # through the model instead and report it as an input-mocking failure.
        try:
            updated_eval_item = type(eval_item).model_validate(
                {**eval_item.model_dump(by_alias=True), "inputs": generated_input}
            )
        except ValidationError as e:
            raise UiPathInputMockingError(
                "Simulated input does not match the evaluation item schema: "
                f"{format_exception_message(e)}"
            ) from e
        return updated_eval_item

    def _get_and_clear_execution_data(
        self, execution_id: str
    ) -> tuple[list[ReadableSpan], list[logging.LogRecord]]:
        spans = self.span_exporter.get_spans(execution_id)
        self.span_exporter.clear(execution_id)
        self.span_collector.clear(execution_id)

        logs = self.logs_exporter.get_logs(execution_id)
        self.logs_exporter.clear(execution_id)

        return spans, logs

    async def execute_runtime(
        self,
        eval_item: EvaluationItem,
        execution_id: str,
        input_overrides: dict[str, Any] | None = None,
        mocking_context: MockingContext | None = None,
        eval_set_run_id: str | None = None,
    ) -> UiPathEvalRunExecutionOutput:
        """Execute the runtime for a single evaluation item, with support for input overrides and capturing spans/logs for error handling."""
        log_handler = self._setup_execution_logging(execution_id)
        attributes: dict[str, Any] = {
            "evalId": eval_item.id,
            "span_type": "eval",
            "uipath.custom_instrumentation": True,
        }

        # Create a new runtime with runtime_id for this eval execution.
        # Use eval_item.id to maintain consistent thread_id across suspend and resume.
        # This ensures checkpoints can be found when resuming from suspended state.
        runtime_id = eval_item.id

        eval_runtime = None
        failure: BaseException | None = None
        result: UiPathRuntimeResult | None = None
        try:
            eval_runtime = await self.factory.new_runtime(
                entrypoint=self.context.entrypoint or "",
                runtime_id=runtime_id,
            )
            eval_runtime = await wrap_with_managed_workspace(
                eval_runtime,
                factory=self.factory,
                settings=await self._get_factory_settings(),
                runtime_id=runtime_id,
                job_id=self.context.job_id,
            )

            delegate = eval_runtime
            if mocking_context:
                delegate = UiPathMockRuntime(
                    delegate=eval_runtime,
                    mocking_context=mocking_context,
                    span_collector=self.span_collector,
                    execution_id=execution_id,
                    eval_set_run_id=eval_set_run_id,
                )

            execution_runtime = UiPathExecutionRuntime(
                delegate=delegate,
                trace_manager=self.trace_manager,
                log_handler=log_handler,
                execution_id=execution_id,
                span_attributes=attributes,
            )

            start_time = time()
            try:
                # Apply input overrides to inputs if configured
                inputs_with_overrides = apply_input_overrides(
                    eval_item.inputs,
                    input_overrides or {},
                    eval_id=eval_item.id,
                )

                # In resume mode, pass None as input
                # The UiPathResumableRuntime wrapper will automatically:
                # 1. Fetch triggers from storage
                # 2. Read resume data via trigger_manager.read_trigger()
                # 3. Build resume map: {interrupt_id: resume_data}
                # 4. Pass this map to the delegate runtime
                if self.context.resume:
                    logger.debug(f"Resuming evaluation {eval_item.id}")
                    input = input_overrides if self.context.job_id is None else None
                else:
                    input = inputs_with_overrides

                # Always pass UiPathExecuteOptions explicitly for consistency with debug flow
                options = UiPathExecuteOptions(resume=self.context.resume)
                result = await execution_runtime.execute(
                    input=input,
                    options=options,
                )

                # Log suspend status if applicable
                if result.status == UiPathRuntimeStatus.SUSPENDED:
                    logger.debug(f"Evaluation {eval_item.id} suspended")

            except Exception as e:
                end_time = time()
                spans, logs = self._get_and_clear_execution_data(execution_id)

                raise EvaluationRuntimeException(
                    spans=spans,
                    logs=logs,
                    root_exception=e,
                    execution_time=end_time - start_time,
                ) from e

            end_time = time()
            spans, logs = self._get_and_clear_execution_data(execution_id)

            if result is None:
                raise ValueError("Execution result cannot be None for eval runs")

            # Persist spans across the suspend/resume process boundary.
            # On resume: load spans saved during the initial (pre-suspend) run
            # and prepend them so evaluators see the full execution trace.
            if self.context.resume and self._storage is not None:
                saved_spans = await load_execution_spans(
                    self._storage, self.execution_id, eval_item.id
                )
                if saved_spans:
                    spans = saved_spans + spans

            # On suspend: save current spans so they're available after resume.
            if (
                result.status == UiPathRuntimeStatus.SUSPENDED
                and self._storage is not None
            ):
                await save_execution_spans(
                    self._storage, self.execution_id, eval_item.id, spans
                )

            return UiPathEvalRunExecutionOutput(
                execution_time=end_time - start_time,
                spans=spans,
                logs=logs,
                result=result,
            )
        except BaseException as e:
            failure = e
            raise
        finally:
            await dispose_all(eval_runtime, error=failure, result=result)

    def _setup_execution_logging(
        self, eval_item_id: str
    ) -> UiPathRuntimeExecutionLogHandler:
        execution_log_handler = UiPathRuntimeExecutionLogHandler(eval_item_id)
        self.logs_exporter.register(eval_item_id, execution_log_handler)
        return execution_log_handler

    async def _score_with_evaluator(
        self,
        evaluator: GenericBaseEvaluator[Any, Any, Any],
        execution_output: UiPathEvalRunExecutionOutput,
        eval_item: EvaluationItem,
    ) -> EvaluationResult:
        """Score one evaluation with one evaluator.

        An error, such as criteria the evaluator can't read, becomes the result of
        this evaluator, so the others keep their scores. An agent that reports a
        fault scores 0, like one that raises: a negated evaluator would pass it.
        """
        if execution_output.result.status == UiPathRuntimeStatus.FAULTED:
            return ErrorEvaluationResult(
                details="The agent failed, so there is no output to score."
            )
        start_time = time()
        try:
            evaluation_criteria = eval_item.evaluation_criterias[evaluator.id]

            # Inject eval-level expectedOutput for output-based evaluators
            if eval_item.expected_output is not None and issubclass(
                evaluator.evaluation_criteria_type,
                OutputEvaluationCriteria,
            ):
                if evaluation_criteria is None:
                    evaluation_criteria = {"expectedOutput": eval_item.expected_output}
                elif "expectedOutput" not in evaluation_criteria:
                    evaluation_criteria = {
                        **evaluation_criteria,
                        "expectedOutput": eval_item.expected_output,
                    }
                # else: per-evaluator expectedOutput takes precedence

            return await self.run_evaluator(
                evaluator=evaluator,
                execution_output=execution_output,
                eval_item=eval_item,
                # If evaluation criteria is None, validate_and_evaluate defaults to the default
                evaluation_criteria=evaluator.evaluation_criteria_type(
                    **evaluation_criteria
                )
                if evaluation_criteria
                else None,
            )
        except Exception as e:
            logger.warning(
                f"Evaluator '{evaluator.name}' could not score '{eval_item.name}'",
                exc_info=True,
            )
            return ErrorEvaluationResult.from_exception(
                e, evaluation_time=time() - start_time
            )

    async def run_evaluator(
        self,
        evaluator: GenericBaseEvaluator[Any, Any, Any],
        execution_output: UiPathEvalRunExecutionOutput,
        eval_item: EvaluationItem,
        *,
        evaluation_criteria: Any,
    ) -> EvaluationResult:
        """Run a single evaluator against the execution output, with support for creating spans with appropriate attributes and handling evaluation criteria."""
        # Create span for evaluator execution
        # Use tracer from trace_manager's provider to ensure spans go through
        # the ExecutionSpanProcessor
        tracer = self.trace_manager.tracer_provider.get_tracer(__name__)
        with tracer.start_as_current_span(
            f"Evaluator: {evaluator.name}",
            attributes={
                "span_type": "evaluator",
                "evaluator_id": evaluator.id,
                "evaluator_name": evaluator.name,
                "eval_item_id": eval_item.id,
                "uipath.custom_instrumentation": True,
            },
        ) as evaluator_span:
            output_data: dict[str, Any] | str = {}
            if execution_output.result.output:
                if isinstance(execution_output.result.output, BaseModel):
                    output_data = execution_output.result.output.model_dump()
                else:
                    output_data = execution_output.result.output

            workload_execution = WorkloadExecution(
                # The input the agent got, so a judge doesn't grade another question.
                agent_input=apply_input_overrides(
                    eval_item.inputs,
                    self.context.input_overrides or {},
                    eval_id=eval_item.id,
                ),
                workload_output=output_data,
                workload_trace=execution_output.spans,
                expected_agent_behavior=eval_item.expected_agent_behavior,
                simulation_instructions=eval_item.mocking_strategy.prompt
                if isinstance(eval_item.mocking_strategy, LLMMockingStrategy)
                else "",
            )

            # Pass positionally so custom evaluators that still declare the old
            # `agent_execution` parameter name keep working (the public keyword
            # rename to `workload_execution` is a documented break — see the
            # 2.12.0 migration notes).
            result = await evaluator.validate_and_evaluate_criteria(
                workload_execution,
                evaluation_criteria,
            )

            # Create "Evaluation output" child span with the result
            eval_output_attrs: dict[str, Any] = {
                "span.type": "evalOutput",
                "openinference.span.kind": "CHAIN",
                "value": result.score,
                "evaluatorId": evaluator.id,
                "uipath.custom_instrumentation": True,
            }

            # Add justification if available
            justification = None
            if result.details:
                if isinstance(result.details, BaseModel):
                    details_dict = result.details.model_dump()
                    justification = details_dict.get(
                        "justification", json.dumps(details_dict)
                    )
                else:
                    justification = str(result.details)
                eval_output_attrs["justification"] = justification

            # The trace view shows a span's "output" as its result.
            set_evaluation_output_span_output(
                span=evaluator_span,
                score=result.score,
                evaluator_id=evaluator.id,
                justification=justification,
            )

            with tracer.start_as_current_span(
                "Evaluation output",
                attributes=eval_output_attrs,
            ) as span:
                # Set output using utility function
                set_evaluation_output_span_output(
                    span=span,
                    score=result.score,
                    evaluator_id=evaluator.id,
                    justification=justification,
                )

            return result

    async def _restore_parent_span(
        self, span_key: str, span_type: str
    ) -> NonRecordingSpan | None:
        """Restore parent span from storage during resume.

        Creates a NonRecordingSpan from saved span context to continue the trace
        across job boundaries without creating duplicate spans.

        Args:
            span_key: Storage key for the span. Examples:
                - "eval_set_run" (string literal) for Evaluation Set Run span
                - eval_item.id (e.g., "eval-001") for individual Evaluation span
            span_type: Human-readable span type for logging (e.g., "Evaluation Set Run")

        Returns:
            NonRecordingSpan if context was restored successfully, None otherwise
        """
        if not self.context.resume:
            return None

        saved_context = await self._get_saved_parent_span_context(span_key)
        if not saved_context:
            return None

        try:
            trace_id = int(saved_context["trace_id"], 16)
            span_id = int(saved_context["span_id"], 16)
            span_context = SpanContext(
                trace_id=trace_id,
                span_id=span_id,
                is_remote=True,
                trace_flags=TraceFlags(0x01),  # Sampled
            )
            parent_span = NonRecordingSpan(span_context)
            logger.debug(
                f"EVAL RUNTIME: Restored {span_type} span context for resume - "
                f"trace_id={saved_context['trace_id']}, span_id={saved_context['span_id']}"
            )
            return parent_span
        except Exception as e:
            logger.warning(
                f"EVAL RUNTIME: Failed to restore {span_type} span context: {e}"
            )
            return None

    async def _save_span_context_for_resume(
        self, span: Any, span_key: str, span_type: str
    ) -> None:
        """Save span context for retrieval during resume.

        Extracts trace_id and span_id from the span and persists them to storage
        so they can be restored after suspend/resume across job boundaries.

        Args:
            span: The OpenTelemetry span to save context from
            span_key: Storage key for the span. Examples:
                - "eval_set_run" (string literal) for Evaluation Set Run span
                - eval_item.id (e.g., "eval-001") for individual Evaluation span
            span_type: Human-readable span type for logging (e.g., "Evaluation")
        """
        if span is None or not hasattr(span, "get_span_context"):
            return

        span_context = span.get_span_context()
        span_id_hex = format(span_context.span_id, "016x")
        trace_id_hex = format(span_context.trace_id, "032x")

        await self._save_parent_span_context(
            span_key,
            {
                "span_id": span_id_hex,
                "trace_id": trace_id_hex,
            },
        )

        logger.debug(
            f"EVAL RUNTIME: Saved {span_type} span context for resume - "
            f"trace_id={trace_id_hex}, span_id={span_id_hex}"
        )

    async def _save_parent_span_context(
        self, span_key: str, span_context: dict[str, str]
    ) -> None:
        """Save parent span context for retrieval during resume.

        Uses storage protocol from runtime factory to persist span context
        across job boundaries (suspend/resume).

        Storage structure:
            - runtime_id: self.execution_id (eval set run ID)
            - namespace: "eval_parent_span"
            - key: span_key parameter (span-specific identifier)

        Args:
            span_key: Storage key for the span. Can be:
                - "eval_set_run" for Evaluation Set Run span
                - eval_item.id for individual Evaluation spans
            span_context: Dictionary with 'span_id' and 'trace_id' keys (hex strings)
        """
        if self._storage is not None:
            await self._storage.set_value(
                runtime_id=self.execution_id,
                namespace="eval_parent_span",
                key=span_key,
                value=span_context,
            )
            logger.debug(
                f"Saved parent span context to storage for span_key={span_key}: {span_context}"
            )
        else:
            logger.warning(
                f"No storage available, cannot persist parent span context for span_key={span_key}"
            )

    async def _get_saved_parent_span_context(
        self, span_key: str
    ) -> dict[str, str] | None:
        """Retrieve saved parent span context for resume.

        Uses storage protocol from runtime factory to retrieve span context
        persisted during suspend.

        Storage lookup:
            - runtime_id: self.execution_id (eval set run ID)
            - namespace: "eval_parent_span"
            - key: span_key parameter (span-specific identifier)

        Args:
            span_key: Storage key for the span. Can be:
                - "eval_set_run" for Evaluation Set Run span
                - eval_item.id for individual Evaluation spans

        Returns:
            Dictionary with 'span_id' and 'trace_id' keys (hex strings), or None if not found
        """
        if self._storage is not None:
            context = await self._storage.get_value(
                runtime_id=self.execution_id,
                namespace="eval_parent_span",
                key=span_key,
            )
            if context:
                logger.debug(
                    f"Retrieved parent span context from storage for span_key={span_key}: {context}"
                )
            else:
                logger.debug(
                    f"No saved parent span context found in storage for span_key={span_key}"
                )
            return context
        else:
            logger.warning(
                f"No storage available, cannot retrieve parent span context for span_key={span_key}"
            )
            return None

    async def dispose(self) -> None:
        """Cleanup runtime resources."""
        pass
