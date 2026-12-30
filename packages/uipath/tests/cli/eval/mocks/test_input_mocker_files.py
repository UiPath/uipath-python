"""An input written by an LLM has no file to give, so it must not make one up (AE-3889)."""

from typing import Any

import pytest

from uipath.eval.mocks import _input_mocker
from uipath.eval.mocks._input_mocker import generate_llm_input
from uipath.eval.mocks._mocker import UiPathInputMockingError
from uipath.eval.mocks._types import InputMockingStrategy, ModelSettings

FILES: dict[str, dict[str, Any]] = {
    "agent reference": {"$ref": "#/definitions/job-attachment"},
    "resource kind": {"type": "object", "x-uipath-resource-kind": "JobAttachment"},
    "file type": {"type": "file"},
    "definition of any name": {"$ref": "#/$defs/Scan"},
    "list": {"type": "array", "items": {"$ref": "#/$defs/Scan"}},
    "optional in a coded agent": {
        "anyOf": [{"$ref": "#/$defs/Scan"}, {"type": "null"}]
    },
    "inside an object": {
        "type": "object",
        "required": ["f"],
        "properties": {"f": {"type": "file"}},
    },
}
SCAN = {"type": "object", "x-uipath-resource-kind": "JobAttachment"}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The arguments of each LLM call."""
    monkeypatch.setenv("UIPATH_URL", "https://example.com")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "test-token")
    calls: list[dict[str, Any]] = []

    async def answer(_: Any, messages: Any, **kwargs: Any) -> Any:
        calls.append({"prompt": messages[0]["content"], **kwargs})
        return {"id": "A-1"}

    monkeypatch.setattr(_input_mocker, "generate_structured_output", answer)
    return calls


async def _generate(schema: dict[str, Any]) -> dict[str, Any]:
    strategy = InputMockingStrategy(prompt="An order", model=ModelSettings(model="m"))
    return await generate_llm_input(strategy, schema, "", {})


def _schema(file: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "required": required,
        "properties": {"id": {"type": "string"}, "document": file},
        "$defs": {"Scan": SCAN},
    }


@pytest.mark.parametrize("file", FILES.values(), ids=FILES)
async def test_an_input_that_needs_a_file_is_refused_with_the_field_name(
    sent: list[dict[str, Any]], file: dict[str, Any]
) -> None:
    schema = _schema(file, ["id", "document"])

    with pytest.raises(UiPathInputMockingError, match="needs a file: 'document'"):
        await _generate(schema)
    assert sent == []


@pytest.mark.parametrize("file", FILES.values(), ids=FILES)
async def test_an_optional_file_is_not_shown_to_the_model(
    sent: list[dict[str, Any]], file: dict[str, Any]
) -> None:
    schema = _schema(file, ["id"])

    assert await _generate(schema) == {"id": "A-1"}
    assert "document" not in sent[0]["prompt"]
    assert list(sent[0]["schema"]["properties"]) == ["id"]
    # The runtime passes its own schema, which the agent still needs.
    assert "document" in schema["properties"]


async def test_a_file_inside_a_list_is_left_out_and_the_rest_is_kept(
    sent: list[dict[str, Any]],
) -> None:
    line = {
        "type": "object",
        "required": ["sku"],
        "properties": {
            "sku": {"type": "string"},
            "label": FILES["optional in a coded agent"],
            "logo": {"anyOf": [{"type": "string"}, SCAN]},
            "parts": {"type": "array", "items": {"$ref": "#/$defs/Line"}},
        },
    }
    await _generate(
        {
            "type": "object",
            "required": ["lines"],
            "properties": {
                "lines": {"type": "array", "items": {"$ref": "#/$defs/Line"}}
            },
            "$defs": {"Line": line, "Scan": SCAN},
        }
    )

    properties = sent[0]["schema"]["$defs"]["Line"]["properties"]
    assert list(properties) == ["sku", "logo", "parts"]
    assert properties["logo"] == {"anyOf": [{"type": "string"}]}
