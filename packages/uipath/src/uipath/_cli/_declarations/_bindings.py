"""``bindings.json`` derived from the project's resource declarations.

The declarations are the source and the bindings a build output: ``uipath
resources generate-bindings``, ``pack`` and ``push`` write them before they read them.
A hand-written ``bindings.json`` is the base: its entries are kept, except an
entry a declaration replaces (same kind and key) and entries an earlier
derivation wrote (``metadata.Source`` is ``code``), so bindings for kinds
declared by hand (an MCP server a low-code agent uses, a guardrail) keep working.

Entry shapes match what Studio Web and the ``uip`` CLI write for the same kind,
so Solutions and Orchestrator read them as they read theirs.
"""

import json
import os
import tempfile
from dataclasses import dataclass, field
from typing import Any

from ._model import CONNECTION_KIND, SKILL_BUNDLE_KIND, Declaration, binding_identity
from ._parser import parse_declarations
from ._project import bindings_path, read_declarations_file, replacement_mode

BINDINGS_FILE_VERSION = "2.0"
# ``metadata.BindingsVersion`` of a derived entry; Solutions needs at least 2.2 to offer an override.
_BINDINGS_ENTRY_VERSION = "2.2"
DERIVED_BINDING_SOURCE = "code"
"""``metadata.Source`` stamped on every derived entry."""
# ``folderPath`` of a binding whose declaration names no folder: the folder the project runs in.
_PROJECT_FOLDER = "."


class BindingsFileError(Exception):
    """The existing ``bindings.json`` cannot be read, so nothing is derived over it."""


class BindingsDerivationError(Exception):
    """Some declarations cannot become bindings, so none are written.

    A declaration the parser cannot read, or two declarations that collide on
    one binding key, would leave the package without a binding the code
    relies on; the previous ``bindings.json`` is kept until the file is fixed.
    """

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("\n".join(problems))


@dataclass(frozen=True)
class DerivedBindings:
    """The bindings document derived from a set of declarations.

    Attributes:
        document: The ``bindings.json`` content: the base document with its
            ``resources`` replaced, so other top-level fields (``$schema``) stay.
        derived: Entries written from declarations.
        kept: Entries kept from the base document.
        warnings: Repeated declarations of one resource with different types or versions; the first is used.
        errors: Distinct declarations that collide on one binding key; no document should be written.
    """

    document: dict[str, Any]
    derived: int
    kept: int
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BindingsSync:
    """What regenerating a project's ``bindings.json`` did.

    Attributes:
        path: The bindings file.
        declarations_file: The declarations file, relative to the project root;
            ``None`` when the project has none and only stale generated entries
            were dropped.
        declared: Declarations read.
        derived: Entries written from them.
        kept: Hand-written entries kept.
        changed: Whether the file's content changed.
        warnings: Repeated declarations with different types or versions, one line each.
    """

    path: str
    declarations_file: str | None
    declared: int
    derived: int
    kept: int
    changed: bool
    warnings: list[str] = field(default_factory=list)


def _value(default: str, display_name: str) -> dict[str, Any]:
    return {"defaultValue": default, "isExpression": False, "displayName": display_name}


def _connection_entry(declaration: Declaration) -> dict[str, Any]:
    # Studio Web's shape for a connection binding.
    connection_id = declaration.id or ""
    return {
        "resource": declaration.kind,
        "key": connection_id,
        "value": {"ConnectionId": _value(connection_id, "Connection")},
        "metadata": {
            "BindingsVersion": _BINDINGS_ENTRY_VERSION,
            "Connector": declaration.type,
            "UseConnectionService": "true",
            "SolutionsSupport": "true",
            "Source": DERIVED_BINDING_SOURCE,
        },
    }


