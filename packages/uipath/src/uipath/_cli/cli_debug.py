import asyncio
import logging
import os
from contextlib import AsyncExitStack
from typing import Any, cast, get_args

import click
from pydantic import ValidationError

from uipath._cli._chat._bridge import get_chat_bridge
from uipath._cli._debug._bridge import DebugAttachMode, get_debug_bridge
from uipath._cli._utils._debug import setup_debugging
from uipath._cli._utils._studio_project import StudioClient
from uipath._cli._utils._tracing import create_trace_manager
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
                            new_runtime_kwargs: dict[str, Any] = {}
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
                                        )
                                else:
                                    mocking_context = load_simulation_config(
                                        agent_model=agent_model,
                                        agent_max_tokens=agent_max_tokens,
                                    )
                                    delegate_runtime = UiPathMockRuntime(
                                        delegate=debug_runtime,
                                        mocking_context=mocking_context,
                                    )

                                ctx.result = await delegate_runtime.execute(
                                    ctx.get_input(),
                                    options=UiPathExecuteOptions(resume=resume),
                                )
                            finally:
                                async with AsyncExitStack() as cleanup:
                                    if (
                                        governance_bootstrap is not None
                                        and runtime is not factory_runtime
                                    ):
                                        cleanup.push_async_callback(
                                            factory_runtime.dispose
                                        )
                                    cleanup.push_async_callback(runtime.dispose)
                                    if chat_runtime:
                                        cleanup.push_async_callback(
                                            chat_runtime.dispose
                                        )
                                    if debug_runtime is not None:
                                        cleanup.push_async_callback(
                                            debug_runtime.dispose
                                        )
                                    if (
                                        delegate_runtime is not None
                                        and delegate_runtime is not debug_runtime
                                    ):
                                        cleanup.push_async_callback(
                                            delegate_runtime.dispose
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
                        if run_telemetry is not None:
                            run_telemetry.failed(e)
                        raise
                    finally:
                        try:
                            if governance_bootstrap is not None:
                                governance_bootstrap.dispose()
                            if factory:
                                await factory.dispose()
                        finally:
                            trace_manager.shutdown()

            run_execution_loop(execute_debug_runtime())
        except Exception as e:
            console.error(
                f"Error occurred: {e or 'Execution failed'}", include_traceback=True
            )


if __name__ == "__main__":
    debug()
