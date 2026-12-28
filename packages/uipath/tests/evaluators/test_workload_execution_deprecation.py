"""Tests for the ``AgentExecution`` -> ``WorkloadExecution`` rename (v2.12.0).

Covers the deprecated class and field names, and the positional-dispatch contract
that keeps custom evaluators using the old ``agent_execution`` parameter name working.
"""

import importlib
import inspect
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval._helpers.evaluators_helpers import trace_to_str
from uipath.eval.evaluators.exact_match_evaluator import ExactMatchEvaluator
from uipath.eval.evaluators.llm_judge_output_evaluator import LLMJudgeOutputEvaluator
from uipath.eval.models import (
    LLMResponse,
    NumericEvaluationResult,
    WorkloadExecution,
)


@pytest.mark.parametrize(
    "module_path",
    ["uipath.eval.models", "uipath.eval.models.models"],
)
def test_agent_execution_alias_warns_and_resolves(module_path: str) -> None:
    """Accessing the legacy ``AgentExecution`` name warns and returns the new class."""
    module = importlib.import_module(module_path)

    with pytest.warns(FutureWarning, match="AgentExecution is deprecated"):
        legacy = module.AgentExecution

    assert legacy is WorkloadExecution


@pytest.mark.parametrize(
    "module_path",
    ["uipath.eval.models", "uipath.eval.models.models"],
)
def test_unknown_attribute_raises(module_path: str) -> None:
    """Unknown attributes still raise ``AttributeError`` via the module ``__getattr__``."""
    module = importlib.import_module(module_path)

    with pytest.raises(AttributeError, match="does_not_exist"):
        _ = module.does_not_exist


SPAN = ReadableSpan(name="get_price")


def test_old_field_names_read_the_new_fields() -> None:
    execution = WorkloadExecution(
        agent_input={}, workload_output={"result": "ok"}, workload_trace=[SPAN]
    )

    with pytest.warns(FutureWarning, match="use workload_output instead") as seen:
        assert execution.agent_output == {"result": "ok"}
    # The warning points at the evaluator's own line.
    assert seen[0].filename == __file__
    with pytest.warns(FutureWarning, match="use workload_trace instead"):
        assert execution.agent_trace == [SPAN]


@pytest.mark.parametrize("trace", [[SPAN], (SPAN,)])
def test_old_field_names_build_an_execution(trace: Any) -> None:
    old_names: dict[str, Any] = {"agent_output": "ok", "agent_trace": trace}

    with pytest.warns(FutureWarning, match="agent_(output|trace)") as seen:
        execution = WorkloadExecution(agent_input={}, **old_names)

    assert [w.filename for w in seen] == [__file__, __file__]
    assert execution.workload_output == "ok"
    assert execution.workload_trace == [SPAN]


def test_old_field_names_change_a_copy() -> None:
    execution = WorkloadExecution(
        agent_input={}, workload_output="first", workload_trace=[SPAN]
    )

    with pytest.warns(FutureWarning, match="agent_output") as seen:
        copied = execution.model_copy(update={"agent_output": "second"})

    assert seen[0].filename == __file__
    assert copied.workload_output == "second"
    assert copied.workload_trace == [SPAN]
    assert execution.workload_output == "first"


def test_old_field_names_can_be_assigned() -> None:
    execution = WorkloadExecution(
        agent_input={}, workload_output="first", workload_trace=[]
    )

    with pytest.warns(FutureWarning, match="agent_(output|trace)") as seen:
        execution.agent_output = "second"
        execution.agent_trace = [SPAN]

    assert [w.filename for w in seen] == [__file__, __file__]
    assert execution.workload_output == "second"
    assert execution.workload_trace == [SPAN]


def test_the_new_name_wins_over_the_old_one() -> None:
    old_names: dict[str, Any] = {"agent_output": "old"}
    with pytest.warns(FutureWarning, match="agent_output"):
        execution = WorkloadExecution(
            agent_input={}, workload_output="new", workload_trace=[], **old_names
        )
    assert execution.workload_output == "new"


