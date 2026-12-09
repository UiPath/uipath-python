"""Adds and removes declarations in the text of ``uipath_resources.py``.

The file is edited as text so that everything else in it (comments, other
members, formatting) stays as the user wrote it: a declaration is one line
added after the last member of ``ProjectResources``, or one statement removed.
"""

import ast
import keyword
import re
from dataclasses import dataclass

from ._model import (
    CLASS_NAME,
    CONNECTION_KIND,
    SDK_HELPER_NAME,
    SDK_IMPORT_LINE,
    Declaration,
)
from ._parser import (
    ClassInfo,
    ParsedDeclaration,
    ParsedDeclarations,
    parse_declarations,
)

_DEFAULT_INDENT = "    "
_FALLBACK_IDENTIFIER = "resource"
_ENCODING_COOKIE = re.compile(r"^[ \t]*#.*coding[:=]")


class DeclarationsFileError(Exception):
    """The file cannot be edited as it is; the message says what to do."""


@dataclass(frozen=True)
class InsertResult:
    """What adding a declaration did.

    Attributes:
        source: The file's new text; the input unchanged when nothing was added.
        added: ``False`` when the same kind and key was already declared.
        attribute: The ``ProjectResources`` attribute the declaration was written to.
    """

    source: str
    added: bool
    attribute: str | None


@dataclass(frozen=True)
class RemoveResult:
    """What removing a declaration did.

    Attributes:
        source: The file's new text.
        attribute: The attribute the removed declaration was bound to, if any.
    """

    source: str
    attribute: str | None


