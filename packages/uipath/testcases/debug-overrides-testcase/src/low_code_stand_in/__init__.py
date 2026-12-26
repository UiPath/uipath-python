"""A small low-code agent runtime.

The real one isn't a public package. This one takes the overrides the same way, through
`new_runtime`, and asks the LLM Gateway with the settings that result.
"""

import json
from pathlib import Path
from typing import Any, AsyncGenerator

from uipath.platform import UiPath
from uipath.runtime import (
    UiPathExecuteOptions,
    UiPathRuntimeContext,
    UiPathRuntimeEvent,
    UiPathRuntimeFactoryRegistry,
    UiPathRuntimeFactorySettings,
    UiPathRuntimeProtocol,
    UiPathRuntimeResult,
    UiPathRuntimeSchema,
    UiPathRuntimeStatus,
    UiPathRuntimeStorageProtocol,
    UiPathStreamOptions,
)

_SAME_AS_AGENT = "same-as-agent"


class LowCodeRuntime:
    """Asks the model one question with the settings of this run."""

    def __init__(
        self, entrypoint: str, settings: dict[str, Any], memory: dict[str, Any]
    ) -> None:
        self._entrypoint = entrypoint
        self._settings = settings
        self._memory = memory

    async def execute(
        self,
        input: dict[str, Any] | None = None,
        options: UiPathExecuteOptions | None = None,
    ) -> UiPathRuntimeResult:
        completion = await UiPath().llm.chat_completions(
            messages=[{"role": "user", "content": (input or {})["question"]}],
            model=self._settings["model"],
            temperature=self._settings["temperature"],
            max_tokens=50,
        )
        return UiPathRuntimeResult(
            output={
                "answer": completion.choices[0].message.content,
                "answeredBy": completion.model,
                "temperature": self._settings["temperature"],
                "agentMemory": self._memory,
            },
            status=UiPathRuntimeStatus.SUCCESSFUL,
        )

    async def stream(
        self,
        input: dict[str, Any] | None = None,
        options: UiPathStreamOptions | None = None,
    ) -> AsyncGenerator[UiPathRuntimeEvent, None]:
        yield await self.execute(input, options)

    async def get_schema(self) -> UiPathRuntimeSchema:
        return UiPathRuntimeSchema(
            filePath=self._entrypoint,
            uniqueId="debug-overrides",
            type="agent",
            input={"type": "object", "properties": {"question": {"type": "string"}}},
            output={"type": "object", "properties": {"answer": {"type": "string"}}},
            metadata={"settings": self._settings},
        )

    async def dispose(self) -> None:
        pass


class LowCodeFactory:
    """Applies the overrides to the settings in agent.json."""

    def discover_entrypoints(self) -> list[str]:
        return ["agent.json"]

    async def get_storage(self) -> UiPathRuntimeStorageProtocol | None:
        return None

    async def get_settings(self) -> UiPathRuntimeFactorySettings | None:
        return UiPathRuntimeFactorySettings(agent_type="uipath_lowcode")

    async def new_runtime(
        self, entrypoint: str, runtime_id: str, **kwargs: Any
    ) -> UiPathRuntimeProtocol:
        agent = json.loads(Path(entrypoint).read_text())
        settings = {**agent["settings"], **kwargs.get("settings", {})}
        memory = agent["agentMemory"]
        override = kwargs.get("agent_memory_settings")
        if override is not None:
            memory = (
                {
                    **memory,
                    **{k: v for k, v in override.items() if v != _SAME_AS_AGENT},
                }
                if override["enabled"]
                else {"enabled": False}
            )
        return LowCodeRuntime(entrypoint, settings, memory)

    async def dispose(self) -> None:
        pass


def register_runtime_factory() -> None:
    """Use this runtime for every project with an agent.json."""

    def create(context: UiPathRuntimeContext | None = None) -> LowCodeFactory:
        return LowCodeFactory()

    UiPathRuntimeFactoryRegistry.register("low-code-stand-in", create, "agent.json")
