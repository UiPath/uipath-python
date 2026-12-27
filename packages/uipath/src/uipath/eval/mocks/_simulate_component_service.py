"""Service for calling the simulate-component API."""

import json
from typing import Any

import httpx

from uipath._utils import Endpoint
from uipath.core.serialization import serialize_json
from uipath.platform.common import BaseService
from uipath.platform.constants import (
    HEADER_INTERNAL_ACCOUNT_ID,
    HEADER_INTERNAL_TENANT_ID,
)
from uipath.platform.errors import EnrichedException

# SimulationStatus.Failed on the wire.
_FAILED = 2


class SimulateComponentService(BaseService):
    async def simulate(self, payload: dict[str, Any]) -> dict[str, Any]:
        from uipath.platform.common import UiPathConfig

        headers: dict[str, str] = {}
        if UiPathConfig.tenant_id:
            headers[HEADER_INTERNAL_TENANT_ID] = UiPathConfig.tenant_id
        if UiPathConfig.organization_id:
            headers[HEADER_INTERNAL_ACCOUNT_ID] = UiPathConfig.organization_id

        try:
            response = await self.request_async(
                "POST",
                url=Endpoint(
                    "/agentsruntime_/api/execution/simulations/simulate-component"
                ),
                json=json.loads(serialize_json(payload)),
                headers=headers,
            )
        except EnrichedException as error:
            failed = _failed_simulation(error)
            if failed is None:
                raise
            return failed
        return response.json()


# A failed simulation is a 4xx or 5xx whose body is still the simulation response.
def _failed_simulation(error: EnrichedException) -> dict[str, Any] | None:
    if not isinstance(error.__cause__, httpx.HTTPStatusError):
        return None
    try:
        body = error.__cause__.response.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("status") != _FAILED:
        return None
    return body if isinstance(body.get("error"), dict) else None


def _create_simulate_component_service() -> SimulateComponentService:
    from uipath.platform import UiPath

    uipath = UiPath()
    return SimulateComponentService(
        config=uipath._config,
        execution_context=uipath._execution_context,
    )
