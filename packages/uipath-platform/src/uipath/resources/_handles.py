"""Typed handles for the resources a coded project declares.

A coded project names the platform resources it uses in one file,
``uipath_resources.py``, as attributes of a ``ProjectResources`` class::

    from uipath.resources import resource

    class ProjectResources:
        invoice_threshold = resource.asset(
            name="InvoiceThreshold", folder_path="Finance/Shared", type="integer"
        )
        review = resource.queue(name="Review")  # no folder: the project's own

Each ``resource.<kind>(...)`` call returns a frozen handle: plain data (the
kind, the name, the folder and the kind's own identifiers) that the code passes
to the SDK's existing methods, for example
``sdk.assets.retrieve(name=h.name, folder_path=h.folder_path)``. The handles
hold no SDK methods and make no requests.

The ``uipath`` CLI reads the file as text, never imports it, and derives the
project's ``bindings.json`` from the literal declarations, so every value in a
declaration must be a string literal. The kinds are those the SDK can override
at deploy time: the ``resource_type`` values of the overwrite models in
``uipath.platform.common._bindings``, so a kind is added in one place.
"""

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from uipath.platform.common._bindings import (
    ConnectionResourceOverwrite,
    EntityResourceOverwrite,
    GenericResourceOverwrite,
    SkillBundleResourceOverwrite,
    VersionMode,
    version_for_mode,
)


def _kinds_of(model: type[BaseModel]) -> tuple[str, ...]:
    return tuple(get_args(model.model_fields["resource_type"].annotation))


GENERIC_KINDS: tuple[str, ...] = _kinds_of(GenericResourceOverwrite)
"""Kinds found by name within a folder, with no identifier of their own."""

ENTITY_KIND: str = _kinds_of(EntityResourceOverwrite)[0]
CONNECTION_KIND: str = _kinds_of(ConnectionResourceOverwrite)[0]
SKILL_BUNDLE_KIND: str = _kinds_of(SkillBundleResourceOverwrite)[0]

RESOURCE_KINDS: tuple[str, ...] = (
    *GENERIC_KINDS,
    ENTITY_KIND,
    CONNECTION_KIND,
    SKILL_BUNDLE_KIND,
)
"""Every kind a declaration can have, as a binding names it (``mcpServer``)."""

TYPED_KINDS: frozenset[str] = frozenset({"asset", "bucket", "process"})
"""Kinds whose declaration may carry a ``type``: an asset's value type, a bucket's provider, a process's kind."""

ASSET_TYPES: tuple[str, ...] = (
    "text",
    "integer",
    "bool",
    "credential",
    "secret",
    "json",
)
BUCKET_TYPES: tuple[str, ...] = ("orchestrator", "amazon", "azure")

# The folder a solution writes for its own root; a declaration naming it has no folder.
_SOLUTION_ROOT_FOLDER = "solution_folder"


def normalize_folder_path(folder_path: str | None) -> str | None:
    """The folder a declaration names, or ``None`` for the project's own folder.

    Blank, ``"."`` and the solution's own root folder all mean the folder the
    project runs in, which a binding writes as ``"."``.

    Args:
        folder_path: The folder as declared.

    Returns:
        The folder, or ``None`` when the declaration names none.
    """
    if folder_path is None:
        return None
    trimmed = folder_path.strip()
    if not trimmed or trimmed == "." or trimmed == _SOLUTION_ROOT_FOLDER:
        return None
    return folder_path


def binding_key(name: str, folder_path: str | None) -> str:
    """``name.folderPath``, or the bare name without a folder: the key a binding and its override share."""
    return f"{name}.{folder_path}" if folder_path else name


class ResourceHandle(BaseModel):
    """A resource found by name within a folder.

    Attributes:
        kind: The resource kind, as a binding names it (``asset``, ``mcpServer``).
        name: The resource's name in Orchestrator or the service that owns it.
        folder_path: The folder the resource sits in; ``None`` for the folder the
            project runs in (a resource its solution creates).
        type: For an asset, its value type (text, integer, bool, credential,
            secret, json); for a bucket, its provider (orchestrator, amazon,
            azure); for a process, its kind. ``None`` otherwise.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    name: str
    folder_path: str | None = None
    type: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "ResourceHandle":
        if not self.name.strip():
            raise ValueError(f"a {self.kind} handle needs a non-blank name")
        if self.type is not None and self.kind not in TYPED_KINDS:
            raise ValueError(
                f"a {self.kind} takes no type: only {', '.join(sorted(TYPED_KINDS))} do"
            )
        return self

    @property
    def binding_key(self) -> str:
        """The key of the handle's binding, which a deploy-time override matches."""
        return binding_key(self.name, self.folder_path)


class EntityHandle(ResourceHandle):
    """A Data Fabric entity, found by name across the tenant.

    An entity is not folder scoped: a declaration never names a folder, and the
    solution never creates one, so ``folder_path`` is always ``None``. The
    folder an entity is bound to at deploy time arrives through the override.
    """

    kind: Literal["entity"] = "entity"
    folder_path: None = None


