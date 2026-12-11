"""Studio Web project locking: server-driven and client-driven providers behind StudioClient.lock_session()."""

import asyncio
import re
from unittest.mock import patch

import httpx
import pytest
from pytest_httpx import HTTPXMock

from uipath._cli._utils import _studio_lock, _studio_project
from uipath._cli._utils._studio_lock import (
    LOCK_UNAVAILABLE_MESSAGE,
    ProjectLockUnavailableError,
)
from uipath._cli._utils._studio_project import (
    StudioClient,
    StudioSolutionMissingError,
)
from uipath.platform.common import UiPathConfig
from uipath.platform.constants import HEADER_SW_LOCK_KEY
from uipath.platform.errors import EnrichedException

BASE_URL = "https://cloud.uipath.com/organization"
PROJECT_ID = "proj-1"
SOLUTION_ID = "sol-1"
EMPTY_GUID = "00000000-0000-0000-0000-000000000000"

CONFIGURATION_URL = f"{BASE_URL}/studio_/backend/api/Locks/Configuration"
LOCKS_URL = f"{BASE_URL}/studio_/backend/api/Locks"
PROJECT_URL = f"{BASE_URL}/studio_/backend/api/Project/{PROJECT_ID}"
LEGACY_LOCK_URL = f"{PROJECT_URL}/Lock"
DELETE_ITEM_URL = f"{PROJECT_URL}/FileOperations/Delete/item-1"
UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

SERVER_DRIVEN_CONFIGURATION = {
    "lockSolutionPerProject": True,
    "lockPerItem": False,
    "lockPerItemProjectKind": [],
    "useLegacyLocking": False,
    "serverDrivesLockingStrategies": True,
}
ACQUIRED_LOCKS = [
    {"lockKey": "srv-project-key", "resourceType": "Project", "projectId": PROJECT_ID},
    {
        "lockKey": "srv-solution-key",
        "resourceType": "Solution",
        "solutionId": SOLUTION_ID,
    },
]


@pytest.fixture(autouse=True)
def _studio_env(mock_env_vars):
    # `_get_solution_id` caches the id on a class attribute; isolate each test.
    UiPathConfig.studio_solution_id = None
    yield
    UiPathConfig.studio_solution_id = None


def mock_server_driven_tenant(
    httpx_mock: HTTPXMock, solution_id: str | None = SOLUTION_ID
) -> None:
    httpx_mock.add_response(url=CONFIGURATION_URL, json=SERVER_DRIVEN_CONFIGURATION)
    httpx_mock.add_response(
        url=PROJECT_URL, json={"solutionId": solution_id, "projectType": "Function"}
    )


def mock_locked_write(httpx_mock: HTTPXMock, lock_key: str) -> None:
    httpx_mock.add_response(
        method="DELETE",
        url=DELETE_ITEM_URL,
        match_headers={HEADER_SW_LOCK_KEY: lock_key},
        status_code=204,
    )


def mock_scoped_releases(httpx_mock: HTTPXMock, shared_only: str = "true") -> None:
    """A push releases its project key at project scope and its solution key at solution scope."""
    httpx_mock.add_response(
        method="DELETE",
        url=f"{LOCKS_URL}/srv-project-key?pId={PROJECT_ID}&sId={SOLUTION_ID}&sharedOnly={shared_only}",
        status_code=204,
    )
    httpx_mock.add_response(
        method="DELETE",
        url=f"{LOCKS_URL}/srv-solution-key?sId={SOLUTION_ID}&sharedOnly={shared_only}",
        status_code=204,
    )


def requests_to(
    httpx_mock: HTTPXMock, method: str, path_prefix: str
) -> list[httpx.Request]:
    return [
        r
        for r in httpx_mock.get_requests()
        if r.method == method and str(r.url).startswith(path_prefix)
    ]


