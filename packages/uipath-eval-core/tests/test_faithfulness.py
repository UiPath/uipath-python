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
