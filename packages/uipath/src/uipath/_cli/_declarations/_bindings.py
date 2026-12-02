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
from dataclasses import dataclass, field
from typing import Any

from ._model import CONNECTION_KIND, SKILL_BUNDLE_KIND, Declaration, binding_identity
from ._parser import parse_declarations
from ._project import bindings_path, read_declarations_file

BINDINGS_FILE_VERSION = "2.0"
# ``metadata.BindingsVersion`` of a derived entry; Solutions needs at least 2.2 to offer an override.
_BINDINGS_ENTRY_VERSION = "2.2"
DERIVED_BINDING_SOURCE = "code"
"""``metadata.Source`` stamped on every derived entry."""
# ``folderPath`` of a binding whose declaration names no folder: the folder the project runs in.
_PROJECT_FOLDER = "."


class BindingsFileError(Exception):
    """The existing ``bindings.json`` cannot be read, so nothing is derived over it."""


@dataclass(frozen=True)
class DerivedBindings:
    """The bindings document derived from a set of declarations.

    Attributes:
        document: The ``bindings.json`` content.
        derived: Entries written from declarations.
        kept: Entries kept from the base document.
        diagnostics: Declarations that collide with an earlier one of the same kind and key.
    """

    document: dict[str, Any]
    derived: int
    kept: int
    diagnostics: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BindingsSync:
    """What regenerating a project's ``bindings.json`` did.

    Attributes:
        path: The bindings file.
        declarations_file: The declarations file, relative to the project root.
        declared: Declarations read.
        derived: Entries written from them.
        kept: Hand-written entries kept.
        changed: Whether the file's content changed.
        diagnostics: Declarations skipped (unreadable) or colliding, one line each.
    """

    path: str
    declarations_file: str
    declared: int
    derived: int
    kept: int
    changed: bool
    diagnostics: list[str] = field(default_factory=list)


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
    """One entry per declared kind and key, after the base entries the declarations leave in place."""
    derived: dict[str, dict[str, Any]] = {}
    declared_details: dict[str, tuple[str | None, str | None]] = {}
    diagnostics: list[str] = []
    for declaration in declarations:
        identity = declaration.identity
        details = (declaration.type, declaration.version)
        if identity in derived:
            if declared_details[identity] != details:
                what = "versions" if declaration.kind == SKILL_BUNDLE_KIND else "types"
                diagnostics.append(
                    f'{declaration.kind} "{declaration.key}" is declared more than once '
                    f"with different {what}; the first declaration is used."
                )
            continue
        derived[identity] = binding_entry(declaration)
        declared_details[identity] = details

    kept = [
        entry
        for entry in (base or {}).get("resources", [])
        if isinstance(entry, dict)
        and not is_derived_binding(entry)
        and binding_identity(str(entry.get("resource", "")), str(entry.get("key", "")))
        not in derived
    ]
    version = (base or {}).get("version")
    return DerivedBindings(
        document={
            "version": version if isinstance(version, str) else BINDINGS_FILE_VERSION,
            "resources": [*kept, *derived.values()],
        },
        derived=len(derived),
        kept=len(kept),
        diagnostics=diagnostics,
    )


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


def sync_bindings(root: str) -> BindingsSync | None:
    """Regenerates ``bindings.json`` from the project's declarations file.

    Returns ``None`` when the project has no declarations file, in which case
    the bindings file is left as it is.

    Raises:
        DeclarationsSyntaxError: The declarations file is not valid Python.
        BindingsFileError: The existing bindings file cannot be read.
    """
    declarations = read_declarations_file(root)
    if not declarations.exists:
        return None
    parsed = parse_declarations(declarations.content, declarations.relative_path)
    path = bindings_path(root)
    derived = derive_bindings(parsed.resources, read_bindings_document(path))
    content = serialize_bindings(derived.document)
    changed = True
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            changed = f.read() != content
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    return BindingsSync(
        path=path,
        declarations_file=declarations.relative_path,
        declared=len(parsed.resources),
        derived=derived.derived,
        kept=derived.kept,
        changed=changed,
        diagnostics=[*parsed.diagnostics, *derived.diagnostics],
    )