class TestServerDrivenLocking:
    async def test_fresh_lock_is_acquired_sent_on_writes_and_released(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=f"{LOCKS_URL}?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            status_code=204,
        )
        httpx_mock.add_response(
            method="GET", url=f"{LOCKS_URL}?sId={SOLUTION_ID}", status_code=204
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(
                rf"{LOCKS_URL}/[0-9a-f-]{{36}}\?pId={PROJECT_ID}&sId={SOLUTION_ID}$"
            ),
            match_json={"sharedOnly": True},
            json=ACQUIRED_LOCKS,
        )
        mock_locked_write(httpx_mock, "srv-project-key")
        mock_scoped_releases(httpx_mock)

        client = StudioClient(PROJECT_ID)
        async with client.lock_session() as lock_info:
            assert lock_info.project_lock_key == "srv-project-key"
            assert lock_info.solution_lock_key == "srv-solution-key"
            await client.delete_item_async("item-1")

        # The write happened before either release.
        order = [
            (r.method, r.url.path)
            for r in httpx_mock.get_requests()
            if r.method == "DELETE"
        ]
        assert order[0][1].endswith("/Delete/item-1")
        assert len(order) == 3

    async def test_existing_same_user_lock_is_renewed_and_not_released(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=f"{LOCKS_URL}?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            json={
                "lockKey": "browser-key",
                "resourceType": "Project",
                "isShared": False,
                "userId": "me",
            },
        )
        httpx_mock.add_response(
            method="PUT",
            url=f"{LOCKS_URL}/browser-key?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            match_json={"sharedOnly": False},
            json=[{"lockKey": "browser-key", "resourceType": "Project"}],
        )
        mock_locked_write(httpx_mock, "browser-key")

        client = StudioClient(PROJECT_ID)
        async with client.lock_session() as lock_info:
            assert lock_info.project_lock_key == "browser-key"
            await client.delete_item_async("item-1")

        assert requests_to(httpx_mock, "DELETE", LOCKS_URL) == []

    async def test_conflict_on_acquire_raises_lock_unavailable(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), status_code=409
        )

        client = StudioClient(PROJECT_ID)
        with pytest.raises(
            ProjectLockUnavailableError, match=re.escape(LOCK_UNAVAILABLE_MESSAGE)
        ):
            async with client.lock_session():
                raise AssertionError("the body must not run without a lock")

        assert requests_to(httpx_mock, "DELETE", BASE_URL) == []

    @pytest.mark.parametrize("status_code", [423])
    async def test_locked_elsewhere_on_acquire_raises_lock_unavailable(
        self, httpx_mock: HTTPXMock, status_code: int
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), status_code=status_code
        )

        with pytest.raises(ProjectLockUnavailableError):
            async with StudioClient(PROJECT_ID).lock_session():
                pass

    async def test_lock_is_released_when_the_body_fails(self, httpx_mock: HTTPXMock):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), json=ACQUIRED_LOCKS
        )
        mock_scoped_releases(httpx_mock)

        with pytest.raises(RuntimeError, match="boom"):
            async with StudioClient(PROJECT_ID).lock_session():
                raise RuntimeError("boom")

        assert len(requests_to(httpx_mock, "DELETE", LOCKS_URL)) == 2

    async def test_failed_release_of_one_key_still_releases_the_other(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), json=ACQUIRED_LOCKS
        )
        httpx_mock.add_response(
            method="DELETE",
            url=f"{LOCKS_URL}/srv-project-key?pId={PROJECT_ID}&sId={SOLUTION_ID}&sharedOnly=true",
            status_code=500,
        )
        httpx_mock.add_response(
            method="DELETE",
            url=f"{LOCKS_URL}/srv-solution-key?sId={SOLUTION_ID}&sharedOnly=true",
            status_code=204,
        )

        # A release failure must not turn a finished push into an error.
        # The CLI tests reconfigure logging, so assert on the logger call itself.
        with patch.object(_studio_project.logger, "warning") as warning:
            async with StudioClient(PROJECT_ID).lock_session():
                pass

        assert len(requests_to(httpx_mock, "DELETE", LOCKS_URL)) == 2
        message = warning.call_args.args[0] % warning.call_args.args[1:]
        assert "Could not release the Studio Web project lock (HTTP 500)" in message
        # The key stays valid until it expires, so it must not reach the logs.
        assert "srv-project-key" not in message

    @pytest.mark.parametrize("solution_id", ["", EMPTY_GUID, None])
    async def test_standalone_project_omits_sid(
        self, httpx_mock: HTTPXMock, solution_id: str | None
    ):
        mock_server_driven_tenant(httpx_mock, solution_id=solution_id)
        httpx_mock.add_response(
            method="GET", url=f"{LOCKS_URL}?pId={PROJECT_ID}", status_code=204
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LOCKS_URL}/[0-9a-f-]{{36}}\?pId={PROJECT_ID}$"),
            json=[ACQUIRED_LOCKS[0]],
        )
        httpx_mock.add_response(
            method="DELETE",
            url=f"{LOCKS_URL}/srv-project-key?pId={PROJECT_ID}&sharedOnly=true",
            status_code=204,
        )

        async with StudioClient(PROJECT_ID).lock_session() as lock_info:
            assert lock_info.solution_lock_key is None

    async def test_solution_id_lookup_failure_aborts_before_locking(
        self, httpx_mock: HTTPXMock
    ):
        """A solution-linked project locked without sId is rejected anyway; the real error must surface."""
        httpx_mock.add_response(url=CONFIGURATION_URL, json=SERVER_DRIVEN_CONFIGURATION)
        httpx_mock.add_response(url=PROJECT_URL, status_code=500)

        with pytest.raises(EnrichedException) as exc_info:
            async with StudioClient(PROJECT_ID).lock_session():
                pass

        assert exc_info.value.status_code == 500
        assert requests_to(httpx_mock, "GET", f"{LOCKS_URL}?") == []
        assert requests_to(httpx_mock, "PUT", LOCKS_URL) == []

    async def test_failed_existing_lock_lookup_falls_back_to_a_fresh_acquire(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=500,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LOCKS_URL}/[0-9a-f-]{{36}}\?.*"),
            match_json={"sharedOnly": True},
            json=ACQUIRED_LOCKS,
        )
        for key in ("srv-project-key", "srv-solution-key"):
            httpx_mock.add_response(
                method="DELETE",
                url=re.compile(rf"{LOCKS_URL}/{key}\?.*"),
                status_code=204,
            )

        async with StudioClient(PROJECT_ID).lock_session() as lock_info:
            assert lock_info.project_lock_key == "srv-project-key"

    async def test_project_details_without_solution_id_lock_the_project_alone(
        self, httpx_mock: HTTPXMock
    ):
        """A standalone project's details may omit solutionId entirely; that is not a failed lookup."""
        httpx_mock.add_response(url=CONFIGURATION_URL, json=SERVER_DRIVEN_CONFIGURATION)
        httpx_mock.add_response(
            url=PROJECT_URL, json={"id": PROJECT_ID, "projectType": "Function"}
        )
        httpx_mock.add_response(
            method="GET", url=f"{LOCKS_URL}?pId={PROJECT_ID}", status_code=204
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LOCKS_URL}/[0-9a-f-]{{36}}\?pId={PROJECT_ID}$"),
            json=[ACQUIRED_LOCKS[0]],
        )
        httpx_mock.add_response(
            method="DELETE",
            url=f"{LOCKS_URL}/srv-project-key?pId={PROJECT_ID}&sharedOnly=true",
            status_code=204,
        )

        async with StudioClient(PROJECT_ID).lock_session() as lock_info:
            assert lock_info.project_lock_key == "srv-project-key"

    async def test_unauthorized_existing_lock_lookup_propagates(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET", url=re.compile(rf"{LOCKS_URL}\?.*"), status_code=401
        )

        with pytest.raises(EnrichedException) as exc_info:
            async with StudioClient(PROJECT_ID).lock_session():
                pass
        assert exc_info.value.status_code == 401
        assert requests_to(httpx_mock, "PUT", LOCKS_URL) == []