def test_old_field_names_stay_out_of_the_dump_and_the_schema() -> None:
    execution = WorkloadExecution(
        agent_input={}, workload_output="ok", workload_trace=[]
    )

    fields = {
        "agent_input",
        "workload_output",
        "workload_trace",
        "expected_agent_behavior",
        "simulation_instructions",
    }
    assert set(execution.model_dump()) == fields
    assert set(WorkloadExecution.model_fields) == fields


async def test_an_evaluator_with_the_old_names_still_scores() -> None:
    class OldEvaluator(ExactMatchEvaluator):
        async def evaluate(self, agent_execution, evaluation_criteria):
            called = [span.name for span in agent_execution.agent_trace]
            done = agent_execution.agent_output["output"] == "done"
            return NumericEvaluationResult(
                score=float(done and called == ["get_price"])
            )

    evaluator = OldEvaluator.model_validate(
        {"evaluatorConfig": {"name": "Old"}, "id": str(uuid.uuid4())}
    )
    execution = WorkloadExecution(
        agent_input={}, workload_output={"output": "done"}, workload_trace=[SPAN]
    )

    with pytest.warns(FutureWarning):
        result = await evaluator.validate_and_evaluate_criteria(
            execution, {"expected_output": {}}
        )

    assert isinstance(result, NumericEvaluationResult)
    assert result.score == 1.0


async def test_old_keyword_reaches_the_built_in_evaluator() -> None:
    class CustomEvaluator(ExactMatchEvaluator):
        async def evaluate(self, agent_execution, evaluation_criteria):
            arguments: dict[str, Any] = {
                "agent_execution": agent_execution,
                "evaluation_criteria": evaluation_criteria,
            }
            return await super().evaluate(**arguments)

    evaluator = CustomEvaluator.model_validate(
        {"evaluatorConfig": {"name": "Custom"}, "id": str(uuid.uuid4())}
    )
    execution = WorkloadExecution(
        agent_input={}, workload_output={"output": "ok"}, workload_trace=[]
    )
    old_keyword: dict[str, Any] = {
        "agent_execution": execution,
        "evaluation_criteria": {"expected_output": {"output": "ok"}},
    }

    with pytest.warns(FutureWarning, match="use workload_execution=") as seen:
        result = await evaluator.validate_and_evaluate_criteria(**old_keyword)

    assert {w.filename for w in seen} == {__file__}
    assert len(seen) == 2
    assert isinstance(result, NumericEvaluationResult), result
    assert result.score == 1.0


async def test_async_methods_can_still_be_patched() -> None:
    method = "validate_and_evaluate_criteria"

    assert inspect.iscoroutinefunction(getattr(ExactMatchEvaluator, method))
    with patch.object(ExactMatchEvaluator, method) as patched:
        assert isinstance(patched, AsyncMock)


def judge_with(prompt_method: Any) -> LLMJudgeOutputEvaluator:
    judge_class: Any = type(
        "Judge",
        (LLMJudgeOutputEvaluator,),
        {"_create_evaluation_prompt": prompt_method},
    )
    return judge_class.model_validate(
        {
            "evaluatorConfig": {
                "name": "Judge",
                "model": "any",
                "prompt": "{{ActualOutput}} or {{ExpectedOutput}}",
            },
            "id": str(uuid.uuid4()),
        }
    )


def old_name(self, agent_execution, evaluation_criteria):
    # Hands the old keyword on to the built-in prompt as well.
    arguments: dict[str, Any] = {
        "agent_execution": agent_execution,
        "evaluation_criteria": evaluation_criteria,
    }
    return "Mine. " + LLMJudgeOutputEvaluator._create_evaluation_prompt(
        self, **arguments
    )


