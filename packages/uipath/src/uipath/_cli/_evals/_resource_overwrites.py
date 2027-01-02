"""The project's resource overrides, for every command that runs its evaluators."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from uipath._cli._utils._studio_project import StudioClient
from uipath.platform.common import ResourceOverwritesContext, UiPathConfig

logger = logging.getLogger(__name__)


@asynccontextmanager
async def project_resource_overwrites() -> AsyncIterator[None]:
    """Apply the overrides Studio Web has for this project, if it is one."""
    project_id = UiPathConfig.project_id
    if not project_id:
        logger.debug(
            "No UIPATH_PROJECT_ID configured, executing evaluation without resource overwrites"
        )
        yield
        return

    # The overrides Studio Web returns are keyed by the bindings it is sent,
    # which are derived from uipath_resources.py.
    from uipath._cli.cli_resources import regenerate_bindings

    await asyncio.to_thread(regenerate_bindings, os.getcwd(), via_logger=True)
    studio_client = StudioClient(project_id)
    async with ResourceOverwritesContext(
        lambda: studio_client.get_resource_overwrites()
    ):
        yield