class TestLockOwnership:
    """Which locks a push releases is read from the PUT's lockState, scope by scope."""

    async def test_lookup_falls_back_to_the_solution_lock_on_per_solution_tenants(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=f"{LOCKS_URL}?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            status_code=204,
        )
        httpx_mock.add_response(
            method="GET",
            url=f"{LOCKS_URL}?sId={SOLUTION_ID}",
            json={
                "lockKey": "browser-sol-key",
                "resourceType": "Solution",
                "isShared": False,
                "lockState": "Ok",
            },
        )
        httpx_mock.add_response(
            method="PUT",
            url=f"{LOCKS_URL}/browser-sol-key?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            match_json={"sharedOnly": False},
            json=[
                {
                    "lockKey": "browser-sol-key",
                    "resourceType": "Solution",
                    "lockState": "Ok",
                }
            ],
        )
        mock_locked_write(httpx_mock, "browser-sol-key")

        client = StudioClient(PROJECT_ID)
        async with client.lock_session() as lock_info:
            assert lock_info.solution_lock_key == "browser-sol-key"
            await client.delete_item_async("item-1")

        assert requests_to(httpx_mock, "DELETE", LOCKS_URL) == []

    async def test_only_locks_the_put_created_are_released_each_at_its_scope(
        self, httpx_mock: HTTPXMock
    ):
        """A renewed browser project key stays; the solution key the push created goes, at solution scope."""
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=f"{LOCKS_URL}?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            json={
                "lockKey": "browser-key",
                "resourceType": "Project",
                "isShared": False,
            },
        )
        httpx_mock.add_response(
            method="PUT",
            url=f"{LOCKS_URL}/browser-key?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            json=[
                {
                    "lockKey": "browser-key",
                    "resourceType": "Project",
                    "lockState": "Ok",
                },
                {
                    "lockKey": "browser-key",
                    "resourceType": "Solution",
                    "lockState": "LockAcquired",
                },
            ],
        )
        httpx_mock.add_response(
            method="DELETE",
            url=f"{LOCKS_URL}/browser-key?sId={SOLUTION_ID}&sharedOnly=false",
            status_code=204,
        )

        async with StudioClient(PROJECT_ID).lock_session():
            pass

        (release,) = requests_to(httpx_mock, "DELETE", LOCKS_URL)
        assert "pId" not in release.url.params

    async def test_a_lock_the_browser_released_before_the_put_is_owned_by_the_push(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=f"{LOCKS_URL}?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            json={
                "lockKey": "browser-key",
                "resourceType": "Project",
                "isShared": False,
            },
        )
        httpx_mock.add_response(
            method="PUT",
            url=f"{LOCKS_URL}/browser-key?pId={PROJECT_ID}&sId={SOLUTION_ID}",
            json=[
                {
                    "lockKey": "browser-key",
                    "resourceType": "Project",
                    "lockState": "LockAcquired",
                }
            ],
        )
        httpx_mock.add_response(
            method="DELETE",
            url=f"{LOCKS_URL}/browser-key?pId={PROJECT_ID}&sId={SOLUTION_ID}&sharedOnly=false",
            status_code=204,
        )

        async with StudioClient(PROJECT_ID).lock_session():
            pass

        assert len(requests_to(httpx_mock, "DELETE", LOCKS_URL)) == 1

    async def test_a_shared_project_lock_is_reported_as_not_exclusive(
        self, httpx_mock: HTTPXMock
    ):
        """Per-item tenants grant a shared project lock to a project-level request."""
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LOCKS_URL}/.*"),
            json=[
                {
                    "lockKey": "srv-project-key",
                    "resourceType": "Project",
                    "isShared": True,
                    "lockState": "LockAcquired",
                },
                {
                    "lockKey": "srv-solution-key",
                    "resourceType": "Solution",
                    "isShared": True,
                    "lockState": "LockAcquired",
                },
            ],
        )
        mock_scoped_releases(httpx_mock)

        async with StudioClient(PROJECT_ID).lock_session() as lock_info:
            assert lock_info.exclusive is False