def binding_entry(declaration: Declaration) -> dict[str, Any]:
    """The ``bindings.json`` entry one declaration derives."""
    if declaration.kind == CONNECTION_KIND:
        return _connection_entry(declaration)
    value: dict[str, Any] = {
        "name": _value(declaration.name, "Name"),
        "folderPath": _value(declaration.folder_path or _PROJECT_FOLDER, "Folder Path"),
    }
    if declaration.kind == SKILL_BUNDLE_KIND:
        value["version"] = _value(declaration.version or "latest", "Version")
    metadata: dict[str, Any] = {"BindingsVersion": _BINDINGS_ENTRY_VERSION}
    if declaration.type:
        metadata["SubType"] = declaration.type
    metadata["Source"] = DERIVED_BINDING_SOURCE
    return {
        "resource": declaration.kind,
        "key": declaration.key,
        "value": value,
        "metadata": metadata,
    }


def is_derived_binding(entry: dict[str, Any]) -> bool:
    """Whether an entry was written from a declaration by an earlier derivation."""
    metadata = entry.get("metadata")
    return (
        isinstance(metadata, dict) and metadata.get("Source") == DERIVED_BINDING_SOURCE
    )


def derive_bindings(
    declarations: list[Declaration], base: dict[str, Any] | None
) -> DerivedBindings:
    """One entry per declared kind and key, after the base entries the declarations leave in place.

    Two declarations of the same resource (same kind, name and folder) are one
    binding, with a warning when their type or version differ. Two different
    resources that share a key, ``asset(name="Review.Shared")`` and
    ``asset(name="Review", folder_path="Shared")``, or one connection id with
    two connectors, cannot both be bound and are reported in ``errors``. A
    connection's label is not part of its identity.
    """
    derived: dict[str, dict[str, Any]] = {}
    first_declared: dict[str, Declaration] = {}
    warnings: list[str] = []
    errors: list[str] = []
    for declaration in declarations:
        identity = declaration.identity
        first = first_declared.get(identity)
        if first is not None:
            if first.identity_fields != declaration.identity_fields:
                errors.append(
                    f"{_describe(declaration)} and {_describe(first)} would share the "
                    f'binding key "{declaration.key}", so the SDK could not tell their '
                    f"overrides apart; rename one of them."
                )
            elif (first.type, first.version) != (declaration.type, declaration.version):
                what = "versions" if declaration.kind == SKILL_BUNDLE_KIND else "types"
                warnings.append(
                    f'{declaration.kind} "{declaration.key}" is declared more than once '
                    f"with different {what}; the first declaration is used."
                )
            continue
        derived[identity] = binding_entry(declaration)
        first_declared[identity] = declaration

    kept: list[dict[str, Any]] = []
    for entry in (base or {}).get("resources", []):
        if not isinstance(entry, dict) or is_derived_binding(entry):
            continue
        identity = binding_identity(
            str(entry.get("resource", "")), str(entry.get("key", ""))
        )
        declared_here = first_declared.get(identity)
        if declared_here is None:
            kept.append(entry)
        elif not _same_resource(entry, declared_here):
            errors.append(
                f"{_describe(declared_here)} would replace the hand-written binding "
                f'"{entry.get("key")}" for {_describe_entry(entry)}, a different resource '
                f"with the same key; rename one of them or remove the hand-written entry."
            )
    # The base document is kept whole; only what the declarations own changes.
    document: dict[str, Any] = dict(base) if base else {}
    if not isinstance(document.get("version"), str):
        document["version"] = BINDINGS_FILE_VERSION
    document["resources"] = [*kept, *derived.values()]
    return DerivedBindings(
        document=document,
        derived=len(derived),
        kept=len(kept),
        warnings=warnings,
        errors=errors,
    )


def _entry_value(entry: dict[str, Any], field: str) -> str | None:
    value = entry.get("value")
    if not isinstance(value, dict) or not isinstance(value.get(field), dict):
        return None
    default = value[field].get("defaultValue")
    return default if isinstance(default, str) else None


def _same_resource(entry: dict[str, Any], declaration: Declaration) -> bool:
    """Whether a hand-written binding names the resource a declaration does, beyond sharing its key: for a connection its id, otherwise its name and folder."""
    if declaration.kind == CONNECTION_KIND:
        return (_entry_value(entry, "ConnectionId") or "").lower() == (
            declaration.id or ""
        ).lower()
    name = _entry_value(entry, "name")
    folder = _entry_value(entry, "folderPath")
    if name is None:
        return True  # Nothing to compare: the entry says only what its key says.
    declared_folder = declaration.folder_path or _PROJECT_FOLDER
    return name == declaration.name and (folder or _PROJECT_FOLDER) == declared_folder


