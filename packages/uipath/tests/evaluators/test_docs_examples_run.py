"""Run the Python examples straight from the pages in docs/eval."""

import ast
import inspect
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from uipath.eval.evaluators.llm_as_judge_evaluator import LLMJudgeMixin

DOCS = Path(__file__).parents[2] / "docs" / "eval"
PAGES = sorted(DOCS.glob("*.md"))

# Sections of custom_evaluators.md that show part of a class or deliberately wrong code.
FRAGMENTS = {
    "2. Error Handling",
    "5. Detailed Results",
    "Generic Type Parameters",
    "Pattern 3: Multi-Step Validation",
    "Class Not Inheriting from BaseEvaluator",
    "Type Inconsistency",
}


async def _fake_llm(**_: Any) -> Any:
    call = SimpleNamespace(
        id="call_1",
        name="submit_evaluation",
        arguments={"score": 95, "justification": "Same meaning."},
    )
    message = SimpleNamespace(content=None, tool_calls=[call])
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


async def _run(source: str, filename: str, namespace: dict[str, Any]) -> None:
    code = compile(source, filename, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    result = eval(code, namespace)
    if inspect.iscoroutine(result):
        await result


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
async def test_examples_run_and_print_the_documented_score(
    page: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(LLMJudgeMixin, "_get_llm_service", lambda self: _fake_llm)
    text = page.read_text(encoding="utf-8")
    # Later examples on a page reuse the imports of earlier ones.
    namespace: dict[str, Any] = {"__name__": "docs_example"}

    for block in re.finditer(r"^```python\n(.*?)^```$", text, re.M | re.S):
        before = text[: block.start()]
        if re.findall(r"^##+ (.+)$", before, re.M)[-1] in FRAGMENTS:
            continue
        # Blank lines keep the page's line numbers in a traceback.
        source = "\n" * (before.count("\n") + 1) + block[1]
        await _run(source, str(page), namespace)

        printed = re.findall(r"^Score: (.+)$", capsys.readouterr().out, re.M)
        comments = re.findall(r'^print\(f"Score: .*?"\)(.*)$', block[1], re.M)
        assert len(printed) == len(comments)
        for score, comment in zip(printed, comments, strict=True):
            documented = re.search(r"\d+\.\d+", comment)
            if documented:
                assert float(score) == pytest.approx(float(documented[0]), abs=0.01)
            else:
                assert float(score) > 0  # An evaluator that fails scores 0.

    # The page on custom evaluators also shows a test function: run it too.
    if "test_custom_evaluator" in namespace:
        await namespace["test_custom_evaluator"]()