class ConnectionHandle(BaseModel):
    """An Integration Service connection, found by its id.

    Attributes:
        kind: Always ``connection``.
        id: The connection's id (a GUID), the key its binding and override share.
        connector: The connector key (``uipath-slack``), which types the connection.
        name: An optional label; it never identifies the connection.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["connection"] = "connection"
    id: str
    connector: str
    name: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "ConnectionHandle":
        if not self.id.strip():
            raise ValueError("a connection handle needs its id")
        if not self.connector.strip():
            raise ValueError("a connection handle needs its connector key")
        return self

    @property
    def binding_key(self) -> str:
        """The key of the handle's binding: the connection's id."""
        return self.id


class SkillBundleHandle(ResourceHandle):
    """A skill bundle, found by name within a folder, at a pinned or the latest version.

    Attributes:
        version_mode: ``pinned`` when ``version`` names the version to use,
            ``latest`` to take the newest one at run start.
        version: The pinned version (a version number, a tag or a ``sha256:``
            digest); ``None`` for ``latest``.
    """

    kind: Literal["skillBundle"] = "skillBundle"
    version_mode: VersionMode = VersionMode.LATEST
    version: str | None = None

    @model_validator(mode="after")
    def _check_version(self) -> "SkillBundleHandle":
        # Raises for a pinned bundle without a version.
        object.__setattr__(
            self, "version", version_for_mode(self.version_mode, self.version)
        )
        return self


Handle = ResourceHandle | ConnectionHandle
"""Any handle a declaration can produce."""


class ResourceFactory:
    """Builds the handles a project's ``uipath_resources.py`` declares.

    One method per kind the SDK can override. Every argument is a keyword, and
    the CLI reads only string literals, so a declaration is
    ``resource.queue(name="Review")`` and never ``resource.queue(QUEUE_NAME)``.
    """

    @staticmethod
    def _generic(
        kind: str, name: str, folder_path: str | None, type: str | None = None
    ) -> ResourceHandle:
        return ResourceHandle(
            kind=kind,
            name=name,
            folder_path=normalize_folder_path(folder_path),
            type=type,
        )

    def asset(
        self, *, name: str, folder_path: str | None = None, type: str | None = None
    ) -> ResourceHandle:
        """An Orchestrator asset; ``type`` is its value type (text, integer, bool, credential, secret, json)."""
        return self._generic("asset", name, folder_path, type)

    def bucket(
        self, *, name: str, folder_path: str | None = None, type: str | None = None
    ) -> ResourceHandle:
        """An Orchestrator storage bucket; ``type`` is its provider (orchestrator, amazon, azure)."""
        return self._generic("bucket", name, folder_path, type)

    def queue(self, *, name: str, folder_path: str | None = None) -> ResourceHandle:
        """An Orchestrator queue."""
        return self._generic("queue", name, folder_path)

    def process(
        self, *, name: str, folder_path: str | None = None, type: str | None = None
    ) -> ResourceHandle:
        """An Orchestrator process (a release); ``type`` is its kind, written as given."""
        return self._generic("process", name, folder_path, type)

    def index(self, *, name: str, folder_path: str | None = None) -> ResourceHandle:
        """A Context Grounding index."""
        return self._generic("index", name, folder_path)

    def app(self, *, name: str, folder_path: str | None = None) -> ResourceHandle:
        """An app (an Action Center app, a web app)."""
        return self._generic("app", name, folder_path)

    def mcp_server(
        self, *, name: str, folder_path: str | None = None
    ) -> ResourceHandle:
        """An MCP server registered in Orchestrator."""
        return self._generic("mcpServer", name, folder_path)

    def remote_a2a_agent(
        self, *, name: str, folder_path: str | None = None
    ) -> ResourceHandle:
        """A remote A2A agent registered in Agent Hub."""
        return self._generic("remoteA2aAgent", name, folder_path)

    def memory_space(
        self, *, name: str, folder_path: str | None = None
    ) -> ResourceHandle:
        """A memory space."""
        return self._generic("memorySpace", name, folder_path)

    def business_rule(
        self, *, name: str, folder_path: str | None = None
    ) -> ResourceHandle:
        """A business rule deployed to Orchestrator."""
        return self._generic("businessRule", name, folder_path)

    def ontology(self, *, name: str, folder_path: str | None = None) -> ResourceHandle:
        """An ontology."""
        return self._generic("ontology", name, folder_path)

    def entity(self, *, name: str) -> EntityHandle:
        """A Data Fabric entity, found by name across the tenant; it takes no folder."""
        return EntityHandle(name=name)

    def connection(
        self, *, id: str, connector: str, name: str | None = None
    ) -> ConnectionHandle:
        """An Integration Service connection, by its id and connector key."""
        return ConnectionHandle(id=id, connector=connector, name=name)

    def skill_bundle(
        self, *, name: str, folder_path: str | None = None, version: str | None = None
    ) -> SkillBundleHandle:
        """A skill bundle; ``version`` pins one, ``None``, blank or ``"latest"`` takes the newest at run start (the same rule the CLI reads the file with)."""
        latest = (
            version is None
            or not version.strip()
            or version.strip().lower() == VersionMode.LATEST
        )
        return SkillBundleHandle(
            name=name,
            folder_path=normalize_folder_path(folder_path),
            version_mode=VersionMode.LATEST if latest else VersionMode.PINNED,
            version=None if latest else version,
        )


resource = ResourceFactory()
"""The factory a ``uipath_resources.py`` imports: ``from uipath.resources import resource``."""

KIND_METHODS: dict[str, str] = {
    "asset": "asset",
    "bucket": "bucket",
    "queue": "queue",
    "process": "process",
    "index": "index",
    "app": "app",
    "mcp_server": "mcpServer",
    "remote_a2a_agent": "remoteA2aAgent",
    "memory_space": "memorySpace",
    "business_rule": "businessRule",
    "ontology": "ontology",
    "entity": "entity",
    "connection": "connection",
    "skill_bundle": "skillBundle",
}
"""The ``resource.<method>`` a declaration calls, by method name, to the kind it declares."""

METHOD_BY_KIND: dict[str, str] = {kind: method for method, kind in KIND_METHODS.items()}
"""The factory method that declares each kind."""