class TestLeaseRenewal:
    """Studio Web locks live 60 s; the session must keep renewing for as long as the push runs."""

    @pytest.fixture(autouse=True)
    def _fast_renewal(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(_studio_lock, "LOCK_RENEW_INTERVAL_SECONDS", 0.01)
        monkeypatch.setattr(_studio_lock, "LOCK_RENEW_RETRY_SECONDS", 0.01)

    async def test_server_driven_lease_is_renewed_with_the_acquisition_key(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LOCKS_URL}/[0-9a-f-]{{36}}\?.*"),
            match_json={"sharedOnly": True},
            json=ACQUIRED_LOCKS,
            is_reusable=True,
        )
        for key in ("srv-project-key", "srv-solution-key"):
            httpx_mock.add_response(
                method="DELETE",
                url=re.compile(rf"{LOCKS_URL}/{key}\?.*"),
                status_code=204,
            )

        async with StudioClient(PROJECT_ID).lock_session():
            await asyncio.sleep(0.05)

        puts = requests_to(httpx_mock, "PUT", LOCKS_URL)
        assert len(puts) >= 2, "no renewal happened while the session was open"
        # Every renewal repeats the acquisition PUT with the same key.
        assert len({str(p.url) for p in puts}) == 1
        # Renewal stops with the session: the releases are the last lock requests.
        assert all(
            r.method == "DELETE" for r in requests_to(httpx_mock, "DELETE", LOCKS_URL)
        )

    async def test_lost_lease_stops_further_writes(self, httpx_mock: HTTPXMock):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), json=ACQUIRED_LOCKS
        )
        # The renewal is rejected: another session took the lock.
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), status_code=409
        )
        for key in ("srv-project-key", "srv-solution-key"):
            httpx_mock.add_response(
                method="DELETE",
                url=re.compile(rf"{LOCKS_URL}/{key}\?.*"),
                status_code=204,
            )

        client = StudioClient(PROJECT_ID)
        with pytest.raises(ProjectLockUnavailableError):
            async with client.lock_session():
                await asyncio.sleep(0.05)
                # No response is registered for this write: it must not be sent.
                await client.delete_item_async("item-1")

        assert requests_to(httpx_mock, "DELETE", DELETE_ITEM_URL) == []

    async def test_renewal_failure_is_retried_once_before_giving_up(
        self, httpx_mock: HTTPXMock
    ):
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), json=ACQUIRED_LOCKS
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), status_code=500
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LOCKS_URL}/.*"),
            json=ACQUIRED_LOCKS,
            is_reusable=True,
        )
        mock_locked_write(httpx_mock, "srv-project-key")
        for key in ("srv-project-key", "srv-solution-key"):
            httpx_mock.add_response(
                method="DELETE",
                url=re.compile(rf"{LOCKS_URL}/{key}\?.*"),
                status_code=204,
            )

        client = StudioClient(PROJECT_ID)
        async with client.lock_session():
            await asyncio.sleep(0.05)
            await client.delete_item_async("item-1")

        assert len(requests_to(httpx_mock, "PUT", LOCKS_URL)) >= 3

    async def test_renewal_that_had_to_reacquire_stops_the_push(
        self, httpx_mock: HTTPXMock
    ):
        """A lapsed lease re-acquired on renewal means another session may have written meanwhile."""
        mock_server_driven_tenant(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=re.compile(rf"{LOCKS_URL}\?.*"),
            status_code=204,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="PUT", url=re.compile(rf"{LOCKS_URL}/.*"), json=ACQUIRED_LOCKS
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LOCKS_URL}/.*"),
            json=[
                {
                    "lockKey": "srv-project-key",
                    "resourceType": "Project",
                    "lockState": "LockAcquired",
                },
                {
                    "lockKey": "srv-solution-key",
                    "resourceType": "Solution",
                    "lockState": "LockAcquired",
                },
            ],
            is_reusable=True,
        )
        mock_scoped_releases(httpx_mock)

        client = StudioClient(PROJECT_ID)
        with pytest.raises(ProjectLockUnavailableError, match="lapsed"):
            async with client.lock_session():
                await asyncio.sleep(0.05)
                await client.delete_item_async("item-1")

        assert requests_to(httpx_mock, "DELETE", DELETE_ITEM_URL) == []

    async def test_legacy_lease_is_renewed_with_the_project_key(
        self, httpx_mock: HTTPXMock
    ):
        httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": None, "solutionLockKey": None},
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="DELETE",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
        )

        async with StudioClient(PROJECT_ID).lock_session() as lock_info:
            await asyncio.sleep(0.05)

        renewals = [
            r
            for r in requests_to(httpx_mock, "PUT", LEGACY_LOCK_URL)
            if r.url.path.endswith(f"/{lock_info.project_lock_key}")
        ]
        assert len(renewals) >= 2, (
            "no legacy renewal happened while the session was open"
        )