def to_python_identifier(name: str, taken: frozenset[str] | set[str]) -> str:
    """A snake_case attribute name for ``name``, unique among ``taken`` and never a keyword.

    ``InvoiceThreshold`` becomes ``invoice_threshold``; a second ``Review``
    becomes ``review_2``; ``class`` becomes ``class_``; ``2FA`` becomes ``_2fa``.
    """
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    words = [word for word in re.split(r"[^A-Za-z0-9]+", spaced) if word]
    base = "_".join(word.lower() for word in words) or _FALLBACK_IDENTIFIER
    if base[0].isdigit():
        base = f"_{base}"
    if keyword.iskeyword(base):
        base = f"{base}_"
    candidate = base
    suffix = 2
    while candidate in taken or candidate == SDK_HELPER_NAME:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _quote(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def render_declaration(
    attribute: str, declaration: Declaration, indent: str = _DEFAULT_INDENT
) -> str:
    """The line that declares ``declaration`` as ``attribute`` of ``ProjectResources``."""
    if declaration.kind == CONNECTION_KIND:
        arguments = [
            f"id={_quote(declaration.id or '')}",
            f"connector={_quote(declaration.type or '')}",
        ]
        if declaration.name:
            arguments.append(f"name={_quote(declaration.name)}")
    else:
        arguments = [f"name={_quote(declaration.name)}"]
        if declaration.folder_path:
            arguments.append(f"folder_path={_quote(declaration.folder_path)}")
        if declaration.type:
            arguments.append(f"type={_quote(declaration.type)}")
        if declaration.version:
            arguments.append(f"version={_quote(declaration.version)}")
    return f"{indent}{attribute} = {SDK_HELPER_NAME}.{declaration.method}({', '.join(arguments)})"


def _identifier_source(declaration: Declaration) -> str:
    """What the attribute name is built from: the name, or a connection's connector when it has no label."""
    return declaration.name or declaration.type or declaration.kind


def _new_file(declaration: Declaration) -> InsertResult:
    attribute = to_python_identifier(_identifier_source(declaration), set())
    source = "\n".join(
        [
            SDK_IMPORT_LINE,
            "",
            "",
            f"class {CLASS_NAME}:",
            render_declaration(attribute, declaration),
            "",
        ]
    )
    return InsertResult(source=source, added=True, attribute=attribute)


def _import_insertion_index(source: str, lines: list[str]) -> int:
    """The line index the SDK import goes at: after the docstring and ``from __future__`` imports."""
    tree = ast.parse(source)
    at = 0
    for index, statement in enumerate(tree.body):
        is_docstring = (
            index == 0
            and isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        )
        is_future = (
            isinstance(statement, ast.ImportFrom) and statement.module == "__future__"
        )
        if not (is_docstring or is_future):
            break
        at = statement.end_lineno or statement.lineno
    if at == 0:
        if lines and lines[0].startswith("#!"):
            at = 1
        for index in range(at, min(2, len(lines))):
            if _ENCODING_COOKIE.match(lines[index]):
                at = index + 1
    return at


def _line_end(lines: list[str], index: int) -> str:
    return "\r" if 0 <= index < len(lines) and lines[index].endswith("\r") else ""


def _editable_class(parsed: ParsedDeclarations, file_name: str) -> ClassInfo:
    """The ``ProjectResources`` class a declaration can be added to, or why it cannot."""
    info = parsed.project_resources
    if info is None:
        raise DeclarationsFileError(
            f"{file_name} exists but has no `class {CLASS_NAME}:` at module level. "
            f"Add the declaration by hand, or move your declarations into that class."
        )
    if info.inline:
        raise DeclarationsFileError(
            f"{file_name}:{info.lineno}: the body of `class {CLASS_NAME}` starts on the "
            f"class header's line; put its members on their own indented lines, then run the command again."
        )
    return info


def _with_sdk_import(lines: list[str]) -> list[str]:
    """``lines`` with the SDK import added where Python allows it."""
    at = _import_insertion_index("\n".join(lines), lines)
    lines.insert(at, SDK_IMPORT_LINE + _line_end(lines, at - 1))
    return lines


def insert_declaration(
    source: str, declaration: Declaration, file_name: str
) -> InsertResult:
    """Adds ``declaration`` as an attribute of ``ProjectResources``, after its last member.

    A blank ``source`` becomes a new file. The SDK import is added when the
    file lacks it. A declaration of the same kind and key is left as it is.

    Raises:
        DeclarationsSyntaxError: The file is not valid Python.
        DeclarationsFileError: The file has content but no module-level
            ``class ProjectResources``, or the class body sits on the class line.
    """
    if not source.strip():
        return _new_file(declaration)

    parsed = parse_declarations(source, file_name)
    if parsed.find(declaration.kind, declaration.key) is not None:
        return InsertResult(source=source, added=False, attribute=None)

    info = _editable_class(parsed, file_name)
    if parsed.helper_rebound_at is not None:
        raise DeclarationsFileError(
            f"{file_name}:{parsed.helper_rebound_at}: the name `{SDK_HELPER_NAME}` is "
            f"bound to something other than the SDK helper, so a declaration added "
            f"here would call that instead; rename it, then run the command again."
        )
    attribute = to_python_identifier(_identifier_source(declaration), info.taken)
    lines = source.split("\n")
    body_start, body_end = info.body_lines
    line = render_declaration(attribute, declaration, info.indent) + _line_end(
        lines, body_end - 1
    )
    if info.only_placeholder:
        lines[body_start - 1 : body_end] = [line]
    else:
        lines.insert(body_end, line)
    if not parsed.imports_helper:
        lines = _with_sdk_import(lines)
    return InsertResult(source="\n".join(lines), added=True, attribute=attribute)


def remove_declaration(
    source: str, target: ParsedDeclaration, file_name: str
) -> RemoveResult:
    """Removes ``target``, a declaration read from ``source``: the whole statement that holds it.

    Raises:
        DeclarationsFileError: The declaration is nested in a larger
            expression or shares its line with another statement, so it is left
            for the user to remove.
    """
    if target.statement_lines is None:
        raise DeclarationsFileError(
            f"{file_name}:{target.lineno}: the {target.declaration.label} declaration "
            f"shares its line with other code or is part of a larger expression; "
            f"remove it by hand."
        )
    start, end = target.statement_lines
    lines = source.split("\n")
    first_line = lines[start - 1]
    del lines[start - 1 : end]
    if target.sole_in_block:
        # The block (the class body, an `if` suite) would be empty, which is not valid Python.
        indent = first_line[: len(first_line) - len(first_line.lstrip())]
        lines.insert(start - 1, f"{indent}pass" + _line_end(lines, start - 2))
    return RemoveResult(source="\n".join(lines), attribute=target.attribute)


__all__ = [
    "DeclarationsFileError",
    "InsertResult",
    "ParsedDeclarations",
    "RemoveResult",
    "insert_declaration",
    "remove_declaration",
    "render_declaration",
    "to_python_identifier",
]
