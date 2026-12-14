"""Bearer header for connections the CLI opens."""

from collections.abc import Mapping

from uipath.platform.common._job_access_token import follow_job_access_token

_BEARER = "Bearer "


def with_current_access_token(headers: Mapping[str, str]) -> dict[str, str]:
    """Copy ``headers``; an ``Authorization`` with the job's starting token gets a current one."""
    result = dict(headers)
    authorization = result.get("Authorization")
    if not authorization or not authorization.startswith(_BEARER):
        return result
    held = authorization[len(_BEARER) :]
    current = follow_job_access_token(held)
    if current != held:
        result["Authorization"] = f"{_BEARER}{current}"
    return result
