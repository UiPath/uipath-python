"""Tests for SimulateComponentMocker and SimulateComponentService."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from _pytest.monkeypatch import MonkeyPatch
from pytest_httpx import HTTPXMock

from uipath.eval.mocks._mock_context import (
    get_child_simulation,
    is_tool_simulated,
    mocking_context,
)
from uipath.eval.mocks._mock_runtime import (
    clear_execution_context,
    set_execution_context,
)
from uipath.eval.mocks._mocker import (
    UiPathMockResponseGenerationError,
)
from uipath.eval.mocks._simulate_component_mocker import SimulateComponentMocker
from uipath.eval.mocks._simulate_component_service import (
    SimulateComponentService,
    _create_simulate_component_service,
)
from uipath.eval.mocks._types import (
    ComponentSimulationConfig,
    MockingContext,
    SimulationConfig,
    SimulationStrategy,
    UnknownMockingStrategy,
)
from uipath.eval.mocks.mockable import mockable

_mock_span_collector = MagicMock()

BASE_URL = "https://example.com"
_SIMULATE_PATH = (
    "uipath.eval.mocks._simulate_component_mocker._create_simulate_component_service"
)


def _make_context(
    component_id: str = "my_tool",
    strategy: SimulationStrategy = SimulationStrategy.LLM,
    instruction: str = "simulate it",
    workload_id: str = "wl-123",
) -> MockingContext:
    return MockingContext(
        strategy=None,
        name="test-run",
        inputs={"q": "hello"},
        workload_id=workload_id,
        components=[
            ComponentSimulationConfig(
                component_id=component_id,
                component_type="tool",
                simulation_strategy=strategy,
                simulation_instruction=instruction,
            )
        ],
    )


def _make_service_mock(result: dict[str, Any]) -> MagicMock:
    svc = MagicMock()
    svc.simulate = AsyncMock(return_value=result)
    return svc


# ---------------------------------------------------------------------------
# is_tool_simulated with components format
# ---------------------------------------------------------------------------


class TestIsToolSimulatedWithComponents:
    def setup_method(self):
        clear_execution_context()

    def teardown_method(self):
        clear_execution_context()

    def test_returns_true_for_listed_component(self):
        set_execution_context(_make_context("search_tool"), _mock_span_collector, "x")
        assert is_tool_simulated("search_tool") is True

    def test_returns_false_for_unlisted_component(self):
        set_execution_context(_make_context("search_tool"), _mock_span_collector, "x")
        assert is_tool_simulated("other_tool") is False

    def test_underscore_space_normalisation(self):
        ctx = MockingContext(
            strategy=None,
            name="run",
            inputs={},
            components=[
                ComponentSimulationConfig(
                    component_id="web search",
                    simulation_strategy=SimulationStrategy.LLM,
                )
            ],
        )
        set_execution_context(ctx, _mock_span_collector, "x")
        assert is_tool_simulated("web_search") is True

    def test_returns_false_when_components_list_is_empty(self):
        ctx = MockingContext(strategy=None, name="run", inputs={}, components=[])
        set_execution_context(ctx, _mock_span_collector, "x")
        # components is set but empty — MockerFactory won't create a mocker (components is not None)
        # is_tool_simulated: ctx.components is not None → iterates empty list → False
        assert is_tool_simulated("any_tool") is False


# ---------------------------------------------------------------------------
# SimulateComponentMocker._find_component
# ---------------------------------------------------------------------------


class TestFindComponent:
    def test_finds_by_exact_id(self):
        mocker = SimulateComponentMocker(_make_context("my_tool"))
        assert mocker._find_component("my_tool") is not None

    def test_finds_by_underscore_to_space_normalisation(self):
        ctx = MockingContext(
            strategy=None,
            name="run",
            inputs={},
            components=[
                ComponentSimulationConfig(
                    component_id="web search",
                    simulation_strategy=SimulationStrategy.LLM,
                )
            ],
        )
        mocker = SimulateComponentMocker(ctx)
        assert mocker._find_component("web_search") is not None

    def test_returns_none_for_unknown_tool(self):
        mocker = SimulateComponentMocker(_make_context("my_tool"))
        assert mocker._find_component("unknown") is None


# ---------------------------------------------------------------------------
# SimulateComponentMocker.response — success path
# ---------------------------------------------------------------------------


class TestSimulateComponentMockerResponse:
    @pytest.mark.asyncio
    async def test_returns_simulated_output_on_status_1(self):
        ctx = _make_context("my_tool")
        svc_mock = _make_service_mock({"status": 1, "simulatedOutput": "hello"})

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-1")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            result = await my_tool()

        assert result == "hello"
        clear_execution_context()

    @pytest.mark.asyncio
    async def test_raises_generation_error_on_non_1_status(self):
        ctx = _make_context("my_tool")
        svc_mock = _make_service_mock(
            {"status": 2, "error": {"message": "LLM timeout"}}
        )

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-2")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            with pytest.raises(UiPathMockResponseGenerationError, match="LLM timeout"):
                await my_tool()

        clear_execution_context()

    @pytest.mark.asyncio
    async def test_raises_generic_error_when_error_message_missing(self):
        ctx = _make_context("my_tool")
        svc_mock = _make_service_mock({"status": 0, "error": {}})

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-3")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            with pytest.raises(
                UiPathMockResponseGenerationError,
                match="Simulation of 'my_tool' failed",
            ):
                await my_tool()

        clear_execution_context()

    @pytest.mark.asyncio
    async def test_raises_generation_error_when_api_throws(self):
        ctx = _make_context("my_tool")
        svc_mock = MagicMock()
        svc_mock.simulate = AsyncMock(side_effect=RuntimeError("network error"))

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-4")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            with pytest.raises(
                UiPathMockResponseGenerationError,
                match="simulate-component API call failed for 'my_tool': "
                "RuntimeError: network error",
            ):
                await my_tool()

        clear_execution_context()

    @pytest.mark.asyncio
    async def test_agent_with_only_nested_simulations_is_not_run(self):
        config = SimulationConfig.model_validate(
            {
                "components": [
                    {
                        "componentId": "SumAgent",
                        "simulationStrategy": 0,
                        "childSimulations": [
                            {
                                "componentId": "AddNumbers",
                                "simulationStrategy": 1,
                                "mockValue": {"sum": 70},
                            }
                        ],
                    }
                ]
            }
        )
        ctx = MockingContext(strategy=None, components=config.components)
        svc = _make_service_mock({"status": 1, "simulatedOutput": "made up"})

        @mockable(name="SumAgent")
        async def sum_agent() -> str:
            raise AssertionError("the agent ran for real")

        set_execution_context(ctx, _mock_span_collector, "x")
        try:
            with patch(_SIMULATE_PATH, return_value=svc):
                with pytest.raises(
                    UiPathMockResponseGenerationError,
                    match="'SumAgent' was not run: it doesn't pass",
                ):
                    await sum_agent()
            assert is_tool_simulated("SumAgent") is False
        finally:
            clear_execution_context()
        svc.simulate.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_tool_that_passes_nested_simulations_on_runs_the_agent(self):
        grandchild = {"componentId": "Deep_Tool", "mockValue": {"a": None}}
        child = {
            "componentId": "Inner Agent",
            "simulationStrategy": 1,
            "childSimulations": [grandchild],
            "workloadId": "kept",
        }
        config = SimulationConfig.model_validate(
            {"components": [{"componentId": "Sum_Agent", "childSimulations": [child]}]}
        )
        ctx = MockingContext(strategy=None, components=config.components)
        svc = _make_service_mock({"status": 1, "simulatedOutput": "made up"})

        @mockable(name="Sum Agent", passes_child_simulations=True)
        async def sum_agent() -> Any:
            return get_child_simulation("Sum Agent")

        set_execution_context(ctx, _mock_span_collector, "x")
        try:
            with patch(_SIMULATE_PATH, return_value=svc):
                passed_on = await sum_agent()
            assert get_child_simulation("another tool") is None
        finally:
            clear_execution_context()

        assert passed_on == {"enabled": True, "components": [child]}
        inner = SimulationConfig.model_validate(passed_on).components[0]
        assert inner.child_simulations and inner.child_simulations[0].mock_value == {
            "a": None
        }
        svc.simulate.assert_not_called()

    def test_the_exact_name_wins_over_one_that_normalizes_the_same(self):
        config = SimulationConfig.model_validate(
            {
                "components": [
                    {"componentId": name, "childSimulations": [{"componentId": name}]}
                    for name in ("Sum Agent", "Sum_Agent")
                ]
            }
        )
        ctx = MockingContext(strategy=None, components=config.components)
        set_execution_context(ctx, _mock_span_collector, "x")
        try:
            passed_on = get_child_simulation("Sum_Agent")
        finally:
            clear_execution_context()

        assert passed_on is not None
        assert passed_on["components"][0]["componentId"] == "Sum_Agent"

    def test_no_nested_simulation_outside_a_simulated_run(self):
        assert get_child_simulation("Sum Agent") is None

    @pytest.mark.asyncio
    async def test_raises_no_mock_found_for_unconfigured_tool(self):
        ctx = _make_context("my_tool")

        @mockable()
        async def other_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-5")
        # other_tool is not in components → falls through to real function
        with pytest.raises(NotImplementedError):
            await other_tool()

        clear_execution_context()


# ---------------------------------------------------------------------------
# Payload construction
# ---------------------------------------------------------------------------


class TestPayloadConstruction:
    @pytest.mark.asyncio
    async def test_arguments_are_sent_by_name(self):
        svc_mock = _make_service_mock({"status": 1, "simulatedOutput": "ok"})

        @mockable(name="my_tool")
        async def with_parameters(city: str, days: int = 1) -> str:
            raise NotImplementedError()

        @mockable(name="my_tool")
        async def with_kwargs(**kwargs: Any) -> str:
            raise NotImplementedError()

        @mockable(name="my_tool")
        async def with_extras(city: str, *more: str, **rest: Any) -> str:
            raise NotImplementedError()

        set_execution_context(_make_context("my_tool"), _mock_span_collector, "x")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            await with_parameters("Paris", days=3)
            await with_parameters("Paris")
            await with_kwargs(city="Paris")
            await with_extras("Paris", "Rome", unit="c")
            await with_extras("Paris")
        clear_execution_context()

        assert [call.args[0]["input"] for call in svc_mock.simulate.call_args_list] == [
            {"city": "Paris", "days": 3},
            {"city": "Paris", "days": 1},
            {"city": "Paris"},
            {"city": "Paris", "more": ["Rome"], "unit": "c"},
            {"city": "Paris"},
        ]

    @pytest.mark.asyncio
    async def test_a_call_that_does_not_fit_the_signature_is_sent_as_it_is(self):
        svc_mock = _make_service_mock({"status": 1, "simulatedOutput": "ok"})

        @mockable()
        async def my_tool(city: str) -> str:
            raise NotImplementedError()

        set_execution_context(_make_context("my_tool"), _mock_span_collector, "x")
        try:
            with patch(_SIMULATE_PATH, return_value=svc_mock):
                await my_tool("Paris", "Rome", days=3)
        finally:
            clear_execution_context()

        assert svc_mock.simulate.call_args.args[0]["input"] == {
            "args": ["Paris", "Rome"],
            "kwargs": {"days": 3},
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("execution_id", "run_id"),
        [
            (
                "8f14e45f-ceea-467f-a0e6-1b2c3d4e5f60",
                "8f14e45f-ceea-467f-a0e6-1b2c3d4e5f60",
            ),
            ("not-a-uuid", None),
        ],
    )
    async def test_execution_id_is_sent_as_run_id(
        self, execution_id: str, run_id: str | None
    ):
        svc_mock = _make_service_mock({"status": 1, "simulatedOutput": "ok"})

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(
            _make_context("my_tool"), _mock_span_collector, execution_id
        )
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            await my_tool()
        clear_execution_context()

        assert svc_mock.simulate.call_args.args[0]["runId"] == run_id

    @pytest.mark.asyncio
    async def test_payload_fields_sent_to_service(self):
        ctx = _make_context("my_tool", instruction="Do something", workload_id="wl-99")
        captured: list[dict[str, Any]] = []

        async def _capture(payload, **kwargs):
            captured.append(payload)
            return {"status": 1, "simulatedOutput": "ok"}

        svc_mock = MagicMock()
        svc_mock.simulate = _capture

        @mockable()
        async def my_tool(x: int) -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-6")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            await my_tool(x=42)

        assert len(captured) == 1
        p = captured[0]
        assert p["workloadId"] == "wl-99"
        assert p["componentId"] == "my_tool"
        assert p["componentType"] == "tool"
        assert p["simulationInstruction"] == "Do something"
        assert p["simulationStrategy"] == int(SimulationStrategy.LLM)
        assert p["workloadInfo"] == {"name": "test-run", "userInput": {"q": "hello"}}

        clear_execution_context()

    @pytest.mark.parametrize(
        ("configured", "is_used"),
        [
            (None, False),
            ({"type": "object", "properties": {}}, False),
            ({"type": "object", "description": "The weather and city"}, True),
            ({"type": "object", "title": "Output", "required": []}, False),
            ({"type": "object", "properties": {"sum": {"type": "integer"}}}, True),
            ({"type": "object", "additionalProperties": {"type": "string"}}, True),
            ({"type": "string"}, True),
        ],
    )
    async def test_an_empty_output_schema_gives_way_to_the_tools_own(
        self, configured: dict[str, Any] | None, is_used: bool
    ):
        ctx = _make_context()
        assert ctx.components
        ctx.components[0].output_schema = configured
        set_execution_context(ctx, _mock_span_collector, "exec-1")
        service = _make_service_mock({"status": 1, "simulatedOutput": {}})

        @mockable(
            name="my_tool",
            output_schema={
                "type": "object",
                "properties": {"reply": {"type": "string"}},
            },
        )
        async def my_tool() -> Any:
            return "real"

        with patch(_SIMULATE_PATH, return_value=service):
            await my_tool()
        clear_execution_context()

        sent = service.simulate.call_args.args[0]["outputSchema"]
        if is_used:
            assert sent == configured
        else:
            assert list(sent["properties"]) == ["reply"]

    @pytest.mark.parametrize(
        ("saved", "is_used"),
        [
            ({"type": "object", "properties": {"price": {"type": "number"}}}, False),
            ({"type": "array", "items": {"type": "integer"}}, True),
            ({"type": "string"}, True),
        ],
    )
    async def test_a_declared_list_wins_over_a_saved_object_schema(
        self, saved: dict[str, Any], is_used: bool
    ):
        ctx = _make_context()
        assert ctx.components
        ctx.components[0].output_schema = saved
        set_execution_context(ctx, _mock_span_collector, "exec-1")
        service = _make_service_mock({"status": 1, "simulatedOutput": []})
        declared = {"type": "array", "items": {"type": "string"}}

        @mockable(name="my_tool", output_schema=declared)
        async def my_tool() -> Any:
            return "real"

        with patch(_SIMULATE_PATH, return_value=service):
            await my_tool()
        clear_execution_context()

        sent = service.simulate.call_args.args[0]["outputSchema"]
        assert sent == (saved if is_used else declared)

    @pytest.mark.asyncio
    async def test_sync_mockable_also_works(self):
        ctx = _make_context("sync_tool")
        svc_mock = _make_service_mock({"status": 1, "simulatedOutput": 42})

        @mockable()
        def sync_tool() -> int:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-7")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            result = sync_tool()

        assert result == 42
        clear_execution_context()

    @pytest.mark.asyncio
    async def test_payload_includes_folder_key_from_config(self, monkeypatch):
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "folder-abc")
        ctx = _make_context("my_tool", workload_id="wl-fk")
        captured: list[dict[str, Any]] = []

        async def _capture(payload, **kwargs):
            captured.append(payload)
            return {"status": 1, "simulatedOutput": "ok"}

        svc_mock = MagicMock()
        svc_mock.simulate = _capture

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-fk")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            await my_tool()

        assert captured[0]["folderKey"] == "folder-abc"
        clear_execution_context()

    @pytest.mark.asyncio
    async def test_payload_folder_key_is_none_when_not_set(self, monkeypatch):
        monkeypatch.delenv("UIPATH_FOLDER_KEY", raising=False)
        ctx = _make_context("my_tool", workload_id="wl-fk2")
        captured: list[dict[str, Any]] = []

        async def _capture(payload, **kwargs):
            captured.append(payload)
            return {"status": 1, "simulatedOutput": "ok"}

        svc_mock = MagicMock()
        svc_mock.simulate = _capture

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-fk2")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            await my_tool()

        assert captured[0]["folderKey"] is None
        clear_execution_context()

    @pytest.mark.asyncio
    async def test_payload_uses_configured_component_id_not_invoked_name(self):
        """componentId in payload must be the configured ID, not the normalised call name."""
        ctx = MockingContext(
            strategy=None,
            name="run",
            inputs={},
            components=[
                ComponentSimulationConfig(
                    component_id="web search",
                    simulation_strategy=SimulationStrategy.LLM,
                )
            ],
        )
        captured: list[dict[str, Any]] = []

        async def _capture(payload, **kwargs):
            captured.append(payload)
            return {"status": 1, "simulatedOutput": "ok"}

        svc_mock = MagicMock()
        svc_mock.simulate = _capture

        @mockable()
        async def web_search() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-8")
        with patch(_SIMULATE_PATH, return_value=svc_mock):
            await web_search()

        assert captured[0]["componentId"] == "web search"
        clear_execution_context()


# ---------------------------------------------------------------------------
# _build_execution_history — uncovered branch (no context vars set)
# ---------------------------------------------------------------------------


class TestBuildExecutionHistory:
    def test_returns_none_when_context_vars_not_set(self):
        clear_execution_context()
        mocker = SimulateComponentMocker(_make_context())
        assert mocker._build_execution_history() is None

    def test_returns_none_when_spans_empty(self):
        from uipath.eval._execution_context import (
            execution_id_context,
            span_collector_context,
        )

        span_collector = MagicMock()
        span_collector.get_spans = MagicMock(return_value=[])
        span_collector_context.set(span_collector)
        execution_id_context.set("exec-id")

        mocker = SimulateComponentMocker(_make_context())
        assert mocker._build_execution_history() is None

        clear_execution_context()

    def test_returns_valid_trace_and_span_ids(self):
        from opentelemetry import context as context_api
        from opentelemetry import trace
        from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

        span_ctx = SpanContext(
            trace_id=0x1234567890ABCDEF1234567890ABCDEF,
            span_id=0xFEDCBA0987654321,
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
        span = NonRecordingSpan(context=span_ctx)
        token = context_api.attach(trace.set_span_in_context(span))
        try:
            trace_id, span_id = SimulateComponentMocker._get_span_context()
            assert trace_id == "1234567890abcdef1234567890abcdef"
            assert span_id == "fedcba0987654321"
        finally:
            context_api.detach(token)


class TestPayloadLogging:
    @pytest.mark.asyncio
    async def test_log_includes_trace_and_folder_key(self, monkeypatch, caplog):
        monkeypatch.setenv("UIPATH_FOLDER_KEY", "folder-log")
        ctx = _make_context("my_tool", workload_id="wl-log")
        svc_mock = _make_service_mock({"status": 1, "simulatedOutput": "ok"})

        @mockable()
        async def my_tool() -> str:
            raise NotImplementedError()

        set_execution_context(ctx, _mock_span_collector, "exec-log")
        import logging

        with caplog.at_level(
            logging.INFO, logger="uipath.eval.mocks._simulate_component_mocker"
        ):
            with patch(_SIMULATE_PATH, return_value=svc_mock):
                await my_tool()

        log_line = next(r.message for r in caplog.records if "calling API" in r.message)
        assert "folderKey=folder-log" in log_line
        assert "traceId=" in log_line
        assert "parentSpanId=" in log_line
        clear_execution_context()


# ---------------------------------------------------------------------------
# MockerFactory — unknown strategy raises ValueError
# ---------------------------------------------------------------------------


class TestMockerFactory:
    def test_raises_for_unknown_strategy(self):
        from uipath.eval.mocks._mocker_factory import MockerFactory

        ctx = MockingContext(
            strategy=UnknownMockingStrategy(type="future_strategy"),
            name="test",
            inputs={},
            components=None,
        )
        with pytest.raises(ValueError, match="Unknown mocking strategy"):
            MockerFactory.create(ctx)

    def test_raises_for_none_strategy_and_no_components(self):
        from uipath.eval.mocks._mocker_factory import MockerFactory

        ctx = MockingContext(strategy=None, name="test", inputs={}, components=None)
        with pytest.raises(ValueError, match="Unknown mocking strategy"):
            MockerFactory.create(ctx)


# ---------------------------------------------------------------------------
# is_tool_simulated — unknown strategy falls through to False
# ---------------------------------------------------------------------------


class TestIsToolSimulatedUnknownStrategy:
    def setup_method(self):
        clear_execution_context()

    def teardown_method(self):
        clear_execution_context()

    def test_returns_false_for_unknown_strategy(self):

        ctx = MockingContext(
            strategy=UnknownMockingStrategy(type="future_strategy"),
            name="test",
            inputs={},
            components=None,
        )
        mocking_context.set(ctx)
        assert is_tool_simulated("any_tool") is False


# ---------------------------------------------------------------------------
# SimulateComponentService — actual HTTP call
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.httpx_mock(assert_all_responses_were_requested=False)
async def test_simulate_component_service_http_call(
    httpx_mock: HTTPXMock, monkeypatch: MonkeyPatch
):
    monkeypatch.setenv("UIPATH_URL", "https://example.com/myorg/mytenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "token")

    httpx_mock.add_response(
        url="https://example.com/myorg/mytenant/agentsruntime_/api/execution/simulations/simulate-component",
        method="POST",
        json={"status": 1, "simulatedOutput": "result"},
    )

    service = _create_simulate_component_service()
    assert isinstance(service, SimulateComponentService)

    result = await service.simulate({"componentId": "my_tool"})
    assert result == {"status": 1, "simulatedOutput": "result"}


@pytest.mark.asyncio
@pytest.mark.httpx_mock(assert_all_responses_were_requested=False)
async def test_simulate_component_service_no_headers(
    httpx_mock: HTTPXMock, monkeypatch: MonkeyPatch
):
    monkeypatch.setenv("UIPATH_URL", "https://example.com/myorg/mytenant")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "token")

    httpx_mock.add_response(
        url="https://example.com/myorg/mytenant/agentsruntime_/api/execution/simulations/simulate-component",
        method="POST",
        json={"status": 0, "error": {"message": "boom"}},
    )

    service = _create_simulate_component_service()
    result = await service.simulate({"componentId": "my_tool"})
    assert result["status"] == 0
