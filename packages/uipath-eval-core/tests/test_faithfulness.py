import pytest

from uipath_eval_core.faithfulness import faithfulness, grounded, sources


def test_contradiction_overrides_support() -> None:
    assert faithfulness([grounded(["A"], []), grounded(["A"], ["B"])]) == 50
    assert faithfulness([]) == 100
    assert not grounded([], [])


def test_prompt_order_and_filtering() -> None:
    spans = [
        {"type": "toolCall", "toolType": 0, "toolName": "skip", "result": 1},
        {"type": "toolCall", "toolType": 3, "toolName": "KB", "result": [False, 0]},
    ]
    data = sources(spans, system_prompt="system", user_prompt="user")
    assert [s["content"] for s in data] == ["system", "user", "false", "0"]


@pytest.mark.parametrize("kind", ["TOOL", "TOOL_CALL", "toolCall", "RETRIEVER"])
@pytest.mark.parametrize(
    "output, content", [("3 degrees", "3 degrees"), ("[1, 2]", "[1, 2]")]
)
def test_every_tool_result_shape_is_evidence(kind, output, content) -> None:
    span = {"openinference.span.kind": kind, "output.value": output}
    assert [s["content"] for s in sources([span])] == [content]


def test_an_agent_to_agent_call_is_evidence() -> None:
    span = {
        "type": "toolCall",
        "openinference.span.kind": "toolCall",
        "output.value": "The invoice is paid.",
    }
    assert [s["content"] for s in sources([span])] == ["The invoice is paid."]


@pytest.mark.parametrize("output", [None, "", "null"])
def test_a_call_without_a_result_is_not_evidence(output) -> None:
    span = {"openinference.span.kind": "toolCall", "output.value": output}
    assert sources([span]) == []