class TestClientDrivenLocking:
    async def test_configuration_404_acquires_through_the_legacy_endpoint(
        self, httpx_mock: HTTPXMock
    ):
        """A fresh legacy lock gets a key of its own (exclusive), sent on writes and released after."""
        httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": None, "solutionLockKey": None},
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
        )
        httpx_mock.add_response(
            method="DELETE",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
        )
        httpx_mock.add_response(method="DELETE", url=DELETE_ITEM_URL, status_code=204)

        client = StudioClient(PROJECT_ID)
        async with client.lock_session() as lock_info:
            key = lock_info.project_lock_key
            assert key and re.fullmatch(UUID_PATTERN, key)
            await client.delete_item_async("item-1")

        (acquire,) = requests_to(httpx_mock, "PUT", LEGACY_LOCK_URL)
        (write,) = requests_to(httpx_mock, "DELETE", DELETE_ITEM_URL)
        (release,) = requests_to(httpx_mock, "DELETE", LEGACY_LOCK_URL)
        assert acquire.url.path.endswith(f"/{key}")
        assert write.headers[HEADER_SW_LOCK_KEY] == key
        assert release.url.path.endswith(f"/{key}")

    async def test_each_fresh_legacy_lock_uses_its_own_key(self, httpx_mock: HTTPXMock):
        """Two pushes must not share a key: the server would treat the second as a renewal of the first."""
        for _ in range(2):
            httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
            httpx_mock.add_response(
                method="GET",
                url=LEGACY_LOCK_URL,
                json={"projectLockKey": None, "solutionLockKey": None},
            )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
            is_reusable=True,
        )
        httpx_mock.add_response(
            method="DELETE",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
            is_reusable=True,
        )

        keys = []
        for _ in range(2):
            async with StudioClient(PROJECT_ID).lock_session() as lock_info:
                keys.append(lock_info.project_lock_key)

        assert len(set(keys)) == 2

    async def test_existing_legacy_lock_is_reused_and_not_released(
        self, httpx_mock: HTTPXMock
    ):
        httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": "held-key", "solutionLockKey": "held-sol"},
        )
        mock_locked_write(httpx_mock, "held-key")

        client = StudioClient(PROJECT_ID)
        async with client.lock_session():
            await client.delete_item_async("item-1")

        assert requests_to(httpx_mock, "PUT", LEGACY_LOCK_URL) == []
        assert requests_to(httpx_mock, "DELETE", LEGACY_LOCK_URL) == []

    async def test_legacy_solution_key_alone_does_not_cover_file_writes(
        self, httpx_mock: HTTPXMock
    ):
        """The legacy endpoint guards the project with its own key: a held solution key is kept, a project key is acquired."""
        httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": None, "solutionLockKey": "held-sol"},
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
        )
        httpx_mock.add_response(
            method="DELETE",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=200,
        )
        httpx_mock.add_response(method="DELETE", url=DELETE_ITEM_URL, status_code=204)

        client = StudioClient(PROJECT_ID)
        async with client.lock_session() as lock_info:
            assert lock_info.solution_lock_key == "held-sol"
            key = lock_info.project_lock_key
            assert key and key != "held-sol"
            await client.delete_item_async("item-1")

        (write,) = requests_to(httpx_mock, "DELETE", DELETE_ITEM_URL)
        assert write.headers[HEADER_SW_LOCK_KEY] == key
        (release,) = requests_to(httpx_mock, "DELETE", LEGACY_LOCK_URL)
        assert release.url.path.endswith(f"/{key}")

    async def test_legacy_conflict_raises_lock_unavailable(self, httpx_mock: HTTPXMock):
        httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": None, "solutionLockKey": None},
        )
        httpx_mock.add_response(
            method="PUT",
            url=re.compile(rf"{LEGACY_LOCK_URL}/{UUID_PATTERN}\?api-version=2$"),
            status_code=423,
        )

        with pytest.raises(ProjectLockUnavailableError):
            async with StudioClient(PROJECT_ID).lock_session():
                pass

    async def test_legacy_lookup_answered_with_423_raises_lock_unavailable(
        self, httpx_mock: HTTPXMock
    ):
        """Another user's lock already rejects the first GET; it must read as contention, not a generic failure."""
        httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
        httpx_mock.add_response(method="GET", url=LEGACY_LOCK_URL, status_code=423)

        with pytest.raises(ProjectLockUnavailableError):
            async with StudioClient(PROJECT_ID).lock_session():
                raise AssertionError("the body must not run")

        assert requests_to(httpx_mock, "PUT", LEGACY_LOCK_URL) == []

    async def test_configuration_says_client_driven(self, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            url=CONFIGURATION_URL,
            json={
                **SERVER_DRIVEN_CONFIGURATION,
                "serverDrivesLockingStrategies": False,
            },
        )
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": "held-key", "solutionLockKey": None},
        )

        async with StudioClient(PROJECT_ID).lock_session() as lock_info:
            assert lock_info.project_lock_key == "held-key"

        assert requests_to(httpx_mock, "GET", f"{LOCKS_URL}?") == []


