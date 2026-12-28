"""Every placeholder in a default judge prompt reaches the judge filled."""

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from uipath.eval.evaluators import evaluator_factory
from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.evaluators.llm_judge_trajectory_evaluator import (
    TrajectoryEvaluationCriteria,
)
from uipath.eval.models.models import WorkloadExecution

PLACEHOLDER = re.compile(r"\{\{\s*\w+\s*\}\}")

# The low-code designer writes these two into every new agent project.
LEGACY_OUTPUT_PROMPT = """As an expert evaluator, analyze the semantic similarity of these JSON contents.
----
ExpectedOutput:
{{ExpectedOutput}}
----
ActualOutput:
{{ActualOutput}}
"""
LEGACY_TRAJECTORY_PROMPT = """As an expert evaluator, determine how well the agent did on a scale of 0-100.
----
UserOrSyntheticInputGivenToAgent:
{{UserOrSyntheticInput}}
----
SimulationInstructions:
{{SimulationInstructions}}
----
ExpectedAgentBehavior:
{{ExpectedAgentBehavior}}
----
AgentRunHistory:
{{AgentRunHistory}}
"""

EXECUTION = WorkloadExecution(
    agent_input={"question": "the user's question"},
    workload_output={"answer": "the actual answer"},
    workload_trace=[],
    expected_agent_behavior="the expected behavior",
    simulation_instructions="the simulation text",
)


def shipped_evaluators() -> list[Any]:
    folder = Path(evaluator_factory.__file__).parents[1] / "evaluators_types"
    found = []
    for path in sorted(folder.glob("*.json")):
        schema = json.loads(path.read_text())
        prompt = schema["evaluatorConfigSchema"]["properties"].get("prompt")
        if prompt:
            type_id = schema["evaluatorTypeId"]
            found.append(pytest.param(type_id, prompt["default"], id=path.stem))
    return found


def legacy_prompt(
    prompt: str,
    category: int,
    evaluator_type: int,
    run: WorkloadExecution = EXECUTION,
    expected: Any = None,
) -> str:
    evaluator: Any = EvaluatorFactory.create_evaluator(
        {
            "id": "legacy",
            "name": "legacy",
            "description": "",
            "category": category,
            "type": evaluator_type,
            "prompt": prompt,
            "model": "some-model",
            "targetOutputKey": "*",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
        }
    )
    expected = expected or {"answer": "the expected answer"}
    if category == 1:
        return evaluator._create_evaluation_prompt(
            expected_output=expected, actual_output=run.workload_output
        )
    return evaluator._create_evaluation_prompt(
        expected_agent_behavior=run.expected_agent_behavior,
        agent_run_history=run.workload_trace,
        workload_output=run.workload_output,
        agent_input=run.agent_input,
        simulation_instructions=run.simulation_instructions,
        expected_output=expected,
    )


def test_the_shipped_evaluators_with_a_prompt_are_found() -> None:
    assert len(shipped_evaluators()) >= 4


@pytest.mark.parametrize(("type_id", "prompt"), shipped_evaluators())
def test_a_shipped_default_prompt_is_filled(type_id: str, prompt: str) -> None:
    evaluator: Any = EvaluatorFactory.create_evaluator(
        {
            "version": "1.0",
            "id": "shipped",
            "evaluatorTypeId": type_id,
            "evaluatorConfig": {
                "name": "shipped",
                "prompt": prompt,
                "model": "some-model",
            },
        }
    )
    criteria = evaluator.evaluation_criteria_type.model_validate(
        {
            "expectedOutput": {"answer": "the expected answer"},
            "expectedAgentBehavior": "the expected behavior",
        }
    )
    filled = evaluator._create_evaluation_prompt(EXECUTION, criteria)
    assert PLACEHOLDER.search(prompt)
    assert not PLACEHOLDER.findall(filled)


@pytest.mark.parametrize(
    ("prompt", "category", "evaluator_type"),
    [(LEGACY_OUTPUT_PROMPT, 1, 5), (LEGACY_TRAJECTORY_PROMPT, 3, 7)],
)
def test_a_legacy_default_prompt_is_filled(
    prompt: str, category: int, evaluator_type: int
) -> None:
    assert not PLACEHOLDER.findall(legacy_prompt(prompt, category, evaluator_type))


def test_the_legacy_trajectory_judge_sees_the_input_and_the_simulation() -> None:
    filled = legacy_prompt(LEGACY_TRAJECTORY_PROMPT, 3, 7)
    assert 'GivenToAgent:\n{"question": "the user\'s question"}\n' in filled
    assert "SimulationInstructions:\nthe simulation text\n" in filled
    assert "ExpectedAgentBehavior:\nthe expected behavior\n" in filled
    assert "the actual answer" in filled


