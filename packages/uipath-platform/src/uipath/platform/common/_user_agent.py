import functools
import importlib.metadata
import os
import re
import sys
from collections.abc import Iterable

from uipath.platform.constants import HEADER_USER_AGENT

_PRODUCT = "UiPath.Python.Sdk"
_DIST_INFO = ".dist-info"

# A package goes in the header only if its name and version are plain tokens:
# a space or a control character would break the header for every request.
_HEADER_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+!-]*")


def user_agent_value(specific_component: str) -> str:
    """Build the `x-uipath-user-agent` value for one SDK method.

    The first token names the method and the `uipath` version, for example
    `UiPath.Python.Sdk/UiPath.Python.Sdk.Activities.DocumentsService.extract/2.15.17`.
    A `name/version` token follows for every other installed uipath package,
    for example `uipath-core/0.5.6 uipath-platform/0.3.41`.
    """
    return f"{_PRODUCT}/{_PRODUCT}.Activities.{specific_component}/{_versions()}"


def header_user_agent(specific_component: str) -> dict[str, str]:
    return {HEADER_USER_AGENT: user_agent_value(specific_component)}


@functools.cache
def _versions() -> str:
    """Return the `uipath` version, then `name/version` for each other uipath package.

    For example `2.15.17 uipath-core/0.5.6 uipath-platform/0.3.41`, with the
    packages sorted by name. The installed packages don't change while the
    process runs, so this is read on the first request only.
    """
    packages = _uipath_dist_infos(sys.path)
    version = packages.pop("uipath", None) or _metadata_version("uipath") or "unknown"
    return " ".join(
        [version, *(f"{name}/{packages[name]}" for name in sorted(packages))]
    )


def _uipath_dist_infos(paths: Iterable[str]) -> dict[str, str]:
    """Map each installed uipath package to its version, from its dist-info name.

    Installers name a package's metadata folder `<name>-<version>.dist-info`,
    with any `-` in the name written as `_` (the PyPA "Recording installed
    projects" spec), so the folder names give both without opening a file.
    Packages are `uipath` and `uipath-*`.

    The first path with a package wins, as it does for imports. A path can
    hold two folders of one package, when a stale one is left beside the
    installed one (an interrupted upgrade, a layered image). The names can't
    tell which is installed, so that package's version comes from
    `importlib.metadata`, as for any other tool that reads it.
    """
    found: dict[str, str] = {}
    for path in paths:
        try:
            with os.scandir(path or ".") as entries:
                folders = [
                    entry.name
                    for entry in entries
                    if entry.name.lower().startswith("uipath")
                    and entry.name.lower().endswith(_DIST_INFO)
                ]
        except OSError:  # Missing folders, and zip files on sys.path.
            continue

        in_path: dict[str, set[str]] = {}
        for folder in folders:
            name, _, version = folder[: -len(_DIST_INFO)].partition("-")
            name = _normalize(name)
            if name != "uipath" and not name.startswith("uipath-"):
                continue
            if not (_HEADER_TOKEN.fullmatch(name) and _HEADER_TOKEN.fullmatch(version)):
                continue
            in_path.setdefault(name, set()).add(version)
        for name, versions in in_path.items():
            if name in found:
                continue
            installed = (
                versions.pop() if len(versions) == 1 else _metadata_version(name)
            )
            if installed:
                found[name] = installed
    return found


def _metadata_version(name: str) -> str | None:
    # Reads the package's METADATA, which the folder names avoid: only for a
    # package with two folders, or a `uipath` install without one (a legacy
    # egg, a zip on sys.path).
    try:
        version = importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None
    return version if _HEADER_TOKEN.fullmatch(version) else None


def _normalize(name: str) -> str:
    # PEP 503: `uipath_langchain` and `UiPath.LangChain` are `uipath-langchain`.
    return re.sub(r"[-_.]+", "-", name).lower()
