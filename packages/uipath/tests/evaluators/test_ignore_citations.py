"""Exact Match compares the citations of an agent reply only when the test asks for them."""

import json
import uuid
from typing import Any

import pytest

from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.contains_evaluator import ContainsEvaluator
from uipath.eval.evaluators.exact_match_evaluator import ExactMatchEvaluator
from uipath.eval.evaluators.legacy_exact_match_evaluator import (
    LegacyExactMatchEvaluator,
)
from uipath.eval.models.models import (
    ErrorEvaluationResult,
    LegacyEvaluatorCategory,
    LegacyEvaluatorType,
    WorkloadExecution,
)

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
    assert not isinstance(result, ErrorEvaluationResult)
    return result.score


async def _older_score(output: Any, expected: Any, key: str) -> Any:
    evaluator = LegacyExactMatchEvaluator.model_validate(
        {
            "id": "legacy",
            "category": LegacyEvaluatorCategory.Deterministic,
            "type": LegacyEvaluatorType.Equals,
            "name": "test",
            "description": "",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
            "targetOutputKey": key,
            "config": {},
            "llm_service": None,
        }
    )
    result = await evaluator.evaluate(
        WorkloadExecution(agent_input={}, workload_output=output, workload_trace=[]),
        LegacyEvaluationCriteria.model_validate(
            {"expectedOutput": expected, "expectedAgentBehavior": ""}
        ),
    )
    return result.score


KEYS = ["*", KEY, f"{KEY}[0].contentParts", [KEY]]
OTHER_CITATION = {**CITATION, "sources": [{"title": "Handbook", "number": 1}]}


@pytest.mark.parametrize("key", KEYS)
async def test_cited_reply_matches_the_same_text(key: Any) -> None:
    output = _reply("Hello", [CITATION])
    assert await _score(ExactMatchEvaluator, output, _reply("Hello", []), key) == 1.0
    assert output == _reply("Hello", [CITATION])


async def test_cited_reply_matches_expected_json_text() -> None:
    expected = json.dumps(_reply("Hello", []))
    assert (
        await _score(ExactMatchEvaluator, _reply("Hello", [CITATION]), expected, KEY)
        == 1.0
    )


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("as_text", [False, True])
@pytest.mark.parametrize(
    ("citations", "score"), [([CITATION], 1.0), ([OTHER_CITATION], 0.0), ([], 0.0)]
)
async def test_expected_citations_are_compared(
    citations: list[Any], score: float, as_text: bool, key: Any
) -> None:
    expected: Any = _reply("Hello", [CITATION])
    if as_text:
        expected = json.dumps(expected)
    output = _reply("Hello", citations)
    assert await _score(ExactMatchEvaluator, output, expected, key) == score


@pytest.mark.parametrize("citations", [[], [CITATION]])
async def test_same_json_text_still_matches(citations: list[Any]) -> None:
    text = json.dumps(_reply("Hello", citations))
    assert await _score(ExactMatchEvaluator, text, text, "*") == 1.0
    assert await _older_score(text, text, "*") is True


@pytest.mark.parametrize("own_field", ["has_citations", "citations"])
async def test_own_field_in_the_key_does_not_compare_the_citations(
    own_field: str,
) -> None:
    output = {**_reply("Hello", [CITATION]), own_field: True}
    expected = {**_reply("Hello", []), own_field: True}
    assert await _score(ExactMatchEvaluator, output, expected, [KEY, own_field]) == 1.0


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


@pytest.mark.parametrize("as_list", [False, True])
async def test_key_that_names_the_citations_compares_them(as_list: bool) -> None:
    path = f"{KEY}[0].contentParts[0].citations"
    key = [path] if as_list else path
    cited = _reply("Hello", [CITATION])
    assert await _score(ExactMatchEvaluator, cited, cited, key) == 1.0
    other = _reply("Hello", [OTHER_CITATION])
    assert await _score(ExactMatchEvaluator, cited, other, key) == 0.0
    uncited = _reply("Hello", [])
    assert await _score(ExactMatchEvaluator, cited, uncited, key) == 0.0


async def test_contains_still_searches_the_citations() -> None:
    evaluator = ContainsEvaluator.model_validate(
        {
            "evaluatorConfig": {"name": "test", "targetOutputKey": "*"},
            "id": str(uuid.uuid4()),
        }
    )
    execution = WorkloadExecution(
        agent_input={}, workload_output=_reply("Hello", [CITATION]), workload_trace=[]
    )
    result = await evaluator.validate_and_evaluate_criteria(
        execution, {"searchText": "Policy"}
    )
    assert result.score == 1.0


@pytest.mark.parametrize("key", ["*", KEY])
@pytest.mark.parametrize(
    ("expected_citations", "matches"),
    [([], True), ([CITATION], True), ([OTHER_CITATION], False)],
)
async def test_older_exact_match_follows_the_same_rule(
    expected_citations: list[Any], matches: bool, key: str
) -> None:
    output = _reply("Hello", [CITATION])
    expected = _reply("Hello", expected_citations)
    assert await _older_score(output, expected, key) is matches