class TestProjectIdValidation:
    """UIPATH_PROJECT_ID comes from the environment and is interpolated into authenticated URLs."""

    @pytest.mark.parametrize(
        "project_id", ["..", ".", "a/../b", "a/b", "a?b", "a#b", "a\\b", "a b", ""]
    )
    def test_ids_that_would_leave_their_path_segment_are_rejected(
        self, project_id: str
    ):
        with pytest.raises(ValueError, match="Invalid Studio Web project id"):
            StudioClient(project_id)

    @pytest.mark.parametrize(
        "project_id", [PROJECT_ID, "9b1c0a4e-0f0d-4e51-9a7b-2c2a0f8e6d11", "my.project"]
    )
    def test_ordinary_ids_are_accepted(self, project_id: str):
        assert StudioClient(project_id)._project_id == project_id


class TestWritesOutsideASession:
    async def test_write_forwards_the_lock_the_project_reports(
        self, httpx_mock: HTTPXMock
    ):
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": "reported-key", "solutionLockKey": None},
        )
        mock_locked_write(httpx_mock, "reported-key")

        await StudioClient(PROJECT_ID).delete_item_async("item-1")

    async def test_write_does_not_forward_a_solution_key_alone(
        self, httpx_mock: HTTPXMock
    ):
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": None, "solutionLockKey": "held-sol"},
        )
        httpx_mock.add_response(method="DELETE", url=DELETE_ITEM_URL, status_code=204)

        await StudioClient(PROJECT_ID).delete_item_async("item-1")

        (write,) = requests_to(httpx_mock, "DELETE", DELETE_ITEM_URL)
        assert HEADER_SW_LOCK_KEY not in write.headers

    async def test_write_without_any_lock_sends_no_header(self, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": None, "solutionLockKey": None},
        )
        httpx_mock.add_response(method="DELETE", url=DELETE_ITEM_URL, status_code=204)

        await StudioClient(PROJECT_ID).delete_item_async("item-1")

        (write,) = requests_to(httpx_mock, "DELETE", DELETE_ITEM_URL)
        assert HEADER_SW_LOCK_KEY not in write.headers

    @pytest.mark.parametrize("status_code", [409, 423])
    async def test_write_rejected_as_lock_conflict_raises_lock_unavailable(
        self, httpx_mock: HTTPXMock, status_code: int
    ):
        httpx_mock.add_response(
            method="GET",
            url=LEGACY_LOCK_URL,
            json={"projectLockKey": None, "solutionLockKey": None},
        )
        httpx_mock.add_response(
            method="DELETE", url=DELETE_ITEM_URL, status_code=status_code
        )

        with pytest.raises(ProjectLockUnavailableError):
            await StudioClient(PROJECT_ID).delete_item_async("item-1")


