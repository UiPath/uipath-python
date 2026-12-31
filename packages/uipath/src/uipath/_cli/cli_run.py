from typing import Any

import click
from pydantic import ValidationError

from uipath._cli._chat._bridge import get_chat_bridge
from uipath._cli._debug._bridge import ConsoleDebugBridge
from uipath._cli._utils._common import read_resource_overwrites_from_file
from uipath._cli._utils._debug import setup_debugging
from uipath._cli._utils._tracing import collect_spans, create_trace_manager
from uipath._utils._dispose import dispose_all
from uipath._utils._managed_workspace import wrap_with_managed_workspace
from uipath.eval.mocks import SimulationConfig, UiPathMockRuntime, build_mocking_context
from uipath.eval.mocks._simulation_model import get_agent_max_tokens
from uipath.platform.common import (
    ExecutionSourceContext,
    ResourceOverwritesContext,
    UiPathConfig,
)
from uipath.runtime import (
    UiPathExecuteOptions,
    UiPathRuntimeFactoryProtocol,
    UiPathRuntimeFactoryRegistry,
    UiPathRuntimeProtocol,
    UiPathRuntimeResult,
    UiPathStreamOptions,
)
from uipath.runtime.chat import UiPathChatProtocol, UiPathChatRuntime
from uipath.runtime.context import UiPathRuntimeContext
from uipath.runtime.debug import UiPathDebugProtocol
from uipath.runtime.errors import UiPathBaseRuntimeError
from uipath.runtime.events import UiPathRuntimeStateEvent, UiPathRuntimeStatePhase
from uipath.tracing import (
    JsonLinesFileExporter,
    LiveTrackingSpanProcessor,
    LlmOpsHttpExporter,
)

from ._errors import EntrypointDiscoveryException
from ._execution_control import run_execution_loop
from ._governance_bootstrap import GovernanceBootstrap, resolve_governance
from ._run_telemetry import RunTelemetry
from ._telemetry import track_command
from ._utils._console import ConsoleLogger
from .middlewares import Middlewares

console = ConsoleLogger()


