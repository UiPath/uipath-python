"""Run history sent to the tool simulator stays bounded (AE-3075)."""

from typing import Any

from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval.mocks._llm_mocker import (
    MAX_RUN_HISTORY_CHARS,
    MAX_RUN_HISTORY_VALUE_CHARS,
    LLMMocker,
)

SYSTEM_PROMPT = "## Role\nYou schedule audience groups. " + "Policy text. " * 2_000


def _span(name: str, attributes: dict[str, Any]) -> ReadableSpan:
    return ReadableSpan(name=name, attributes=attributes)


def _tool(name: str, args: str, output: str, **extra: Any) -> ReadableSpan:
    return _span(
        name,
        {"input.value": args, "output.value": output, "tool.name": name, **extra},
    )


def _llm_turn(messages: list[str], **attributes: Any) -> ReadableSpan:
    return _span(
        "LLM",
        {
            "input.value": str([SYSTEM_PROMPT, *messages]),
            "output.value": "call next tool",
            **attributes,
        },
    )


def _agent_run(turns: int) -> list[ReadableSpan]:
    spans: list[ReadableSpan] = []
    messages: list[str] = []
    for i in range(turns):
        spans.append(_llm_turn(messages, **{"openinference.span.kind": "LLM"}))
        spans.append(_tool("get_group", f'{{"id": {i}}}', f'{{"group": {i}}}'))
        messages += [f"assistant: get_group {i}", f"tool: group {i}"]
    return spans


def test_tool_calls_are_kept_in_order() -> None:
    history = LLMMocker.spans_to_llm_context(_agent_run(3))

    assert history == (
        'Function: get_group\nInput: {"id": 0}\nOutput: {"group": 0}\n\n'
        'Function: get_group\nInput: {"id": 1}\nOutput: {"group": 1}\n\n'
        'Function: get_group\nInput: {"id": 2}\nOutput: {"group": 2}\n'
    )


def test_conversation_spans_do_not_repeat_the_system_prompt() -> None:
    spans = [
        _llm_turn([], **{"openinference.span.kind": "LLM"}),
        _llm_turn([], **{"openinference.span.kind": "CHAIN"}),
        _llm_turn([], **{"openinference.span.kind": "AGENT"}),
        _llm_turn([], span_type="completion"),
        _llm_turn([], span_type="llmCall"),
        _llm_turn([], span_type="agentRun"),
        _llm_turn([], span_type="llm_call"),
        _span(
            "LLM call",
            {
                "input.value": str([SYSTEM_PROMPT]),
                "output.value": "ok",
                "span_type": "function_call_async",
                "run_type": "uipath",
            },
        ),
        _tool("get_group", "{}", "{}", **{"openinference.span.kind": "TOOL"}),
    ]

    history = LLMMocker.spans_to_llm_context(spans)

    assert "## Role" not in history
    assert history.startswith("Function: get_group\n")


def test_plain_traced_functions_are_kept() -> None:
    spans = [_span("lookup", {"input.value": "{}", "output.value": "{}"})]

    assert LLMMocker.spans_to_llm_context(spans).startswith("Function: lookup\n")


def test_existing_filters_still_apply() -> None:
    spans = [
        _span("no_output", {"input.value": "{}"}),
        _tool("dropped", "{}", "{}", **{"telemetry.filter": "drop"}),
    ]

    assert LLMMocker.spans_to_llm_context(spans) == "(empty)"


def test_long_values_are_truncated() -> None:
    big = "x" * (MAX_RUN_HISTORY_VALUE_CHARS + 500)

    history = LLMMocker.spans_to_llm_context([_tool("dump", "{}", big)])

    assert (
        f"{'x' * MAX_RUN_HISTORY_VALUE_CHARS}... [truncated 500 characters]" in history
    )
    assert "x" * (MAX_RUN_HISTORY_VALUE_CHARS + 1) not in history


def test_history_keeps_the_newest_steps_within_the_limit() -> None:
    output = "y" * 9_000
    spans = [_tool(f"step_{i}", "{}", output) for i in range(30)]

    history = LLMMocker.spans_to_llm_context(spans)

    notice, _, body = history.partition("\n\n")
    assert len(history) <= MAX_RUN_HISTORY_CHARS
    assert notice.startswith("(") and "earlier steps omitted" in notice
    omitted = int(notice[1:].split()[0])
    assert f"Function: step_{omitted}\n" in body
    assert f"Function: step_{omitted - 1}\n" not in body
    assert body.rstrip().endswith(output)
    assert "Function: step_29\n" in body
    assert body.index("Function: step_28\n") < body.index("Function: step_29\n")


def test_history_grows_linearly_without_system_prompts() -> None:
    short = LLMMocker.spans_to_llm_context(_agent_run(5))
    long = LLMMocker.spans_to_llm_context(_agent_run(60))

    assert len(long) <= MAX_RUN_HISTORY_CHARS
    assert "## Role" not in long
    assert len(short) < len(long)


def test_limit_counts_the_notice_and_the_newlines_between_steps() -> None:
    entry_overhead = len("Function: step\nInput: {}\nOutput: \n")
    output = "z" * (10_000 - entry_overhead)
    spans = [_tool("step", "{}", output) for _ in range(10)]

    history = LLMMocker.spans_to_llm_context(spans)

    notice, _, body = history.partition("\n\n")
    assert notice == "(1 earlier steps omitted to fit the size limit)"
    assert len(history) <= MAX_RUN_HISTORY_CHARS
    assert body.count("Function: step\n") == 9


def test_history_that_fits_is_returned_whole() -> None:
    spans = [_tool(f"step_{i}", "{}", "w" * 9_000) for i in range(11)]

    history = LLMMocker.spans_to_llm_context(spans)

    assert len(history) <= MAX_RUN_HISTORY_CHARS
    assert "omitted" not in history
    assert history.count("Function: step_") == 11


def _sized(size: int) -> ReadableSpan:
    overhead = len("Function: step\nInput: {}\nOutput: \n")
    return _tool("step", "{}", "q" * (size - overhead))


def test_notice_fits_inside_the_limit() -> None:
    # The newest ten steps fill 99,990 characters, which fit on their own but
    # not together with the notice that the older step's removal adds.
    spans = [_sized(100), _sized(9_981), *[_sized(10_000) for _ in range(9)]]

    history = LLMMocker.spans_to_llm_context(spans)

    assert len(history) <= MAX_RUN_HISTORY_CHARS
    assert history.startswith("(2 earlier steps omitted to fit the size limit)\n")
