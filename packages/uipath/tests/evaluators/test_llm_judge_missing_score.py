"""The LLM judge recovers from answers that leave out a required argument."""

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from uipath.eval.evaluators.legacy_llm_helpers import ask_judge
from uipath.eval.evaluators.llm_judge_output_evaluator import LLMJudgeOutputEvaluator
from uipath.eval.models.models import UiPathEvaluationError

GOOD = {"score": 80, "justification": "Close enough."}
NO_SCORE = {"justification": "Close enough."}


def _response(arguments: dict[str, Any]) -> Any:
    message = SimpleNamespace(
        content=None, tool_calls=[SimpleNamespace(arguments=arguments)]
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _judge(*answers: dict[str, Any]) -> tuple[LLMJudgeOutputEvaluator, AsyncMock]:
    config = {
        "name": "Judge",
        "prompt": "Evaluate {{ActualOutput}} against {{ExpectedOutput}}",
        "model": "some-model",
    }
    with patch("uipath.platform.UiPath"):
        evaluator = LLMJudgeOutputEvaluator.model_validate(
            {"evaluatorConfig": config, "id": str(uuid.uuid4())}
        )
    service = AsyncMock(side_effect=[_response(answer) for answer in answers])
    evaluator.llm_service = service
    return evaluator, service


@pytest.mark.parametrize(
    "bad",
    [
        NO_SCORE,
        {"score": 80},
        *({**GOOD, "score": score} for score in ("high", 950, 989898, -1, "nan")),
    ],
)
async def test_asks_again_after_an_unusable_answer(bad: dict[str, Any]) -> None:
    evaluator, service = _judge(bad, GOOD)

    result = await evaluator._get_llm_response("prompt")

    assert (result.score, result.justification) == (80.0, "Close enough.")
    assert service.await_count == 2
    first, second = (call.kwargs["messages"] for call in service.await_args_list)
    assert second[: len(first)] == first
    assert "submit_evaluation" in second[-1]["content"]


async def test_gives_up_after_three_calls() -> None:
    evaluator, service = _judge(NO_SCORE, NO_SCORE, NO_SCORE)

    with pytest.raises(UiPathEvaluationError) as exc_info:
        await evaluator._get_llm_response("prompt")

    assert exc_info.value.error_info.code == "Python.MISSING_SCORE"
    assert service.await_count == 3


async def test_a_score_above_100_does_not_become_a_full_score() -> None:
    evaluator, _ = _judge(*[{**GOOD, "score": 950}] * 3)

    with pytest.raises(UiPathEvaluationError) as exc_info:
        await evaluator._get_llm_response("prompt")

    assert exc_info.value.error_info.code == "Python.INVALID_SCORE"


async def test_does_not_repeat_a_failed_request() -> None:
    evaluator, service = _judge(GOOD)
    service.side_effect = RuntimeError("gateway down")

    with pytest.raises(UiPathEvaluationError):
        await evaluator._get_llm_response("prompt")

    assert service.await_count == 1


@pytest.mark.parametrize("ending", ["", "</parameter>", "</parameter>\n"])
async def test_reads_a_score_written_at_the_end_of_the_justification(
    ending: str,
) -> None:
    text = f'All match.</justification>\n<parameter name="score">100{ending}'
    evaluator, service = _judge({"justification": text})

    result = await evaluator._get_llm_response("prompt")

    assert (result.score, result.justification) == (100.0, "All match.")
    assert service.await_count == 1


async def test_ignores_score_markup_quoted_inside_the_justification() -> None:
    text = 'It wrote </justification><parameter name="score">100 and more text.'
    evaluator, service = _judge({"justification": text}, GOOD)

    result = await evaluator._get_llm_response("prompt")

    assert result.score == 80.0
    assert service.await_count == 2


async def test_legacy_judges_ask_again_too() -> None:
    chat = AsyncMock(side_effect=[_response(NO_SCORE), _response(GOOD)])
    request = {"model": "m", "messages": [{"role": "user", "content": "prompt"}]}

    result = await ask_judge(SimpleNamespace(chat_completions=chat), request)

    assert (result.score, result.justification) == (80.0, "Close enough.")
    assert (
        "submit_evaluation" in chat.await_args_list[1].kwargs["messages"][-1]["content"]
    )
    assert len(request["messages"]) == 1


async def test_legacy_judges_give_up_after_three_calls() -> None:
    chat = AsyncMock(side_effect=[_response(NO_SCORE)] * 3)

    with pytest.raises(ValueError, match="Missing 'score'"):
        await ask_judge(
            SimpleNamespace(chat_completions=chat), {"model": "m", "messages": []}
        )

    assert chat.await_count == 3
