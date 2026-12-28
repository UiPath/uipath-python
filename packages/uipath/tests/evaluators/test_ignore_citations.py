"""Citations in an agent reply do not count when outputs are compared."""

import json
import uuid
from typing import Any

import pytest

from uipath.eval.evaluators.contains_evaluator import ContainsEvaluator
from uipath.eval.evaluators.exact_match_evaluator import ExactMatchEvaluator
from uipath.eval.evaluators.json_similarity_evaluator import JsonSimilarityEvaluator
from uipath.eval.models.models import WorkloadExecution

KEY = "uipath__agent_response_messages"
CITATION = {"offset": 0, "length": 5, "sources": [{"title": "Policy", "number": 1}]}


def _reply(text: str, citations: list[Any], tool_input: Any = None) -> dict[str, Any]:
    return {
        KEY: [
            {
                "role": "assistant",
                "contentParts": [
                    {
                        "mimeType": "text/markdown",
                        "data": {"inline": text},
                        "citations": citations,
                    }
                ],
                "toolCalls": [{"name": "search", "input": tool_input or {}}],
            }
        ]
    }


async def _score(evaluator_type: Any, output: Any, expected: Any, key: Any) -> float:
    evaluator = evaluator_type.model_validate(
        {
            "evaluatorConfig": {"name": "test", "targetOutputKey": key},
            "id": str(uuid.uuid4()),
        }
    )
    execution = WorkloadExecution(
        agent_input={}, workload_output=output, workload_trace=[]
    )
    result = await evaluator.validate_and_evaluate_criteria(
        execution, {"expectedOutput": expected}
    )
    return result.score


@pytest.mark.parametrize("evaluator", [ExactMatchEvaluator, JsonSimilarityEvaluator])
@pytest.mark.parametrize("key", ["*", KEY, f"{KEY}[0].contentParts", [KEY]])
async def test_cited_reply_matches_the_same_text(evaluator: Any, key: Any) -> None:
    output = _reply("Hello", [CITATION])
    assert await _score(evaluator, output, _reply("Hello", []), key) == 1.0
    assert output == _reply("Hello", [CITATION])


async def test_cited_reply_matches_expected_json_text() -> None:
    expected = json.dumps(_reply("Hello", []))
    assert (
        await _score(ExactMatchEvaluator, _reply("Hello", [CITATION]), expected, KEY)
        == 1.0
    )


async def test_different_text_still_fails() -> None:
    assert (
        await _score(
            ExactMatchEvaluator, _reply("Hi", [CITATION]), _reply("Hello", []), "*"
        )
        == 0.0
    )


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ({"citations": [1]}, {"citations": []}),
        (
            _reply("Hello", [], {"citations": [1]}),
            _reply("Hello", [], {"citations": []}),
        ),
    ],
    ids=["own output field", "tool input"],
)
async def test_other_citations_fields_are_compared(output: Any, expected: Any) -> None:
    assert await _score(ExactMatchEvaluator, output, expected, "*") == 0.0


def test_other_evaluators_keep_citations() -> None:
    assert ContainsEvaluator.ignores_citations is False
