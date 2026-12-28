"""A judge reply that is missing or incomplete is asked again, and never becomes a score."""

import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval.evaluators._judge_retry import MAX_JUDGE_ATTEMPTS
from uipath.eval.evaluators.base_legacy_evaluator import LegacyEvaluationCriteria
from uipath.eval.evaluators.evaluator_factory import EvaluatorFactory
from uipath.eval.models import ErrorEvaluationResult, EvaluationResult
from uipath.eval.models.models import WorkloadExecution

PRECISION, FAITHFULNESS = 8, 9
NO_TOOL_CALL = None
LONG_ANSWER = (
    "Invoice INV-42 was issued by Contoso on 3 March. The total amount due is 240 USD."
)
DOCUMENTS = ["The total is 120 USD.", "Contoso\nInvoices", "Cafeteria menu"]
GOOD: dict[str, Any] = {
    "claim_selection": {"sentences": ["The total is 240 USD."]},
    "claim_disambiguation": {"disambiguated": [{"disambiguated": "It is 240 USD."}]},
    "claim_decomposition": {"claims": [{"claim": "The total is 240 USD."}]},
    "claim_stance_evaluation": {"stance": "CONTRADICTS"},
    "answer_statements": {"statements": ["The total is 240 USD."]},
    "submit_context_precision_evaluation": {
        "relevancies": [{"relevancy_score": score} for score in (90, 60, 0)]
    },
}


class Judge:
    """Gives the good reply for each tool, after the ones queued for it."""

    def __init__(self, **queued: list[Any]) -> None:
        self.queued = queued
        self.requests: list[tuple[str, str]] = []

    async def chat_completions(self, **request: Any) -> SimpleNamespace:
        name = request["tools"][0]["name"]
        self.requests.append((name, request["messages"][-1]["content"]))
        queue = self.queued.get(name)
        reply = queue.pop(0) if queue else GOOD[name]
        calls = None if reply is NO_TOOL_CALL else [SimpleNamespace(arguments=reply)]
        message = SimpleNamespace(tool_calls=calls, content="I can't do that.")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    def asked(self, name: str) -> int:
        return [asked for asked, _ in self.requests].count(name)


async def score(
    kind: int, judge: Any, answer: Any = LONG_ANSWER, lines: bool = False
) -> EvaluationResult:
    evaluator: Any = EvaluatorFactory.create_evaluator(
        {
            "id": "grounded",
            "name": "Grounded",
            "description": "",
            "category": 1,
            "type": kind,
            "model": "fixture-model",
            "targetOutputKey": "answer",
            "lineByLineEvaluation": lines,
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
        }
    )
    evaluator.llm = judge
    documents = [{"page_content": text} for text in DOCUMENTS]
    search = ReadableSpan(
        name="search",
        attributes={
            "openinference.span.kind": "RETRIEVER",
            "input.value": "INV-42 total",
            "output.value": json.dumps({"documents": documents}),
        },
    )
    return await evaluator.validate_and_evaluate_criteria(
        WorkloadExecution(
            agent_input={"question": "What is the total of INV-42?"},
            workload_output={"answer": answer},
            workload_trace=[search],
            expected_agent_behavior="",
        ),
        LegacyEvaluationCriteria(expected_output={}, expected_agent_behavior=""),
    )


BAD_REPLIES = [
    (FAITHFULNESS, "claim_selection", {}),
    (FAITHFULNESS, "claim_selection", {"sentences": "The total is 240 USD."}),
    (FAITHFULNESS, "claim_selection", {"sentences": '{"other": []}'}),
    (FAITHFULNESS, "claim_disambiguation", {}),
    (FAITHFULNESS, "claim_disambiguation", {"disambiguated": []}),
    (FAITHFULNESS, "claim_disambiguation", {"disambiguated": [{"original": "It"}]}),
    (FAITHFULNESS, "claim_decomposition", {}),
    (FAITHFULNESS, "claim_decomposition", {"claims": []}),
    (FAITHFULNESS, "claim_decomposition", {"claims": [{"claim": " "}]}),
    (FAITHFULNESS, "claim_stance_evaluation", {}),
    (FAITHFULNESS, "claim_stance_evaluation", {"stance": "MAYBE"}),
    (PRECISION, "submit_context_precision_evaluation", {}),
    *(
        (
            PRECISION,
            "submit_context_precision_evaluation",
            {"relevancies": [{"relevancy_score": value} for value in values]},
        )
        for values in ([100], [90, 60, 0, 0], [90, 60, 950], [90, 60, "high"])
    ),
    (
        PRECISION,
        "submit_context_precision_evaluation",
        {"relevancies": [{"relevancy_score": 90}, {"relevancy_score": 60}, {}]},
    ),
]
BAD_REPLIES += [
    (kind, tool, NO_TOOL_CALL)
    for kind, tool in dict.fromkeys((kind, tool) for kind, tool, _ in BAD_REPLIES)
]


