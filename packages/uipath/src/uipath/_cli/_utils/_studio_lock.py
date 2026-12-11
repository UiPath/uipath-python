"""Studio Web project locking for pushes.

Studio Web runs one of two locking models, announced by
``GET /api/Locks/Configuration``:

* **Server-driven** (``serverDrivesLockingStrategies: true``): the client asks
  ``PUT /api/Locks/{lockKey}?pId=…[&sId=…]`` for a lock and the server decides
  what gets locked (project, or project plus solution) and returns the keys.
  Conflicts with another user's session come back as 409/423.
* **Client-driven** (legacy, or the configuration endpoint is missing): the
  client manages ``/api/Project/{pid}/Lock`` itself.

In both models every write carries the project lock key in the
``x-uipath-sw-lockkey`` header. A lock the same user already holds (an open
Studio Web tab, a previous CLI run) is renewed and reused, never released, so
the other session keeps it once the push is done.

A lock lives for ``LockExpirationTimeInSeconds`` (60 s by default) and is
extended by repeating the acquisition request with the same key. The session
renews on the designer's cadence; once a renewal fails, further writes refuse
to go out rather than run without a lock.
"""

import asyncio
import logging
import os
import uuid
from typing import Any, Awaitable, Callable, Optional, Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from uipath.platform import UiPath
from uipath.platform.constants import ENV_TENANT_ID, HEADER_TENANT_ID
from uipath.platform.errors import EnrichedException

logger = logging.getLogger(__name__)

STUDIO_BACKEND_API = "/studio_/backend/api"
LOCKS_CONFIGURATION_URL = f"{STUDIO_BACKEND_API}/Locks/Configuration"
LOCKS_URL = f"{STUDIO_BACKEND_API}/Locks"
LEGACY_LOCK_API_VERSION = "2"
# The legacy PUT needs a path segment after Lock/: a placeholder id plus the lock type.
LEGACY_LOCK_ACQUIRE_PATH = "dummy-uuid-Shared"
EMPTY_GUID = "00000000-0000-0000-0000-000000000000"
LOCK_CONFLICT_STATUS_CODES = (409, 423)
# Studio Web's default ``LockExpirationTimeInSeconds``; the designer renews at
# 0.8 of it and retries a failed renewal after half of what is left.
LOCK_LEASE_SECONDS = 60.0
LOCK_RENEW_INTERVAL_SECONDS = 0.8 * LOCK_LEASE_SECONDS
LOCK_RENEW_RETRY_SECONDS = (LOCK_LEASE_SECONDS - LOCK_RENEW_INTERVAL_SECONDS) / 2

LOCK_UNAVAILABLE_MESSAGE = (
    "The project is locked by another user or session (for example an open "
    "Studio Web tab of another user). Wait for that session to finish, then "
    "try again."
)


class ProjectLockUnavailableError(RuntimeError):
    """Raised when a project lock prevents execution."""

    pass


class LockInfo(BaseModel):
    """The lock keys a push holds: one per project and, when the tenant locks the solution alongside it, one per solution."""

    model_config = ConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        use_enum_values=True,
        arbitrary_types_allowed=True,
        extra="allow",
    )
    project_lock_key: Optional[str] = Field(default=None, alias="projectLockKey")
    solution_lock_key: Optional[str] = Field(default=None, alias="solutionLockKey")

    @property
    def header_key(self) -> Optional[str]:
        """The key sent as ``x-uipath-sw-lockkey``: the project key, else the solution key."""
        return self.project_lock_key or self.solution_lock_key


class LockingConfiguration(BaseModel):
    """Mirrors Studio Web's ``LockingConfigurationDto``; only the strategy flag is consumed."""

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )
    server_drives_locking_strategies: bool = Field(
        default=False, alias="serverDrivesLockingStrategies"
    )


class LockDto(BaseModel):
    """Mirrors Studio Web's ``LockDto``; only the fields we read are typed."""

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, extra="allow"
    )
    lock_key: str = Field(alias="lockKey")
    resource_type: Optional[str] = Field(default=None, alias="resourceType")
    is_shared: Optional[bool] = Field(default=None, alias="isShared")


class LockProvider(Protocol):
    """Acquires a lock for one push and releases it afterwards."""

    async def acquire(self) -> LockInfo:
        """Acquire (or renew) the project lock and return its keys."""
        ...

    async def renew(self, lock_info: LockInfo) -> None:
        """Extend the lease of the keys ``acquire`` returned."""
        ...

    async def release(self, lock_info: LockInfo) -> None:
        """Release the keys ``acquire`` returned; a no-op for a borrowed lock."""
        ...


