"""Tests for tool results that are plain objects."""

import json
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from uipath.eval._helpers.evaluators_helpers import extract_tool_calls_outputs


def _output_of(value: Any) -> str:
    span = ReadableSpan(
        name="lookup",
        start_time=0,
        end_time=1,
        attributes={"tool.name": "lookup", "output.value": value},
    )
    return extract_tool_calls_outputs([span])[0].output


@pytest.mark.parametrize(
    "result",
    [
        {"price": 3},
        {"name": "café", "tags": ["a", {"b": None}], "ok": True},
        {"data": "some data"},
        {"data": {"price": 3}},
        {"data": None},
        {"blocks": 2},
        {"blocks": ["a"], "raw_output": 1},
        {"update": {"messages": 2}},
        {},
    ],
)
def test_live_and_stored_object_read_as_the_same_json(result: dict[str, Any]) -> None:
    expected = json.dumps(result, ensure_ascii=False)

    assert _output_of(json.dumps(result)) == expected
    assert _output_of(json.dumps(result, separators=(",", ":"))) == expected
    assert _output_of(result) == expected


def test_langgraph_command_reads_the_tool_message() -> None:
    tool = {"type": "tool", "data": {"content": '{"price":3}', "id": "lc_1"}}
    human = {"type": "human", "data": {"content": "note"}}
    command: dict[str, Any] = {
        "graph": None,
        "update": {"messages": [human, tool]},
        "resume": None,
        "goto": [],
    }

    assert _output_of(command) == '{"price":3}'
    assert _output_of(json.dumps(command)) == '{"price":3}'


@pytest.mark.parametrize("message", [{"content": ""}, {"data": {"content": ""}}])
def test_message_with_empty_content_stays_empty(message: dict[str, Any]) -> None:
    assert _output_of(message) == ""
    assert _output_of(json.dumps(message)) == ""


def test_object_in_content_keeps_its_python_text() -> None:
    message = {"content": {"price": 3}}

    assert _output_of(message) == "{'price': 3}"
    assert _output_of(json.dumps(message)) == "{'price': 3}"


@pytest.mark.parametrize(
    "blocks, expected",
    [
        ([{"text": "{'price': 3}"}], "{'price': 3}"),
        ([{"text": "a"}, {"text": "b"}], "a\nb"),
        ([{"url": "https://example.com/a.png"}], ""),
        ([], ""),
    ],
)
def test_llamaindex_result_reads_its_text_blocks(
    blocks: list[dict[str, Any]], expected: str
) -> None:
    message = {"blocks": blocks, "tool_name": "lookup", "raw_output": {"price": 3}}

    assert _output_of(message) == expected
    assert _output_of(json.dumps(message)) == expected


@pytest.mark.parametrize("blocks", [{"price": 3}, ["a"], None])
def test_result_with_other_blocks_is_a_plain_object(blocks: Any) -> None:
    result = {"blocks": blocks, "tool_name": "lookup", "raw_output": 3}

    assert _output_of(result) == json.dumps(result)


@pytest.mark.parametrize("result", [[{"price": 3}], ["a", None], []])
def test_stored_list_keeps_its_python_text(result: list[Any]) -> None:
    assert _output_of(result) == str(result)
