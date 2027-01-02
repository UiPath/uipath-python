"""Trace input helpers for redacting file payloads."""

from typing import Any


def redact_upload_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    """Replace uploaded file content and paths with placeholders for spans."""
    processed_inputs = inputs.copy()
    if "source_path" in processed_inputs:
        processed_inputs["source_path"] = f"<File at {processed_inputs['source_path']}>"
    if "content" in processed_inputs:
        if isinstance(processed_inputs["content"], str):
            processed_inputs["content"] = "<Redacted String Content>"
        else:
            processed_inputs["content"] = "<Redacted Binary Content>"
    return processed_inputs
