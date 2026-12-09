import functools
import importlib.metadata
import re

from uipath.platform.constants import HEADER_USER_AGENT

_PRODUCT = "UiPath.Python.Sdk"

# A package goes in the header only if its name and version are plain tokens:
# a space or a control character would break the header for every request.
_HEADER_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+!-]*")


def user_agent_value(specific_component: str) -> str:
    """Build the `x-uipath-user-agent` value for one SDK method.

    The first token names the method and the `uipath` version, for example
    `UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.DocumentsService.extract/2.15.17`.
    A `name/version` token follows for every other installed uipath package,
    for example `uipath-core/0.5.6 uipath-platform/0.3.29`.
    """
    product_component = f"{_PRODUCT}.Activities.{specific_component}"

    try:
        version = importlib.metadata.version("uipath")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"

    value = f"{_PRODUCT}/{product_component}/{version}"
    if package_versions := _uipath_package_versions():
        value = f"{value} {package_versions}"
    return value


def header_user_agent(specific_component: str) -> dict[str, str]:
    return {HEADER_USER_AGENT: user_agent_value(specific_component)}


@functools.cache
def _uipath_package_versions() -> str:
    """Return `name/version` for each installed uipath package except `uipath`.

    Packages are `uipath-*` distributions, such as `uipath-platform` or
    `uipath-langchain`, sorted by name. `uipath` itself is left out because
    the first token of the header already carries its version. Reading the
    installed distributions is slow, so the result is cached after the first
    call. Threads that make their first call at the same time may each read
    them, which gives the same result.
    """
    versions: dict[str, str] = {}
    for distribution in importlib.metadata.distributions():
        name = _normalize(distribution.name or "")
        version = distribution.version or ""
        if not name.startswith("uipath-"):
            continue
        if not (_HEADER_TOKEN.fullmatch(name) and _HEADER_TOKEN.fullmatch(version)):
            continue
        # The first distribution found is the one Python imports.
        versions.setdefault(name, version)
    return " ".join(f"{name}/{versions[name]}" for name in sorted(versions))


def _normalize(name: str) -> str:
    # PEP 503: `uipath_langchain` and `UiPath.LangChain` are `uipath-langchain`.
    return re.sub(r"[-_.]+", "-", name).lower()
