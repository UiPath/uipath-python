from __future__ import annotations

import logging
from uuid import UUID, uuid4

import pytest

from tests.cli.utils.workspace_fakes import (
    OPTED_IN,
    FakeSdk,
    FileRuntime,
    MemoryStorage,
    WorkspaceFactory,
)
from uipath._utils._managed_workspace import wrap_with_managed_workspace
from uipath.platform.constants import ENV_FOLDER_KEY
from uipath.runtime import (
    UiPathRuntimeFactorySettings,
    UiPathRuntimeResult,
    UiPathRuntimeStatus,
)

JOB_ID = str(uuid4())

pytestmark = pytest.mark.usefixtures("managed_workspace_enabled")


async def _run(runtime: FileRuntime, storage: MemoryStorage) -> UiPathRuntimeResult:
    wrapped = await wrap_with_managed_workspace(
        runtime,
        factory=WorkspaceFactory(runtime, storage=storage),
        settings=OPTED_IN,
        runtime_id="runtime-1",
        job_id=JOB_ID,
    )
    try:
        return await wrapped.execute()
    finally:
        await wrapped.dispose()


async def test_uploads_are_linked_to_the_job(sdk: FakeSdk) -> None:
    await _run(
        FileRuntime(write="draft", status=UiPathRuntimeStatus.SUSPENDED),
        MemoryStorage(),
    )

    assert [job for job, _ in sdk.jobs.links] == [UUID(JOB_ID)]
    assert list(sdk.attachments.blobs.values()) == [b"draft"]


async def test_resumed_run_gets_its_files_back_from_the_job_folder(
    sdk: FakeSdk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_FOLDER_KEY, "folder-1")
    storage = MemoryStorage()

    await _run(
        FileRuntime(write="draft", status=UiPathRuntimeStatus.SUSPENDED), storage
    )
    resumed = await _run(FileRuntime(), storage)

    assert resumed.output == {"report": "draft"}
    assert sdk.attachments.folder_keys
    assert sdk.jobs.folder_keys
    assert set(sdk.attachments.folder_keys + sdk.jobs.folder_keys) == {"folder-1"}


async def test_successful_run_outside_a_conversation_uploads_nothing(
    sdk: FakeSdk,
) -> None:
    await _run(FileRuntime(write="final"), MemoryStorage())

    assert sdk.attachments.blobs == {}


@pytest.mark.parametrize(
    ("settings", "job_id", "storage"),
    [
        pytest.param(None, JOB_ID, MemoryStorage(), id="factory-without-settings"),
        pytest.param(
            UiPathRuntimeFactorySettings(),
            JOB_ID,
            MemoryStorage(),
            id="factory-not-opted-in",
        ),
        pytest.param(OPTED_IN, None, MemoryStorage(), id="not-a-job"),
        pytest.param(OPTED_IN, JOB_ID, None, id="factory-without-storage"),
    ],
)
async def test_runtime_is_left_unwrapped(
    settings: UiPathRuntimeFactorySettings | None,
    job_id: str | None,
    storage: MemoryStorage | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_sdk() -> FakeSdk:
        raise AssertionError("the SDK must not be built for an unwrapped runtime")

    monkeypatch.setattr("uipath._utils._managed_workspace.UiPath", no_sdk)
    runtime = FileRuntime()

    wrapped = await wrap_with_managed_workspace(
        runtime,
        factory=WorkspaceFactory(runtime, storage=storage),
        settings=settings,
        runtime_id="runtime-1",
        job_id=job_id,
    )

    assert wrapped is runtime


@pytest.mark.parametrize("flag", [None, "false", "0", "off"])
async def test_runtime_is_left_unwrapped_while_the_flag_is_off(
    flag: str | None,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_sdk() -> FakeSdk:
        raise AssertionError("the SDK must not be built while the flag is off")

    if flag is None:
        monkeypatch.delenv("UIPATH_FEATURE_EnableManagedWorkspace")
    else:
        monkeypatch.setenv("UIPATH_FEATURE_EnableManagedWorkspace", flag)
    monkeypatch.setattr("uipath._utils._managed_workspace.UiPath", no_sdk)
    logger = logging.getLogger("uipath._utils._managed_workspace")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "level", logging.DEBUG)
    runtime = FileRuntime()

    wrapped = await wrap_with_managed_workspace(
        runtime,
        factory=WorkspaceFactory(runtime, storage=MemoryStorage()),
        settings=OPTED_IN,
        runtime_id="runtime-1",
        job_id=JOB_ID,
    )

    assert wrapped is runtime
    assert [record.levelno for record in caplog.records] == [logging.DEBUG]
    assert JOB_ID in caplog.text


async def test_opted_in_job_without_storage_logs_why_files_are_not_kept(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    logger = logging.getLogger("uipath._utils._managed_workspace")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    runtime = FileRuntime()

    await wrap_with_managed_workspace(
        runtime,
        factory=WorkspaceFactory(runtime, storage=None),
        settings=OPTED_IN,
        runtime_id="runtime-1",
        job_id=JOB_ID,
    )

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert JOB_ID in caplog.text