def _tenant_headers() -> dict[str, str]:
    tenant_id = os.getenv(ENV_TENANT_ID)
    return {HEADER_TENANT_ID: tenant_id} if tenant_id else {}


def raise_if_lock_conflict(error: EnrichedException) -> None:
    """Turn a 409/423 from Studio Web into ``ProjectLockUnavailableError``; other errors pass."""
    if error.status_code in LOCK_CONFLICT_STATUS_CODES:
        raise ProjectLockUnavailableError(LOCK_UNAVAILABLE_MESSAGE) from error


async def get_locking_configuration(uipath: UiPath) -> LockingConfiguration:
    """Read the tenant's locking model. A 404 means an older deployment: client-driven."""
    try:
        response = await uipath.api_client.request_async(
            "GET",
            url=LOCKS_CONFIGURATION_URL,
            scoped="org",
            headers=_tenant_headers(),
        )
    except EnrichedException as e:
        if e.status_code == 404:
            return LockingConfiguration()
        raise
    return LockingConfiguration.model_validate(response.json())


class ServerDrivenLockProvider:
    """Locks through ``/api/Locks``; the server picks the locking strategy."""

    def __init__(
        self, uipath: UiPath, project_id: str, solution_id: Optional[str]
    ) -> None:
        self._uipath = uipath
        self._project_id = project_id
        self._solution_id = solution_id
        # Set by acquire(): a lock found on the server before we asked for one
        # belongs to another session of the same user, so release() leaves it.
        self._borrowed = False
        self._shared_only = True
        # The key the acquisition PUT was made with; repeating it renews.
        self._lock_key: Optional[str] = None

    def _query(self, **extra: str) -> dict[str, str]:
        # The server builds the solution identifier from `sId`; a solution-linked
        # project locked with only `pId` is rejected as an invalid identifier.
        params = {"pId": self._project_id, **extra}
        if self._solution_id and self._solution_id != EMPTY_GUID:
            params["sId"] = self._solution_id
        return params

    async def _get_existing_lock(self) -> Optional[LockDto]:
        try:
            response = await self._uipath.api_client.request_async(
                "GET",
                url=LOCKS_URL,
                scoped="org",
                params=self._query(),
                headers=_tenant_headers(),
            )
        except EnrichedException as e:
            if e.status_code == 401:
                raise
            logger.debug("Existing lock lookup failed, acquiring a fresh one: %s", e)
            return None
        except httpx.HTTPError as e:
            logger.debug("Existing lock lookup failed, acquiring a fresh one: %s", e)
            return None
        if response.status_code == 204 or not response.content:
            return None
        return LockDto.model_validate(response.json())

    async def acquire(self) -> LockInfo:
        """Renew a lock this user already holds, otherwise acquire a fresh one.

        The server locks the project exclusively whatever ``sharedOnly`` says,
        so a second key from the same user would conflict. Reusing the existing
        key makes the server treat the PUT as a renew (same key, same user).
        """
        existing = await self._get_existing_lock()
        if existing is not None:
            self._borrowed = True
            self._shared_only = bool(existing.is_shared)
            lock_key = existing.lock_key
        else:
            self._borrowed = False
            self._shared_only = True
            lock_key = str(uuid.uuid4())
        self._lock_key = lock_key
        return await self._put(lock_key)

    async def _put(self, lock_key: str) -> LockInfo:
        try:
            response = await self._uipath.api_client.request_async(
                "PUT",
                url=f"{LOCKS_URL}/{quote(lock_key, safe='')}",
                scoped="org",
                params=self._query(),
                headers=_tenant_headers(),
                json={"sharedOnly": self._shared_only},
            )
        except EnrichedException as e:
            raise_if_lock_conflict(e)
            raise

        locks = [LockDto.model_validate(item) for item in response.json()]
        keys_by_type = {lock.resource_type: lock.lock_key for lock in locks}
        return LockInfo(
            project_lock_key=keys_by_type.get("Project"),
            solution_lock_key=keys_by_type.get("Solution"),
        )

    async def renew(self, lock_info: LockInfo) -> None:
        """Repeat the acquisition PUT: the same key extends every lock it granted."""
        if self._lock_key is None:
            raise RuntimeError("renew() called before acquire()")
        await self._put(self._lock_key)

    async def release(self, lock_info: LockInfo) -> None:
        """Delete every key acquired; skipped for a borrowed lock."""
        if self._borrowed:
            logger.debug("Lock belongs to another session of this user; not released.")
            return
        keys = [
            key
            for key in (lock_info.project_lock_key, lock_info.solution_lock_key)
            if key
        ]
        failures: list[Exception] = []
        # Keep going after a failed DELETE so the other key is not leaked.
        for key in keys:
            try:
                await self._uipath.api_client.request_async(
                    "DELETE",
                    url=f"{LOCKS_URL}/{quote(key, safe='')}",
                    scoped="org",
                    params=self._query(sharedOnly=str(self._shared_only).lower()),
                    headers=_tenant_headers(),
                )
            except (EnrichedException, httpx.HTTPError) as e:
                failures.append(e)
        if failures:
            raise failures[0]