class _RunDiscoveryError(EntrypointDiscoveryException):
    """Raised when entrypoint auto-discovery fails."""

    def get_usage_help(self) -> list[str]:
        lines = super().get_usage_help()
        lines.append("")
        lines.append(
            "Usage: uipath run <entrypoint> <input_arguments>"
            " [-f <input_json_file_path>]"
        )
        if self.entrypoints:
            lines.append(f"Example: uipath run {self.entrypoints[0]}")
        return lines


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
    "--trace-file",
    required=False,
    type=click.Path(exists=False),
    help="File path where the trace spans will be written (JSON Lines format)",
)
@click.option(
    "--state-file",
    required=False,
    type=click.Path(exists=True),
    help="File path where the state file is stored for persisting execution state. If not provided, a temporary file will be used.",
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
    "--keep-state-file",
    is_flag=True,
    help="Keep the temporary state file even when not resuming and no job id is provided",
)
@click.option(
    "--simulation",
    required=False,
    default=None,
    help="Simulation config as a JSON object (same schema as simulation.json)",
)
@click.option(
    "--handler-ipc-pipe",
    required=False,
    default=None,
    hidden=True,  # set by the job executor, never by a person
    help="Named pipe to stream this job's logs and result over uipath-ipc instead of writing them to files.",
)
@track_command("run")
def run(  # NOSONAR: one parameter per click option
    entrypoint: str | None,
    input: str | None,
    resume: bool,
    file: str | None,
    input_file: str | None,
    output_file: str | None,
    trace_file: str | None,
    state_file: str | None,
    debug: bool,
    debug_port: int,
    keep_state_file: bool,
    simulation: str | None,
    handler_ipc_pipe: str | None,
) -> None:
    """Execute the project."""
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

    result = Middlewares.next(
        "run",
        entrypoint,
        input,
        resume,
        input_file=input_file,
        output_file=output_file,
        trace_file=trace_file,
        state_file=state_file,
        debug=debug,
        debug_port=debug_port,
        keep_state_file=keep_state_file,
    )

    if result.error_message:
        console.error(result.error_message)
        return

    if not result.should_continue and handler_ipc_pipe is not None:
        console.error(
            "--handler-ipc-pipe was requested, but a plugin took over the run and cannot "
            "stream the logs or the result over it."
        )
        return

    if result.should_continue:
        try:

            async def execute_runtime(
                ctx: UiPathRuntimeContext, runtime: UiPathRuntimeProtocol
            ) -> UiPathRuntimeResult:
                options = UiPathExecuteOptions(resume=resume)
                ctx.result = await runtime.execute(
                    input=ctx.get_input(), options=options
                )
                return ctx.result

            async def debug_runtime(
                ctx: UiPathRuntimeContext, runtime: UiPathRuntimeProtocol
            ) -> UiPathRuntimeResult | None:
                debug_bridge: UiPathDebugProtocol = ConsoleDebugBridge()

                await debug_bridge.emit_execution_started()
                options = UiPathStreamOptions(resume=resume)
                async for event in runtime.stream(ctx.get_input(), options=options):
                    if isinstance(event, UiPathRuntimeResult):
                        await debug_bridge.emit_execution_completed(event)
                        ctx.result = event
                    elif isinstance(event, UiPathRuntimeStateEvent):
                        if event.phase == UiPathRuntimeStatePhase.UPDATED:
                            await debug_bridge.emit_state_update(event)
                return ctx.result

            async def execute() -> None:
                trace_manager = create_trace_manager()

                ctx = UiPathRuntimeContext.with_defaults(
                    entrypoint=entrypoint,
                    input=input,
                    input_file=file or input_file,
                    output_file=output_file,
                    trace_file=trace_file,
                    state_file_path=state_file,
                    keep_state_file=keep_state_file,
                    resume=resume,
                    command="run",
                    trace_manager=trace_manager,
                )

                if ctx.trace_file:
                    trace_manager.add_span_exporter(
                        JsonLinesFileExporter(ctx.trace_file)
                    )

                from ._job_api import handler_ipc_connection

                async with (
                    handler_ipc_connection(handler_ipc_pipe, ctx.job_id, None),
                    ResourceOverwritesContext(
                        lambda: read_resource_overwrites_from_file(ctx.runtime_dir)
                    ),
                ):
                    with ExecutionSourceContext(ctx.execution_source), ctx:
                        factory_runtime: UiPathRuntimeProtocol | None = None
                        base_runtime: UiPathRuntimeProtocol | None = None
                        runtime: UiPathRuntimeProtocol | None = None
                        chat_runtime: UiPathRuntimeProtocol | None = None
                        factory: UiPathRuntimeFactoryProtocol | None = None
                        governance_bootstrap: GovernanceBootstrap | None = None
                        run_telemetry: RunTelemetry | None = None
                        failure: BaseException | None = None
                        try:
                            factory = UiPathRuntimeFactoryRegistry.get(context=ctx)

                            resolved_entrypoint = entrypoint
                            if not resolved_entrypoint:
                                available = factory.discover_entrypoints()
                                if len(available) == 1:
                                    resolved_entrypoint = available[0]
                                else:
                                    raise _RunDiscoveryError(available)

                            factory_settings = await factory.get_settings()
                            trace_settings = (
                                factory_settings.trace_settings
                                if factory_settings
                                else None
                            )
                            agent_type = (
                                factory_settings.agent_type
                                if factory_settings
                                else None
                            )
                            agent_framework = (
                                factory_settings.agent_framework
                                if factory_settings
                                else None
                            )
                            run_telemetry = RunTelemetry.start(
                                agent_type=agent_type,
                                agent_framework=agent_framework,
                                entrypoint=resolved_entrypoint,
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
                            new_runtime_kwargs: dict[str, Any] = {}
                            if governance_bootstrap is not None:
                                new_runtime_kwargs["evaluator"] = (
                                    governance_bootstrap.evaluator
                                )

                            factory_runtime = await factory.new_runtime(
                                resolved_entrypoint,
                                governance_runtime_id,
                                **new_runtime_kwargs,
                            )
                            base_runtime = factory_runtime

                            if governance_bootstrap is not None:
                                base_runtime = governance_bootstrap.wrap_runtime(
                                    base_runtime,
                                    agent_name=resolved_entrypoint,
                                    runtime_id=governance_runtime_id,
                                )

                            base_runtime = await wrap_with_managed_workspace(
                                base_runtime,
                                factory=factory,
                                settings=factory_settings,
                                runtime_id=governance_runtime_id,
                                job_id=ctx.job_id,
                                conversation_id=ctx.conversation_id,
                            )

                            runtime = base_runtime

                            if simulation_config:
                                schema = await base_runtime.get_schema()
                                agent_model = None
                                if schema.metadata and "settings" in schema.metadata:
                                    agent_model = schema.metadata["settings"].get(
                                        "model"
                                    )
                                mocking_context = build_mocking_context(
                                    simulation_config,
                                    agent_model,
                                    get_agent_max_tokens(schema),
                                )
                                if mocking_context:
                                    runtime = UiPathMockRuntime(
                                        delegate=base_runtime,
                                        mocking_context=mocking_context,
                                        span_collector=collect_spans(trace_manager),
                                        # The same after a resume, so a rule with
                                        # several answers continues in order.
                                        execution_id=ctx.job_id,
                                    )

                            if ctx.job_id:
                                if UiPathConfig.is_tracing_enabled:
                                    trace_manager.add_span_processor(
                                        LiveTrackingSpanProcessor(
                                            LlmOpsHttpExporter(),
                                            settings=trace_settings,
                                        )
                                    )

                                if ctx.conversation_id and ctx.exchange_id:
                                    chat_bridge: UiPathChatProtocol = get_chat_bridge(
                                        context=ctx
                                    )
                                    chat_runtime = UiPathChatRuntime(
                                        delegate=runtime, chat_bridge=chat_bridge
                                    )

                                ctx.result = await execute_runtime(
                                    ctx, chat_runtime or runtime
                                )
                            else:
                                ctx.result = await debug_runtime(ctx, runtime)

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
                                await dispose_all(
                                    chat_runtime,
                                    runtime if runtime is not base_runtime else None,
                                    base_runtime,
                                    factory_runtime
                                    if governance_bootstrap is not None
                                    and base_runtime is not factory_runtime
                                    else None,
                                    factory,
                                    error=failure,
                                    result=ctx.result,
                                )
                            finally:
                                if governance_bootstrap is not None:
                                    governance_bootstrap.dispose()
                                trace_manager.shutdown()

            run_execution_loop(execute())

        except _RunDiscoveryError as e:
            click.echo("\n".join(e.get_usage_help()))
            if not e.entrypoints:
                click.echo()
                console.link(
                    "uipath.json spec:",
                    "https://github.com/UiPath/uipath-python/blob/main/packages/uipath/specs/uipath.spec.md",
                )
            click.get_current_context().exit(1)
        except UiPathBaseRuntimeError as e:
            console.error(f"{e.error_info.title} - {e.error_info.detail}")
        except Exception as e:
            console.error(
                f"Error: Unexpected error occurred - {str(e)}", include_traceback=True
            )

    console.success("Successful execution.")


if __name__ == "__main__":
    run()
