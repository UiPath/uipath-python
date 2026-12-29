"""A resource declaration as the ``uipath resources`` commands see it."""

import re
from dataclasses import dataclass

from uipath.resources import (
    CONNECTION_KIND,
    ENTITY_KIND,
    KIND_METHODS,
    METHOD_BY_KIND,
    RESOURCE_KINDS,
    SKILL_BUNDLE_KIND,
    TYPED_KINDS,
    binding_key,
    normalize_folder_path,
)

DECLARATIONS_FILE_NAME = "uipath_resources.py"
CLASS_NAME = "ProjectResources"
SDK_MODULE = "uipath.resources"
SDK_HELPER_NAME = "resource"
SDK_IMPORT_LINE = f"from {SDK_MODULE} import {SDK_HELPER_NAME}"
CONNECTION_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
"""A connection's id is a GUID."""

__all__ = [
    "CLASS_NAME",
    "CONNECTION_ID_PATTERN",
    "CONNECTION_KIND",
    "DECLARATIONS_FILE_NAME",
    "ENTITY_KIND",
    "KIND_METHODS",
    "METHOD_BY_KIND",
    "RESOURCE_KINDS",
    "SDK_HELPER_NAME",
    "SDK_IMPORT_LINE",
    "SDK_MODULE",
    "SKILL_BUNDLE_KIND",
    "TYPED_KINDS",
    "Declaration",
    "binding_identity",
    "binding_key",
    "normalize_folder_path",
    "resolve_kind",
]


@dataclass(frozen=True)
class Declaration:
    """One ``resource.<kind>(...)`` declaration, with literal values only.

    Attributes:
        kind: The kind as a binding names it (``asset``, ``mcpServer``).
        name: The resource name; ``""`` for a connection without a label.
        folder_path: The folder, or ``""`` for the project's own folder. Always
            ``""`` for a connection.
        type: An asset's value type, a bucket's provider, a process's kind, or
            a connection's connector key.
        id: A connection's id.
        version: A skill bundle's pinned version; ``None`` for ``latest``.
    """

    kind: str
    name: str
    folder_path: str = ""
    type: str | None = None
    id: str | None = None
    version: str | None = None

    @property
    def key(self) -> str:
        """The key the declaration's binding and its override share: a connection's id, else ``name.folder`` or the bare name."""
        if self.kind == CONNECTION_KIND:
            return self.id or ""
        return binding_key(self.name, self.folder_path or None)

    @property
    def identity(self) -> str:
        """``kind:key``, kinds compared without case: what makes two declarations the same resource."""
        return binding_identity(self.kind, self.key)

    @property
    def identity_fields(self) -> tuple[str | None, str | None]:
        """What makes two declarations the same resource beyond the key: a connection's id and connector (its label never identifies it), else name and folder."""
        if self.kind == CONNECTION_KIND:
            return ((self.id or "").lower(), self.type)
        return (self.name, self.folder_path)

    @property
    def method(self) -> str:
        """The ``resource.<method>`` that declares this kind."""
        return METHOD_BY_KIND[self.kind]

    @property
    def label(self) -> str:
        """The declaration named for a message: ``asset "InvoiceThreshold"``."""
        return f'{self.kind} "{self.name or self.key}"'


def binding_identity(kind: str, key: str) -> str:
    """``kind:key`` with the kind lowered: Studio Web writes some kinds as ``Asset`` or ``Connection``. A connection's key is its GUID, which compares without case too."""
    lowered = kind.lower()
    if lowered == CONNECTION_KIND.lower():
        key = key.lower()
    return f"{lowered}:{key}"


def resolve_kind(value: str) -> str | None:
    """The kind ``value`` names, in any of its spellings, or ``None``.

    Accepts the binding kind (``mcpServer``), the factory method
    (``mcp_server``) and any casing of either.
    """
    folded = value.replace("_", "").replace("-", "").lower()
    for kind in RESOURCE_KINDS:
        if kind.lower() == folded:
            return kind
    for method, kind in KIND_METHODS.items():
        if method.replace("_", "") == folded:
            return kind
    return None