def _describe_entry(entry: dict[str, Any]) -> str:
    name = _entry_value(entry, "name") or _entry_value(entry, "ConnectionId") or ""
    folder = _entry_value(entry, "folderPath")
    where = (
        f' in folder "{folder}"'
        if folder and folder != _PROJECT_FOLDER
        else " without a folder"
    )
    return f'{entry.get("resource")} "{name}"{where}'


def _describe(declaration: Declaration) -> str:
    if declaration.kind == CONNECTION_KIND:
        return f'connection {declaration.id} of connector "{declaration.type}"'
    folder = (
        f' in folder "{declaration.folder_path}"'
        if declaration.folder_path
        else " without a folder"
    )
    return f'{declaration.kind} "{declaration.name}"{folder}'


def read_bindings_document(path: str) -> dict[str, Any] | None:
    """The bindings file at ``path``, or ``None`` when it is absent or empty.

    Raises:
        BindingsFileError: The file is not a JSON object with a ``resources`` list.
    """
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        content = f.read()
    if not content.strip():
        return None
    try:
        document = json.loads(content)
    except json.JSONDecodeError as error:
        raise BindingsFileError(f"{path} is not valid JSON ({error}).") from error
    if not isinstance(document, dict):
        raise BindingsFileError(f"{path} must be a JSON object.")
    if not isinstance(document.get("resources"), list):
        raise BindingsFileError(f'{path} is missing a "resources" list.')
    return document


def serialize_bindings(document: dict[str, Any]) -> str:
    """Four-space JSON, as ``uipath init`` writes the file."""
    return json.dumps(document, indent=4)


def write_bindings_file(path: str, content: str) -> None:
    """Writes ``content`` to ``path`` through a temporary file beside it, so a failed write never leaves a truncated file, keeping the file's permissions."""
    folder = os.path.dirname(path) or "."
    handle, temporary = tempfile.mkstemp(
        prefix=".bindings-", suffix=".json.tmp", dir=folder
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(temporary, replacement_mode(path))
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise


def sync_bindings(root: str) -> BindingsSync | None:
    """Regenerates ``bindings.json`` from the project's declarations file.

    Without a declarations file, entries an earlier derivation wrote are
    dropped and the hand-written ones kept; ``None`` is returned when the
    project has neither file. Nothing is written while a declaration cannot
    be read or two collide: the previous bindings stay in place.

    Raises:
        DeclarationsSyntaxError: The declarations file is not valid Python.
        BindingsFileError: The existing bindings file cannot be read.
        BindingsDerivationError: A declaration cannot be read, or two collide.
    """
    declarations = read_declarations_file(root)
    path = bindings_path(root)
    if not declarations.exists:
        # Only stale generated entries are this function's business here; a
        # hand-written bindings.json, readable or not, is left exactly as it is.
        try:
            base = read_bindings_document(path)
        except BindingsFileError:
            return None
        if base is None or not any(
            isinstance(entry, dict) and is_derived_binding(entry)
            for entry in base.get("resources", [])
        ):
            return None
    else:
        base = read_bindings_document(path)
    unreadable: list[str] = []
    resources: list[Declaration] = []
    declarations_file: str | None = None
    if declarations.exists:
        parsed = parse_declarations(declarations.content, declarations.relative_path)
        unreadable = parsed.diagnostics
        resources = parsed.resources
        declarations_file = declarations.relative_path
    derived = derive_bindings(resources, base)
    problems = [*unreadable, *derived.errors]
    if problems:
        raise BindingsDerivationError(problems)
    content = serialize_bindings(derived.document)
    changed = True
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            changed = f.read() != content
    if changed:
        write_bindings_file(path, content)
    return BindingsSync(
        path=path,
        declarations_file=declarations_file,
        declared=len(resources),
        derived=derived.derived,
        kept=derived.kept,
        changed=changed,
        warnings=derived.warnings,
    )