async def test_resource_writes_carry_the_session_lock(httpx_mock: HTTPXMock):
    """create_referenced_resource runs inside the push's lock session and must send its key."""
    from uipath._cli._utils._studio_project import ReferencedResourceRequest

    httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
    httpx_mock.add_response(
        method="GET",
        url=LEGACY_LOCK_URL,
        json={"projectLockKey": "held-key", "solutionLockKey": None},
    )
    httpx_mock.add_response(
        url=PROJECT_URL, json={"solutionId": SOLUTION_ID, "projectType": "Agent"}
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/studio_/backend/api/resourcebuilder/solutions/{SOLUTION_ID}/resources/reference",
        match_headers={HEADER_SW_LOCK_KEY: "held-key"},
        json={"status": "ADDED", "resource": {}, "saved": True},
    )
    request = ReferencedResourceRequest.model_validate(
        {
            "key": "k",
            "kind": "asset",
            "type": "Text",
            "folder": {"folderKey": "f", "fullyQualifiedName": "F", "path": "F"},
        }
    )

    client = StudioClient(PROJECT_ID)
    async with client.lock_session():
        await client.create_referenced_resource(request)


@pytest.mark.parametrize("solution_id", [None, "", EMPTY_GUID, "<missing>"])
async def test_resource_write_without_a_solution_is_refused_before_the_request(
    httpx_mock: HTTPXMock, solution_id: str | None
):
    """Locking tolerates a standalone project; a resource import must not reach /solutions/None."""
    from uipath._cli._utils._studio_project import VirtualResourceRequest

    httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
    httpx_mock.add_response(
        method="GET",
        url=LEGACY_LOCK_URL,
        json={"projectLockKey": "held-key", "solutionLockKey": None},
    )
    details: dict[str, object] = {"id": PROJECT_ID, "projectType": "Agent"}
    if solution_id != "<missing>":
        details["solutionId"] = solution_id
    httpx_mock.add_response(url=PROJECT_URL, json=details)

    client = StudioClient(PROJECT_ID)
    with pytest.raises(
        StudioSolutionMissingError, match="not part of a solution"
    ) as exc:
        async with client.lock_session():
            await client.create_virtual_resource(
                VirtualResourceRequest(name="n", kind="asset")
            )

    # The guard is shared with debug and eval; push-only advice is added by push.
    assert "--ignore-resources" not in str(exc.value)

    assert (
        requests_to(
            httpx_mock, "GET", f"{BASE_URL}/studio_/backend/api/resourcebuilder"
        )
        == []
    )