@pytest.mark.parametrize(("kind", "tool", "reply"), BAD_REPLIES)
async def test_an_incomplete_reply_is_an_error_after_three_tries(
    kind: int, tool: str, reply: Any
) -> None:
    judge = Judge(**{tool: [reply] * MAX_JUDGE_ATTEMPTS})
    result = await score(kind, judge)
    assert isinstance(result, ErrorEvaluationResult)
    assert judge.asked(tool) == MAX_JUDGE_ATTEMPTS


@pytest.mark.parametrize(("kind", "tool", "reply"), BAD_REPLIES)
async def test_a_good_reply_on_the_next_try_is_scored(
    kind: int, tool: str, reply: Any
) -> None:
    judge = Judge(**{tool: [reply]})
    result = await score(kind, judge)
    assert not isinstance(result, ErrorEvaluationResult)
    assert result.score == (50 if kind == PRECISION else 0)
    assert any(tool in message for asked, message in judge.requests if asked == tool)


@pytest.mark.parametrize("kind", [PRECISION, FAITHFULNESS])
async def test_one_unusable_line_is_an_error_and_not_a_zero_in_the_average(
    kind: int,
) -> None:
    tool = "submit_context_precision_evaluation" if kind == 8 else "answer_statements"
    judge = Judge(**{tool: [GOOD[tool], *[NO_TOOL_CALL] * MAX_JUDGE_ATTEMPTS]})
    result = await score(kind, judge, "120 USD\n3 March", lines=True)
    assert isinstance(result, ErrorEvaluationResult)


@pytest.mark.parametrize("nested", [True, False])
@pytest.mark.parametrize(
    ("kind", "tool"),
    [(PRECISION, "submit_context_precision_evaluation")]
    + [(FAITHFULNESS, tool) for tool in list(GOOD)[:3]],
)
async def test_a_list_sent_as_json_text_is_read(
    kind: int, tool: str, nested: bool
) -> None:
    [(key, items)] = GOOD[tool].items()
    text = json.dumps({key: items} if nested else items)
    judge = Judge(**{tool: [{key: text}]})
    result = await score(kind, judge)
    assert not isinstance(result, ErrorEvaluationResult)
    assert result.score == (50 if kind == PRECISION else 0) and judge.asked(tool) == 1


async def test_an_empty_sentence_list_still_means_no_claims() -> None:
    result = await score(FAITHFULNESS, Judge(claim_selection=[{"sentences": []}]))
    assert not isinstance(result, ErrorEvaluationResult) and result.score == 100


@pytest.mark.parametrize("answer", ["240 USD", "2027-03-01", 240, "No", False, "Bo Li"])
async def test_a_short_answer_is_checked_as_a_statement_about_the_question(
    answer: Any,
) -> None:
    judge = Judge()
    result = await score(FAITHFULNESS, judge, answer)
    assert not isinstance(result, ErrorEvaluationResult) and result.score == 0
    [prompt] = [text for tool, text in judge.requests if tool == "answer_statements"]
    assert (
        "What is the total of INV-42?" in prompt and json.dumps(answer)[1:-1] in prompt
    )
    assert not judge.asked("claim_selection")


@pytest.mark.parametrize("reply", [NO_TOOL_CALL, {}, {"statements": [""]}])
async def test_a_short_answer_the_judge_did_not_restate_is_an_error(reply: Any) -> None:
    judge = Judge(answer_statements=[reply] * MAX_JUDGE_ATTEMPTS)
    result = await score(FAITHFULNESS, judge, "240 USD")
    assert isinstance(result, ErrorEvaluationResult)


async def test_a_short_answer_that_states_nothing_scores_100() -> None:
    result = await score(
        FAITHFULNESS, Judge(answer_statements=[{"statements": []}]), "Hello!"
    )
    assert not isinstance(result, ErrorEvaluationResult) and result.score == 100


async def test_each_chunk_is_marked_for_the_judge() -> None:
    judge = Judge()
    await score(PRECISION, judge)
    assert judge.requests[0][1].count("<chunk number=") == len(DOCUMENTS)


async def test_the_error_and_the_logs_hold_no_customer_text(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("base_legacy_evaluator", "legacy_llm_helpers"):
        # Direct, because CLI tests replace the root handlers.
        logger = logging.getLogger(f"uipath.eval.evaluators.{name}")
        monkeypatch.setattr(logger, "handlers", [caplog.handler])
    reply = {"stance": "The total is 240 USD, says Jane Doe"}
    judge = Judge(claim_stance_evaluation=[reply] * MAX_JUDGE_ATTEMPTS)
    result = await score(FAITHFULNESS, judge)
    assert isinstance(result, ErrorEvaluationResult) and "asking again" in caplog.text
    for text in ("Jane Doe", "240 USD", "INV-42"):
        assert text not in result.model_dump_json() + caplog.text


async def test_a_gateway_failure_is_an_error() -> None:
    judge = SimpleNamespace(chat_completions=AsyncMock(side_effect=RuntimeError))
    for kind in (PRECISION, FAITHFULNESS):
        assert isinstance(await score(kind, judge), ErrorEvaluationResult)