def new_name(self, workload_execution, evaluation_criteria):
    return "Mine. " + LLMJudgeOutputEvaluator._create_evaluation_prompt(
        self, workload_execution, evaluation_criteria
    )


def any_keywords(self, **kwargs):
    return new_name(self, **kwargs)


def keywords_only(self, *, workload_execution, evaluation_criteria):
    return new_name(self, workload_execution, evaluation_criteria)


def other_order(self, evaluation_criteria, workload_execution):
    return new_name(self, workload_execution, evaluation_criteria)


@pytest.mark.filterwarnings("ignore:agent_execution= is deprecated")
@pytest.mark.parametrize(
    "prompt_method", [old_name, new_name, any_keywords, keywords_only, other_order]
)
async def test_an_overridden_judge_prompt_still_scores(prompt_method: Any) -> None:
    judge = judge_with(prompt_method)
    prompts: list[str] = []

    async def answer(prompt: str) -> LLMResponse:
        prompts.append(prompt)
        return LLMResponse(score=100, justification="ok")

    object.__setattr__(judge, "_get_llm_response", answer)
    execution = WorkloadExecution(
        agent_input={}, workload_output="a", workload_trace=[]
    )
    result = await judge.validate_and_evaluate_criteria(
        execution, {"expected_output": "b"}
    )

    assert isinstance(result, NumericEvaluationResult), result
    assert result.score == 1.0
    assert prompts[0].startswith("Mine. a or b")


def test_old_keywords_reach_the_helpers() -> None:
    old_trace: dict[str, Any] = {"agent_trace": [SPAN]}
    with pytest.warns(FutureWarning, match="use workload_trace=") as seen:
        assert trace_to_str(**old_trace) == trace_to_str([SPAN])
    assert seen[0].filename == __file__

    evaluator = ExactMatchEvaluator.model_validate(
        {"evaluatorConfig": {"name": "Exact"}, "id": str(uuid.uuid4())}
    )
    old_execution: dict[str, Any] = {
        "agent_execution": WorkloadExecution(
            agent_input={}, workload_output={"output": "ok"}, workload_trace=[]
        )
    }
    with pytest.warns(FutureWarning, match="use workload_execution="):
        assert evaluator._get_actual_output(**old_execution) is not None


def test_the_warning_is_shown_from_an_imported_evaluator(tmp_path: Path) -> None:
    (tmp_path / "old_evaluator.py").write_text(
        "def read(execution):\n    return execution.agent_output\n"
    )
    script = (
        "from uipath.eval.models import WorkloadExecution\n"
        "from old_evaluator import read\n"
        "read(WorkloadExecution(agent_input={}, workload_output='', workload_trace=[]))\n"
    )

    # A new interpreter, because pytest shows every warning.
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
    assert "agent_output is deprecated" in result.stderr


async def test_old_param_name_still_dispatches_positionally() -> None:
    """A custom evaluator overriding ``evaluate`` with the old ``agent_execution``
    parameter name keeps working, because the base dispatches positionally.
    """

    class CustomEvaluator(ExactMatchEvaluator):
        # Deliberately uses the pre-2.12.0 parameter name.
        async def evaluate(self, agent_execution, evaluation_criteria):
            return await super().evaluate(agent_execution, evaluation_criteria)

    evaluator = CustomEvaluator.model_validate(
        {
            "evaluatorConfig": {"name": "CustomExactMatch", "case_sensitive": True},
            "id": str(uuid.uuid4()),
        }
    )
    workload_execution = WorkloadExecution(
        agent_input={},
        workload_output={"output": "Test output"},
        workload_trace=[],
    )
    raw_criteria = {"expected_output": {"output": "Test output"}}

    # Called positionally (as the runtime does) — must not raise TypeError.
    result = await evaluator.validate_and_evaluate_criteria(
        workload_execution, raw_criteria
    )

    assert isinstance(result, NumericEvaluationResult)
    assert result.score == 1.0