def test_a_missing_input_and_simulation_are_sent_empty() -> None:
    run = EXECUTION.model_copy(
        update={"agent_input": None, "simulation_instructions": ""}
    )
    filled = legacy_prompt(LEGACY_TRAJECTORY_PROMPT, 3, 7, run)
    assert "GivenToAgent:\n\n----\nSimulationInstructions:\n\n----" in filled


def test_a_legacy_trajectory_prompt_can_use_both_outputs() -> None:
    prompt = "{{ActualOutput}} {{ExpectedOutput}} {{ExpectedAgentBehavior}} {{AgentRunHistory}}"
    filled = legacy_prompt(prompt, 3, 7)
    assert filled.startswith(
        '{"answer": "the actual answer"} {"answer": "the expected answer"} '
    )


def test_the_same_number_reads_the_same_in_both_outputs() -> None:
    prompt = "{{ActualOutput}} {{ExpectedOutput}} {{ExpectedAgentBehavior}} {{AgentRunHistory}}"
    run = EXECUTION.model_copy(update={"workload_output": {"total": 10}})
    filled = legacy_prompt(prompt, 3, 7, run, expected={"total": 10.0})
    assert filled.startswith('{"total": 10} {"total": 10} ')


@pytest.mark.parametrize(
    ("output", "written"),
    [
        ({"due": date(2026, 3, 1)}, '{"due": "2026-03-01"}'),
        ({date(2026, 3, 1): 5}, "{datetime.date(2026, 3, 1): 5}"),
    ],
)
def test_an_output_with_dates_is_still_scored(output: Any, written: str) -> None:
    run = EXECUTION.model_copy(update={"workload_output": output})
    legacy_prompt(LEGACY_TRAJECTORY_PROMPT, 3, 7, run)
    prompt = "{{ActualOutput}} {{ExpectedAgentBehavior}} {{AgentRunHistory}}"
    assert legacy_prompt(prompt, 3, 7, run).startswith(written)


def test_an_unknown_placeholder_stays_as_typed() -> None:
    prompt = "{{MyOwn}} {{ UserOrSyntheticInput }} {{ExpectedAgentBehavior}} {{AgentRunHistory}}"
    filled = legacy_prompt(prompt, 3, 7)
    assert filled.startswith("{{MyOwn}} {{ UserOrSyntheticInput }} the expected")


def test_a_placeholder_inside_the_input_is_not_filled() -> None:
    run = EXECUTION.model_copy(update={"agent_input": {"q": "{{AgentRunHistory}}"}})
    filled = legacy_prompt(LEGACY_TRAJECTORY_PROMPT, 3, 7, run)
    assert '{"q": "{{AgentRunHistory}}"}' in filled


@pytest.mark.parametrize("kind", ["similarity", "simulation"])
def test_the_newer_evaluators_keep_a_placeholder_inside_the_input(kind: str) -> None:
    evaluator: Any = EvaluatorFactory.create_evaluator(
        {
            "id": "new",
            "version": "1.0",
            "evaluatorTypeId": f"uipath-llm-judge-trajectory-{kind}",
            "evaluatorConfig": {"name": "new", "model": "some-model"},
        }
    )
    typed = "{{SimulationInstructions}} {{ExpectedAgentBehavior}} {{AgentRunHistory}}"
    run = EXECUTION.model_copy(update={"agent_input": {"q": typed}})
    criteria = TrajectoryEvaluationCriteria(
        expected_agent_behavior="the expected behavior"
    )
    filled = evaluator._create_evaluation_prompt(run, criteria)
    assert str({"q": typed}) in filled
    assert ("the simulation text" in filled) == (kind == "simulation")


async def test_evaluate_passes_the_whole_run_to_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evaluator: Any = EvaluatorFactory.create_evaluator(
        {
            "id": "legacy",
            "name": "legacy",
            "description": "",
            "category": 3,
            "type": 7,
            "prompt": LEGACY_TRAJECTORY_PROMPT + "{{ExpectedOutput}}",
            "model": "some-model",
            "targetOutputKey": "*",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
        }
    )
    sent: list[str] = []

    async def judge(prompt: str) -> Any:
        sent.append(prompt)
        raise RuntimeError("stop here")

    monkeypatch.setattr(evaluator, "llm", object())
    object.__setattr__(evaluator, "_get_llm_response", judge)
    criteria = LegacyEvaluationCriteria.model_validate(
        {
            "expectedOutput": {"answer": "the expected answer"},
            "expectedAgentBehavior": "the expected behavior",
        }
    )
    await evaluator.evaluate(EXECUTION, criteria)
    [prompt] = sent
    assert not PLACEHOLDER.findall(prompt)
    for text in ("the user's question", "the simulation text", "the expected answer"):
        assert text in prompt
