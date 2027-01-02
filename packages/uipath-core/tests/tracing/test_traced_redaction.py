"""Regression tests for trace input redaction and non-recording spans."""

import json
from dataclasses import dataclass
from enum import Enum
from typing import Any

from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from uipath.core.tracing import traced
from uipath.core.tracing._utils import (
    set_span_input_attributes,
    set_span_output_attributes,
)


class Color(Enum):
    RED = "red"


@dataclass
class Point:
    x: int
    y: int


def test_input_processor_receives_original_bytes_and_redacts_before_serializing(
    span_capture: Any,
) -> None:
    payload = bytes(range(256)) * 4096
    received: dict[str, Any] = {}

    def redact(inputs: dict[str, Any]) -> dict[str, Any]:
        received["content"] = inputs["content"]
        return {**inputs, "content": "<Redacted Binary Content>"}

    @traced(input_processor=redact)
    def upload(content: bytes) -> None:
        return None

    upload(payload)

    spans = span_capture.get_spans()
    assert len(spans) == 1
    assert received["content"] is payload
    assert spans[0].attributes["input.value"] == (
        '{"content": "<Redacted Binary Content>"}'
    )
    assert len(spans[0].attributes["input.value"]) < 1024


def test_input_processor_keeps_json_like_values_for_complex_arguments(
    span_capture: Any,
) -> None:
    payload = b"\x00\xff" * 1024
    received: dict[str, Any] = {}

    def process(inputs: dict[str, Any]) -> dict[str, Any]:
        received.update(inputs)
        return {**inputs, "content": "<Redacted Binary Content>"}

    @traced(input_processor=process)
    def upload(
        content: bytes, point: Point, color: Color, items: tuple[int, ...]
    ) -> None:
        return None

    upload(payload, Point(1, 2), Color.RED, (3, 4))

    assert received["content"] is payload
    assert received["point"] == {"x": 1, "y": 2}
    assert received["color"] == "red"
    assert received["items"] == [3, 4]


class _ExplodingValue:
    def __str__(self) -> str:
        raise AssertionError("non-recording spans must not serialize values")


def test_traced_with_recording_false_skips_serialization(span_capture: Any) -> None:
    value = _ExplodingValue()

    @traced(recording=False)
    def run(item: _ExplodingValue) -> _ExplodingValue:
        return item

    assert run(value) is value
    assert list(span_capture.get_spans()) == []


def test_non_recording_span_skips_input_and_output_serialization() -> None:
    value = _ExplodingValue()
    span = NonRecordingSpan(
        SpanContext(
            trace_id=1,
            span_id=2,
            is_remote=False,
            trace_flags=TraceFlags(0x00),
        )
    )

    set_span_input_attributes(
        span,
        trace_name="run",
        wrapped_func=lambda item: item,
        args=(value,),
        kwargs={},
        span_type="function_call_sync",
        run_type=None,
        input_processor=lambda inputs: {"item": str(inputs["item"])},
    )
    set_span_output_attributes(span, result=value, output_processor=None)


def test_input_processor_receives_original_bytes_inside_pydantic_model(
    span_capture: Any,
) -> None:
    from pydantic import BaseModel

    class Document(BaseModel):
        name: str
        content: bytes

    payload = bytes(range(256)) * 4096
    document = Document(name="case.pdf", content=payload)
    received: dict[str, Any] = {}

    def redact(inputs: dict[str, Any]) -> dict[str, Any]:
        received["content"] = inputs["document"]["content"]
        return {
            "document": {
                "name": inputs["document"]["name"],
                "content": "<Redacted Binary Content>",
            }
        }

    @traced(input_processor=redact)
    def upload(document: Document) -> None:
        return None

    upload(document)

    spans = span_capture.get_spans()
    assert len(spans) == 1
    assert received["content"] is payload
    raw_input = spans[0].attributes["input.value"]
    assert json.loads(raw_input) == {
        "document": {
            "name": "case.pdf",
            "content": "<Redacted Binary Content>",
        }
    }
    assert len(raw_input) < 1024
