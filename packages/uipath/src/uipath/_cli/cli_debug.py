import asyncio
import logging
import os
from typing import Any, Final, Literal, cast, get_args

import click
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from uipath._cli._chat._bridge import get_chat_bridge
from uipath._cli._debug._bridge import DebugAttachMode, get_debug_bridge
from uipath._cli._utils._debug import setup_debugging
from uipath._cli._utils._studio_project import StudioClient
from uipath._cli._utils._tracing import collect_spans, create_trace_manager
from uipath._utils._dispose import dispose_all
from uipath._utils._managed_workspace import wrap_with_managed_workspace
from uipath.eval.mocks import SimulationConfig, UiPathMockRuntime, build_mocking_context
from uipath.eval.mocks._mock_runtime import load_simulation_config
from uipath.eval.mocks._simulation_model import get_agent_max_tokens
from uipath.platform.common import (
    ExecutionSourceContext,
    ResourceOverwritesContext,
    UiPathConfig,
)
from uipath.runtime import (
    UiPathExecuteOptions,
    UiPathRuntimeContext,
    UiPathRuntimeFactoryProtocol,
    UiPathRuntimeFactoryRegistry,
    UiPathRuntimeProtocol,
)
from uipath.runtime.chat import UiPathChatProtocol, UiPathChatRuntime
from uipath.runtime.debug import UiPathDebugProtocol, UiPathDebugRuntime
from uipath.tracing import LiveTrackingSpanProcessor, LlmOpsHttpExporter

from ._execution_control import run_execution_loop
from ._governance_bootstrap import GovernanceBootstrap, resolve_governance
from ._run_telemetry import RunTelemetry
from ._telemetry import track_command
from ._utils._console import ConsoleLogger
from .middlewares import Middlewares

console = ConsoleLogger()
logger = logging.getLogger(__name__)

_SAME_AS_AGENT: Final = "same-as-agent"
_CODED_AGENT_TYPE = "uipath_coded"


class _AgentMemoryOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    enabled: bool
    search_mode: str = Field(default=_SAME_AS_AGENT, alias="searchMode")
    result_count: int | Literal["same-as-agent"] = Field(
        default=_SAME_AS_AGENT, alias="resultCount"
    )
    threshold: float | Literal["same-as-agent"] = _SAME_AS_AGENT