@pytest.mark.parametrize("status_code", [409, 423])
async def test_resource_write_lock_conflict_aborts_instead_of_counting_as_failure(
    httpx_mock: HTTPXMock, status_code: int
):
    """_execute_action swallows EnrichedException for virtual resources; a lock conflict must not be one."""
    from uipath._cli._utils._studio_project import VirtualResourceRequest

    httpx_mock.add_response(url=CONFIGURATION_URL, status_code=404)
    httpx_mock.add_response(
        method="GET",
        url=LEGACY_LOCK_URL,
        json={"projectLockKey": "held-key", "solutionLockKey": None},
    )
    httpx_mock.add_response(
        url=PROJECT_URL, json={"solutionId": SOLUTION_ID, "projectType": "Agent"}
    )
    httpx_mock.add_response(
        url=f"{BASE_URL}/studio_/backend/api/resourcebuilder/solutions/{SOLUTION_ID}/entities",
        json={"resources": []},
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/studio_/backend/api/resourcebuilder/solutions/{SOLUTION_ID}/resources/virtual",
        match_headers={HEADER_SW_LOCK_KEY: "held-key"},
        status_code=status_code,
    )

    client = StudioClient(PROJECT_ID)
    with pytest.raises(ProjectLockUnavailableError):
        async with client.lock_session():
            await client.create_virtual_resource(
                VirtualResourceRequest(name="n", kind="asset")
            )