class ClientDrivenLockProvider:
    """Locks through the legacy ``/api/Project/{pid}/Lock`` endpoints."""

    def __init__(self, uipath: UiPath, project_id: str) -> None:
        self._uipath = uipath
        # Quoted so the id stays one path segment whatever the environment holds.
        self._base_url = (
            f"{STUDIO_BACKEND_API}/Project/{quote(project_id, safe='')}/Lock"
        )
        self._borrowed = False

    async def _get(self) -> LockInfo:
        response = await self._uipath.api_client.request_async(
            "GET", url=self._base_url, scoped="org"
        )
        return LockInfo.model_validate(response.json())

    async def acquire(self) -> LockInfo:
        """Reuse the project lock reported by the server, otherwise create one and read its key back.

        Only the project key counts: the legacy endpoint guards the project with
        its own key, so a solution key alone does not cover file writes.
        """
        lock_info = await self._get()
        if lock_info.project_lock_key:
            self._borrowed = True
            return lock_info
        self._borrowed = False
        try:
            await self._uipath.api_client.request_async(
                "PUT",
                url=f"{self._base_url}/{LEGACY_LOCK_ACQUIRE_PATH}",
                scoped="org",
                params={"api-version": LEGACY_LOCK_API_VERSION},
            )
        except EnrichedException as e:
            raise_if_lock_conflict(e)
            raise
        lock_info = await self._get()
        if not lock_info.project_lock_key:
            raise ProjectLockUnavailableError(
                "Studio Web did not return a project lock key after acquiring the lock."
            )
        return lock_info

    async def renew(self, lock_info: LockInfo) -> None:
        """``PUT /Lock/{key}`` locks for a minute, or extends a lock held with that key."""
        key = lock_info.project_lock_key
        if not key:
            raise RuntimeError("renew() called without a project lock key")
        try:
            await self._uipath.api_client.request_async(
                "PUT",
                url=f"{self._base_url}/{quote(key, safe='')}",
                scoped="org",
                params={"api-version": LEGACY_LOCK_API_VERSION},
            )
        except EnrichedException as e:
            raise_if_lock_conflict(e)
            raise

    async def release(self, lock_info: LockInfo) -> None:
        """Delete the project key acquired; skipped for a borrowed lock."""
        if self._borrowed:
            return
        key = lock_info.project_lock_key
        if not key:
            return
        await self._uipath.api_client.request_async(
            "DELETE",
            url=f"{self._base_url}/{quote(key, safe='')}",
            scoped="org",
            params={"api-version": LEGACY_LOCK_API_VERSION},
        )


async def renew_lock_until_cancelled(
    provider: LockProvider, lock_info: LockInfo
) -> None:
    """Renew the lease on the designer's cadence until cancelled.

    A conflict means another session took the lock, so renewal stops at once.
    Any other failure is retried once within the remaining lease; a second
    failure ends renewal with that error. The caller checks the task before
    each write and refuses to write once renewal has ended.
    """
    while True:
        await asyncio.sleep(LOCK_RENEW_INTERVAL_SECONDS)
        try:
            await provider.renew(lock_info)
        except ProjectLockUnavailableError:
            raise
        except Exception as e:
            logger.debug("Lock renewal failed (%s); retrying once.", type(e).__name__)
            await asyncio.sleep(LOCK_RENEW_RETRY_SECONDS)
            await provider.renew(lock_info)


async def create_lock_provider(
    uipath: UiPath,
    project_id: str,
    get_solution_id: Callable[[], Awaitable[Any]],
) -> LockProvider:
    """Pick the provider matching the tenant's locking configuration."""
    configuration = await get_locking_configuration(uipath)
    if not configuration.server_drives_locking_strategies:
        return ClientDrivenLockProvider(uipath, project_id)

    # A solution-linked project locked without its solution id is rejected by
    # the server, so a failed lookup is raised as is rather than retried as a
    # standalone project with a misleading lock error.
    solution_id: Optional[str] = await get_solution_id()
    return ServerDrivenLockProvider(uipath, project_id, solution_id or None)
