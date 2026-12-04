"""Per-entry behaviour of ``StudioClient.get_resource_overwrites``.

``uipath debug`` and ``uipath eval`` load their resource overwrites from the
Studio backend when ``UIPATH_PROJECT_ID`` is set. One entry of a kind this SDK
does not know must not fail the whole run; a malformed entry of a known kind
still does.
"""

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError
from pytest_httpx import HTTPXMock

from uipath._cli._utils._studio_project import StudioClient
from uipath.platform.common import (
    ConnectionResourceOverwrite,
    GenericResourceOverwrite,
    UiPathConfig,
)
from uipath.platform.constants import ENV_UIPATH_CONFIG_PATH

_ORG_URL = "https://cloud.uipath.com/organization"
_PROJECT_ID = "test-project-id"
_SOLUTION_ID = "test-solution-id"
_OVERWRITES_URL = (
    f"{_ORG_URL}/studio_/backend/api/resourcebuilder/{_SOLUTION_ID}/binding-overwrites"
)
_LOGGER_NAME = "uipath._cli._utils._studio_project"


@pytest.fixture
def studio_logs(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> pytest.LogCaptureFixture:
    """Records reach caplog's root handler whatever state CLI tests left the loggers in.

    Tests that invoke the Click CLI leave the ``uipath`` loggers, the module
    logger included, with ``propagate = False``. Re-enable propagation along
    the whole chain for this test only; the handler stays on root, so each
    record is captured exactly once.
    """
    logger: logging.Logger | None = logging.getLogger(_LOGGER_NAME)
    while logger is not None:
        monkeypatch.setattr(logger, "propagate", True)
        logger = logger.parent
    caplog.set_level(logging.WARNING, logger=_LOGGER_NAME)
    return caplog


@pytest.fixture
def studio_client(
    mock_env_vars: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> StudioClient:
    """A client over a real ``UiPath`` whose solution id is already cached.

    ``UiPathConfig.bindings_file_path`` is relative to the working directory,
    so the test runs from ``tmp_path`` with a ``bindings.json`` in it.
    """
    monkeypatch.chdir(tmp_path)
    (tmp_path / "bindings.json").write_text(
        json.dumps({"version": "2", "resources": []})
    )
    monkeypatch.setattr(UiPathConfig, "studio_solution_id", _SOLUTION_ID)
    return StudioClient(project_id=_PROJECT_ID)


async def test_get_resource_overwrites_skips_unknown_entries(
    studio_client: StudioClient,
    httpx_mock: HTTPXMock,
    studio_logs: pytest.LogCaptureFixture,
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=_OVERWRITES_URL,
        json={
            "asset.A": {"name": "B", "folderPath": "F"},
            "weird.X": {"foo": 1},
        },
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert set(overwrites) == {"asset.A"}
    asset = overwrites["asset.A"]
    assert isinstance(asset, GenericResourceOverwrite)
    assert asset.resource_identifier == "B"
    assert asset.folder_identifier == "F"
    warnings = [
        r.getMessage() for r in studio_logs.records if r.levelno == logging.WARNING
    ]
    skipped = [message for message in warnings if "weird.X" in message]
    assert len(skipped) == 1, warnings
    assert "\n" not in skipped[0], skipped[0]


async def test_get_resource_overwrites_raises_for_a_malformed_known_kind(
    studio_client: StudioClient, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=_OVERWRITES_URL,
        json={"asset.A": {"name": "B"}, "weird.X": {"foo": 1}},
    )

    with pytest.raises(ValidationError):
        await studio_client.get_resource_overwrites()


@pytest.fixture
def debug_job_config(
    tmp_path: Path, studio_client: StudioClient, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[dict[str, str]], None]]:
    """Writes the config file of a debug job, read from the working directory."""
    # Set, it names another file for UiPathConfig to read.
    monkeypatch.delenv(ENV_UIPATH_CONFIG_PATH, raising=False)

    def write(fps_properties: dict[str, str]) -> None:
        (tmp_path / UiPathConfig.config_file_name).write_text(
            json.dumps({"fpsProperties": fps_properties})
        )
        UiPathConfig.reset()

    yield write
    UiPathConfig.reset()


async def test_get_resource_overwrites_uses_the_ones_the_debug_job_carries(
    studio_client: StudioClient, debug_job_config, httpx_mock: HTTPXMock
) -> None:
    Path("bindings.json").write_text(_bindings_file(_asset_binding("A")))
    debug_job_config(
        {
            "debug.executor": json.dumps(
                {
                    "projectId": _PROJECT_ID,
                    "resourceOverwrites": {
                        "asset.A": {"name": "B", "folderPath": "F"},
                    },
                }
            )
        }
    )

    overwrites = await studio_client.get_resource_overwrites()

    asset = overwrites["asset.A"]
    assert isinstance(asset, GenericResourceOverwrite)
    assert asset.resource_identifier == "B"
    assert asset.folder_identifier == "F"
    # Studio is not asked: neither for the overwrites nor for the solution id.
    assert httpx_mock.get_requests() == []


async def test_get_resource_overwrites_respells_the_kinds_the_debug_job_carries(
    studio_client: StudioClient, debug_job_config, httpx_mock: HTTPXMock
) -> None:
    Path("bindings.json").write_text(
        _bindings_file(
            _asset_binding("c-1", resource="Connection"),
            _asset_binding("c-2", resource="Connection"),
            _asset_binding("A", resource="Asset"),
        )
    )
    debug_job_config(
        {
            "debug.executor": json.dumps(
                {
                    "projectId": _PROJECT_ID,
                    "resourceOverwrites": {
                        "Connection.c-1": {"ConnectionId": "robot", "folderKey": "k"},
                        "Connection.c-2": {"ConnectionId": "other", "folderKey": "k"},
                        "connection.c-2": {"connectionId": "own", "folderKey": "k"},
                        "Asset.A": {"name": "B", "folderPath": "F"},
                    },
                }
            )
        }
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert sorted(overwrites) == ["asset.A", "connection.c-1", "connection.c-2"]
    respelled = overwrites["connection.c-1"]
    assert isinstance(respelled, ConnectionResourceOverwrite)
    assert respelled.resource_identifier == "robot"
    # The entry already in this SDK's spelling wins, wherever it sits in the job.
    assert overwrites["connection.c-2"].resource_identifier == "own"
    assert httpx_mock.get_requests() == []


async def test_get_resource_overwrites_keeps_the_first_of_two_respelled_entries(
    studio_client: StudioClient,
    debug_job_config,
    studio_logs: pytest.LogCaptureFixture,
) -> None:
    Path("bindings.json").write_text(
        _bindings_file(_asset_binding("c", resource="Connection"))
    )
    debug_job_config(
        {
            "debug.executor": json.dumps(
                {
                    "projectId": _PROJECT_ID,
                    "resourceOverwrites": {
                        "Connection.c": {"ConnectionId": "first", "folderKey": "k"},
                        "CONNECTION.c": {"ConnectionId": "second", "folderKey": "k"},
                    },
                }
            )
        }
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert list(overwrites) == ["connection.c"]
    assert overwrites["connection.c"].resource_identifier == "first"
    assert "'CONNECTION.c'" in studio_logs.text


async def test_get_resource_overwrites_skips_unknown_entries_the_debug_job_carries(
    studio_client: StudioClient,
    debug_job_config,
    studio_logs: pytest.LogCaptureFixture,
) -> None:
    Path("bindings.json").write_text(
        _bindings_file(_asset_binding("A"), _asset_binding("X", resource="weird"))
    )
    debug_job_config(
        {
            "debug.executor": json.dumps(
                {
                    "resourceOverwrites": {
                        "asset.A": {"name": "B", "folderPath": "F"},
                        "weird.X": {"name": "B", "folderPath": "F"},
                    }
                }
            )
        }
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert set(overwrites) == {"asset.A"}
    warnings = [
        r.getMessage() for r in studio_logs.records if r.levelno == logging.WARNING
    ]
    assert [message for message in warnings if "weird.X" in message] == [
        "Skipping resource overwrite 'weird.X' from the debug job: unknown kind 'weird'"
    ]


def _bindings_file(*bindings: dict[str, object]) -> str:
    return json.dumps({"version": "2.0", "resources": list(bindings)})


def _asset_binding(
    key: str, metadata: object = None, resource: str = "asset"
) -> dict[str, object]:
    return {
        "resource": resource,
        "key": key,
        "value": {"name": {"defaultValue": "MyAsset", "isExpression": False}},
        "metadata": {"SolutionsSupport": "true"} if metadata is None else metadata,
    }


def _carrying(overwrites: dict[str, object]) -> dict[str, str]:
    return {
        "debug.executor": json.dumps(
            {"projectId": _PROJECT_ID, "resourceOverwrites": overwrites}
        )
    }


@pytest.mark.parametrize(
    "binding",
    [
        _asset_binding("MyAsset.Shared"),
        # The kind is matched whatever its case; the binding key is not.
        _asset_binding("MyAsset.Shared", resource="Asset"),
        _asset_binding("MyAsset.Shared", metadata={"BindingsVersion": "2.2"}),
    ],
)
async def test_get_resource_overwrites_uses_carried_ones_keyed_as_the_project_binds(
    studio_client: StudioClient,
    debug_job_config,
    httpx_mock: HTTPXMock,
    binding: dict[str, object],
) -> None:
    Path("bindings.json").write_text(_bindings_file(binding))
    debug_job_config(
        _carrying({"asset.MyAsset.Shared": {"name": "B", "folderPath": "F"}})
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert set(overwrites) == {"asset.MyAsset.Shared"}
    assert httpx_mock.get_requests() == []


async def test_get_resource_overwrites_leaves_out_carried_ones_the_project_does_not_bind(
    studio_client: StudioClient, debug_job_config, httpx_mock: HTTPXMock
) -> None:
    Path("bindings.json").write_text(_bindings_file(_asset_binding("MyAsset.Shared")))
    debug_job_config(
        _carrying(
            {
                "asset.MyAsset.Shared": {"name": "B", "folderPath": "F"},
                "asset.SolutionWide": {"name": "Other", "folderPath": "F"},
            }
        )
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert set(overwrites) == {"asset.MyAsset.Shared"}
    assert httpx_mock.get_requests() == []


async def test_get_resource_overwrites_uses_no_carried_ones_without_a_bindings_file(
    studio_client: StudioClient, debug_job_config, httpx_mock: HTTPXMock
) -> None:
    Path("bindings.json").unlink()
    debug_job_config(_carrying({"asset.MyAsset": {"name": "B", "folderPath": "F"}}))

    overwrites = await studio_client.get_resource_overwrites()

    assert overwrites == {}
    assert httpx_mock.get_requests() == []


@pytest.mark.parametrize(
    "bindings",
    [
        # Keyed by resource name, not by the project's binding key.
        _bindings_file(_asset_binding("MyAsset.Shared")),
        _bindings_file(_asset_binding("myasset")),
        _bindings_file(_asset_binding("MyAsset"), _asset_binding("Other")),
        # The entry lacks the folder path Studio always answers with.
        _bindings_file(_asset_binding("Incomplete")),
        "not a bindings file",
        json.dumps({"version": "2.0"}),
        json.dumps({"version": "2.0", "resources": ["asset"]}),
    ],
)
async def test_get_resource_overwrites_asks_studio_when_carried_ones_do_not_cover_the_bindings(
    studio_client: StudioClient,
    debug_job_config,
    httpx_mock: HTTPXMock,
    bindings: str,
) -> None:
    Path("bindings.json").write_text(bindings)
    debug_job_config(
        _carrying(
            {
                "asset.MyAsset": {"name": "B", "folderPath": "F"},
                "asset.Incomplete": {"name": "B"},
            }
        )
    )
    UiPathConfig.studio_solution_id = _SOLUTION_ID
    httpx_mock.add_response(
        method="POST",
        url=_OVERWRITES_URL,
        json={"asset.FromStudio": {"name": "B", "folderPath": "F"}},
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert set(overwrites) == {"asset.FromStudio"}


@pytest.mark.parametrize(
    "binding",
    [
        # What Studio resolves nothing for gets no overwrite from the carried list.
        _asset_binding("P", resource="Property"),
        _asset_binding("Nightly", resource="TimeTrigger"),
        _asset_binding("NotInASolution", metadata={"BindingsVersion": "2.1"}),
        _asset_binding("NoMetadata", metadata={}),
        _asset_binding(""),
        {
            "resource": "asset",
            "key": "OnlyExpressions",
            "value": {"name": {"defaultValue": "x", "isExpression": True}},
            "metadata": {"SolutionsSupport": "true"},
        },
    ],
)
async def test_get_resource_overwrites_leaves_out_carried_ones_of_bindings_studio_skips(
    studio_client: StudioClient,
    debug_job_config,
    httpx_mock: HTTPXMock,
    binding: dict[str, object],
) -> None:
    Path("bindings.json").write_text(_bindings_file(binding))
    key = f"{binding['resource']}.{binding['key']}"
    debug_job_config(_carrying({key: {"name": "B", "folderPath": "F"}}))

    overwrites = await studio_client.get_resource_overwrites()

    assert overwrites == {}
    assert httpx_mock.get_requests() == []


async def test_get_resource_overwrites_asks_studio_when_the_debug_job_carries_none(
    studio_client: StudioClient, debug_job_config, httpx_mock: HTTPXMock
) -> None:
    debug_job_config({"debug.executor": json.dumps({"projectId": _PROJECT_ID})})
    # The fixture's reset dropped the cached solution id the client asks under.
    UiPathConfig.studio_solution_id = _SOLUTION_ID
    httpx_mock.add_response(
        method="POST",
        url=_OVERWRITES_URL,
        json={"asset.A": {"name": "B", "folderPath": "F"}},
    )

    overwrites = await studio_client.get_resource_overwrites()

    assert set(overwrites) == {"asset.A"}