class _RunOverrides(BaseModel):
    """Per-run overrides, mapped to the same factory kwargs `uipath eval` uses."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    model: str | None = None
    temperature: float | None = None
    agent_memory: _AgentMemoryOverride | None = Field(default=None, alias="agentMemory")

    @field_validator("model", "temperature", mode="before")
    @classmethod
    def _keep_agent_value(cls, value: Any) -> Any:
        return None if value == _SAME_AS_AGENT else value

    def to_new_runtime_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        settings = self.model_dump(include={"model", "temperature"}, exclude_none=True)
        if settings:
            kwargs["settings"] = settings
        if self.agent_memory is not None:
            # Same shape as cli_eval._resolve_agent_memory_settings_override.
            kwargs["agent_memory_settings"] = (
                self.agent_memory.model_dump(by_alias=True)
                if self.agent_memory.enabled
                else {"enabled": False}
            )
        return kwargs


def _reject_overrides_for_coded_agent(
    agent_type: str | None, override_kwargs: dict[str, Any]
) -> None:
    """Stop a coded agent's run when it asks for overrides its runtime ignores.

    Turning memory off is allowed: a coded agent has no agent memory to turn off.
    """
    if not agent_type or agent_type.strip().lower() != _CODED_AGENT_TYPE:
        return
    memory = override_kwargs.get("agent_memory_settings") or {}
    if override_kwargs.get("settings") or memory.get("enabled"):
        raise ValueError(
            "--overrides can change the model, temperature and agent memory of "
            "low-code agents only. This project is a coded agent or function."
        )


@click.command()
@click.argument("entrypoint", required=False)
@click.argument("input", required=False, default=None)
@click.option("--resume", is_flag=True, help="Resume execution from a previous state")
@click.option(
    "-f",
    "--file",
    required=False,
    type=click.Path(exists=True),
    help="File path for the .json input",
)
@click.option(
    "--input-file",
    required=False,
    type=click.Path(exists=True),
    help="Alias for '-f/--file' arguments",
)
@click.option(
    "--output-file",
    required=False,
    type=click.Path(exists=False),
    help="File path where the output will be written",
)
@click.option(
    "--debug",
    is_flag=True,
    help="Enable debugging with debugpy. The process will wait for a debugger to attach.",
)
@click.option(
    "--debug-port",
    type=int,
    default=5678,
    help="Port for the debug server (default: 5678)",
)
@click.option(
    "--attach",
    type=click.Choice(list(get_args(DebugAttachMode)), case_sensitive=False),
    default=None,
    help=(
        "Debugger attach mode. Defaults to 'signalr' for cloud runs, "
        "'console' for local runs."
    ),
)
@click.option(
    "--simulation",
    required=False,
    default=None,
    help="Simulation config as a JSON object (same schema as simulation.json)",
)
@click.option(
    "--overrides",
    required=False,
    default=None,
    help=(
        "Per-run overrides as a JSON object: "
        '{"model": str, "temperature": number, "agentMemory": '
        '{"enabled": bool, "searchMode": str, "resultCount": int, "threshold": number}}. '
        "All keys optional except agentMemory.enabled. Low-code agents only."
    ),
)
@track_command("debug")
def debug(
    entrypoint: str | None,
    input: str | None,
    resume: bool,
    file: str | None,
    input_file: str | None,
    output_file: str | None,
    debug: bool,
    debug_port: int,
    attach: str | None,
    simulation: str | None,
    overrides: str | None,
) -> None:
    """Debug the project."""
    input_file = file or input_file
    # Setup debugging if requested
    if not setup_debugging(debug, debug_port):
        console.error(f"Failed to start debug server on port {debug_port}")

    simulation_config: SimulationConfig | None = None
    if simulation:
        try:
            simulation_config = SimulationConfig.model_validate_json(simulation)
        except (ValidationError, ValueError) as e:
            console.error(f"Invalid --simulation config: {e}")
            return

    override_kwargs: dict[str, Any] = {}
    if overrides is not None:
        try:
            override_kwargs = _RunOverrides.model_validate_json(
                overrides
            ).to_new_runtime_kwargs()
        except (ValidationError, ValueError) as e:
            console.error(f"Invalid --overrides: {e}")
            return

    attach_mode: DebugAttachMode | None = (
        cast(DebugAttachMode, attach.lower()) if attach else None
    )

    result = Middlewares.next(
        "debug",
        entrypoint,
        input,
        resume,
        input_file=input_file,
        output_file=output_file,
        debug=debug,
        debug_port=debug_port,
        attach=attach_mode,
    )

    if result.error_message:
        console.error(result.error_message)

    if result.should_continue:
        if not entrypoint:
            console.error("""No entrypoint specified.
    Usage: `uipath debug <entrypoint> <input_arguments> [-f <input_json_file_path>]`""")
            return

        try:

            async def execute_debug_runtime():
                trace_manager = create_trace_manager()

                ctx = UiPathRuntimeContext.with_defaults(
                    input=input,
                    input_file=input_file,
                    output_file=output_file,
                    resume=resume,
                    trace_manager=trace_manager,
                    command="debug",
                )
                with ExecutionSourceContext(ctx.execution_source), ctx:
                    factory: UiPathRuntimeFactoryProtocol | None = None
                    governance_bootstrap: GovernanceBootstrap | None = None
                    run_telemetry: RunTelemetry | None = None
                    failure: BaseException | None = None

                    try:
                        trigger_poll_interval: float = 5.0

                        factory = UiPathRuntimeFactoryRegistry.get(context=ctx)
                        factory_settings = await factory.get_settings()
                        trace_settings = (
                            factory_settings.trace_settings
                            if factory_settings
                            else None
                        )
                        agent_type = (
                            factory_settings.agent_type if factory_settings else None
                        )
                        _reject_overrides_for_coded_agent(agent_type, override_kwargs)
                        agent_framework = (
                            factory_settings.agent_framework
                            if factory_settings
                            else None
                        )
                        run_telemetry = RunTelemetry.start(
                            agent_type=agent_type,
                            agent_framework=agent_framework,
                            entrypoint=entrypoint,
                            execution_source=ctx.execution_source,
                            is_conversational=ctx.conversation_id is not None,
                            factory=factory,
                        )

                        governance_bootstrap = await resolve_governance(
                            agent_framework=agent_framework,
                            agent_type=agent_type,
                            is_conversational=ctx.conversation_id is not None,
                        )
                        governance_runtime_id = (
                            ctx.conversation_id or ctx.job_id or "default"
                        )

                        if ctx.job_id:
                            if UiPathConfig.is_tracing_enabled:
                                trace_manager.add_span_processor(
                                    LiveTrackingSpanProcessor(
                                        LlmOpsHttpExporter(),
                                        settings=trace_settings,
                                    )
                                )
                            trigger_poll_interval = (
                                0.0  # Polling disabled for production jobs
                            )

                        async def execute_debug_runtime():
                            chat_runtime: UiPathRuntimeProtocol | None = None
                            debug_bridge: UiPathDebugProtocol = get_debug_bridge(
                                ctx, attach=attach_mode
                            )
                            new_runtime_kwargs: dict[str, Any] = {**override_kwargs}
                            if governance_bootstrap is not None:
                                new_runtime_kwargs["evaluator"] = (
                                    governance_bootstrap.evaluator
                                )
                            factory_runtime = await factory.new_runtime(
                                entrypoint,
                                governance_runtime_id,
                                **new_runtime_kwargs,
                            )
                            runtime: UiPathRuntimeProtocol = factory_runtime

                            debug_runtime: UiPathDebugRuntime | None = None
                            delegate_runtime: (
                                UiPathDebugRuntime | UiPathMockRuntime | None
                            ) = None
                            run_failure: BaseException | None = None
                            try:
                                if governance_bootstrap is not None:
                                    runtime = governance_bootstrap.wrap_runtime(
                                        runtime,
                                        agent_name=entrypoint,
                                        runtime_id=governance_runtime_id,
                                    )

                                runtime = await wrap_with_managed_workspace(
                                    runtime,
                                    factory=factory,
                                    settings=factory_settings,
                                    runtime_id=governance_runtime_id,
                                    job_id=ctx.job_id,
                                    conversation_id=ctx.conversation_id,
                                )

                                delegate = runtime
                                if ctx.conversation_id and ctx.exchange_id:
                                    chat_bridge: UiPathChatProtocol = get_chat_bridge(
                                        context=ctx
                                    )
                                    chat_runtime = UiPathChatRuntime(
                                        delegate=delegate, chat_bridge=chat_bridge
                                    )
                                    delegate = chat_runtime

                                debug_runtime = UiPathDebugRuntime(
                                    delegate=delegate,
                                    debug_bridge=debug_bridge,
                                    trigger_poll_interval=trigger_poll_interval,
                                )

                                # Build mocking context with agent model for simulations
                                schema = await runtime.get_schema()
                                agent_model = None
                                if schema.metadata and "settings" in schema.metadata:
                                    agent_model = schema.metadata["settings"].get(
                                        "model"
                                    )
                                agent_max_tokens = get_agent_max_tokens(schema)

                                delegate_runtime = debug_runtime
                                if simulation_config:
                                    mocking_context = build_mocking_context(
                                        simulation_config, agent_model, agent_max_tokens
                                    )
                                    if mocking_context:
                                        delegate_runtime = UiPathMockRuntime(
                                            delegate=debug_runtime,
                                            mocking_context=mocking_context,
                                            span_collector=collect_spans(trace_manager),
                                            execution_id=ctx.job_id,
                                        )
                                else:
                                    mocking_context = load_simulation_config(
                                        agent_model=agent_model,
                                        agent_max_tokens=agent_max_tokens,
                                    )
                                    delegate_runtime = UiPathMockRuntime(
                                        delegate=debug_runtime,
                                        mocking_context=mocking_context,
                                        span_collector=collect_spans(trace_manager)
                                        if mocking_context
                                        else None,
                                        execution_id=ctx.job_id,
                                    )

                                ctx.result = await delegate_runtime.execute(
                                    ctx.get_input(),
                                    options=UiPathExecuteOptions(resume=resume),
                                )
                            except BaseException as e:
                                run_failure = e
                                raise
                            finally:
                                await dispose_all(
                                    delegate_runtime
                                    if delegate_runtime is not debug_runtime
                                    else None,
                                    debug_runtime,
                                    chat_runtime,
                                    runtime,
                                    factory_runtime
                                    if governance_bootstrap is not None
                                    and runtime is not factory_runtime
                                    else None,
                                    error=run_failure,
                                    result=ctx.result,
                                )

                        if project_id := UiPathConfig.project_id:
                            # The overrides Studio Web returns are keyed by the
                            # bindings it is sent, which are derived from
                            # uipath_resources.py.
                            from .cli_resources import regenerate_bindings

                            await asyncio.to_thread(
                                regenerate_bindings, os.getcwd(), via_logger=True
                            )
                            studio_client = StudioClient(project_id)

                            async with ResourceOverwritesContext(
                                lambda: studio_client.get_resource_overwrites()
                            ):
                                await execute_debug_runtime()
                        else:
                            logger.info(
                                "No UIPATH_PROJECT_ID configured, executing without resource overwrites"
                            )
                            await execute_debug_runtime()

                        if run_telemetry is not None:
                            run_telemetry.finished(ctx.result)
                    except Exception as e:
                        failure = e
                        if run_telemetry is not None:
                            run_telemetry.failed(e)
                        raise
                    except BaseException as e:
                        failure = e
                        raise
                    finally:
                        try:
                            await dispose_all(factory, error=failure, result=ctx.result)
                        finally:
                            if governance_bootstrap is not None:
                                governance_bootstrap.dispose()
                            trace_manager.shutdown()

            run_execution_loop(execute_debug_runtime())
        except Exception as e:
            console.error(
                f"Error occurred: {e or 'Execution failed'}", include_traceback=True
            )


if __name__ == "__main__":
    debug()
