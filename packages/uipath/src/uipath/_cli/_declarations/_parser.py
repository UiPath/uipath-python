"""Reads ``uipath_resources.py`` with ``ast``, literal values only, never importing it.

Grammar, shared with the ``uip`` CLI's reader of the same file: every
``resource.<method>(...)`` call whose arguments are all keywords with string
literal values declares a resource. ``name`` is required; ``folder_path``,
``type`` and ``version`` are optional where the kind takes them (an entity
takes no folder: it is found by name across the tenant); a connection
takes ``id`` and ``connector`` instead, with an optional ``name``. A call that
breaks the rules (a positional argument, a variable, an f-string, an unknown
keyword) is reported with its line and skipped, so a declaration the CLI cannot
read never silently drops out of the bindings.
"""

import ast
from dataclasses import dataclass

from ._model import (
    CLASS_NAME,
    CONNECTION_ID_PATTERN,
    CONNECTION_KIND,
    ENTITY_KIND,
    KIND_METHODS,
    SDK_HELPER_NAME,
    SKILL_BUNDLE_KIND,
    TYPED_KINDS,
    Declaration,
    normalize_folder_path,
)

_COMMON_KEYWORDS = frozenset({"name", "folder_path"})
_CONNECTION_KEYWORDS = frozenset({"id", "connector", "name"})


class DeclarationsSyntaxError(Exception):
    """The declarations file is not valid Python."""

    def __init__(self, file_name: str, error: SyntaxError) -> None:
        line = f":{error.lineno}" if error.lineno else ""
        super().__init__(f"{file_name}{line}: {error.msg}")


@dataclass(frozen=True)
class ParsedDeclaration:
    """A declaration and where it sits in the file.

    Attributes:
        declaration: The resource declared.
        attribute: The ``ProjectResources`` attribute (or module variable) it
            is assigned to; ``None`` for a call that is not a plain assignment.
        lineno: The line of the ``resource.<method>(`` call.
        statement_lines: The first and last line of the statement that holds
            the call, when the call is the whole value of an assignment or an
            expression statement and no other statement shares those lines;
            ``None`` when it is nested in something else or shares a line
            (``a = resource.queue(...); b = ...``), so it cannot be cut out alone.
        sole_in_block: Whether that statement is the only one in its block (the
            class body, an ``if`` suite), which needs a ``pass`` once it is removed.
    """

    declaration: Declaration
    attribute: str | None
    lineno: int
    statement_lines: tuple[int, int] | None
    sole_in_block: bool = False


@dataclass(frozen=True)
class ClassInfo:
    """The module-level ``class ProjectResources`` in the file.

    Attributes:
        lineno: The line of the ``class`` statement.
        end_lineno: The last line of the class.
        body_lines: The first and last line of its body statements.
        indent: The indentation of its body.
        taken: Attribute, method and nested class names already bound in the body.
        only_placeholder: Whether the body is a lone ``pass`` or ``...``.
        inline: Whether the body sits on the ``class`` line itself
            (``class ProjectResources: a = ...``), where no line can be added.
    """

    lineno: int
    end_lineno: int
    body_lines: tuple[int, int]
    indent: str
    taken: frozenset[str]
    only_placeholder: bool
    inline: bool


@dataclass(frozen=True)
class ParsedDeclarations:
    """What a read of the file found.

    Attributes:
        declarations: The declarations read, in file order.
        diagnostics: One line per call that was skipped, with its line and why.
        project_resources: The ``ProjectResources`` class, when the file has one.
        imports_helper: Whether the file binds the SDK helper as ``resource``
            before the class, where its body calls it at import time.
        helper_rebound_at: The line where the module or the class binds the
            name ``resource`` to something else (``resource = "inventory"``),
            so a declaration added after it would call that instead; ``None``
            when the name is only the SDK import.
    """

    declarations: list[ParsedDeclaration]
    diagnostics: list[str]
    project_resources: ClassInfo | None
    imports_helper: bool
    helper_rebound_at: int | None = None

    @property
    def resources(self) -> list[Declaration]:
        """The declarations without their positions."""
        return [parsed.declaration for parsed in self.declarations]

    def find(self, kind: str, key: str) -> ParsedDeclaration | None:
        """The declaration of ``kind`` with binding key ``key``, if the file has one."""
        wanted = f"{kind.lower()}:{key}"
        for parsed in self.declarations:
            if parsed.declaration.identity == wanted:
                return parsed
        return None


def _declared_method(call: ast.Call) -> str | None:
    """The ``resource.<method>`` a call names, when it is one the factory has."""
    func = call.func
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == SDK_HELPER_NAME
        and func.attr in KIND_METHODS
    ):
        return func.attr
    return None


def _literal_keywords(call: ast.Call) -> dict[str, str] | str:
    """The call's keyword arguments as strings, or why they cannot be read."""
    if call.args:
        return "has a positional argument"
    values: dict[str, str] = {}
    for keyword in call.keywords:
        if keyword.arg is None:
            return "unpacks its arguments"
        if keyword.arg in values:
            return f"repeats the keyword {keyword.arg}"
        value = keyword.value
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            return f"has a non-literal {keyword.arg}"
        values[keyword.arg] = value.value
    return values


def _connection_declaration(values: dict[str, str]) -> Declaration | str:
    unknown = set(values) - _CONNECTION_KEYWORDS
    if unknown:
        return (
            f"has an argument a connection does not take: {', '.join(sorted(unknown))}"
        )
    connection_id = values.get("id")
    if connection_id is None:
        return "is missing an id"
    if not CONNECTION_ID_PATTERN.match(connection_id):
        return "has an id that is not a connection id (a GUID)"
    connector = values.get("connector")
    if connector is None:
        return "is missing a connector"
    if not connector.strip():
        return "has an empty connector"
    return Declaration(
        kind=CONNECTION_KIND,
        name=values.get("name", ""),
        folder_path="",
        type=connector,
        id=connection_id,
    )


def _allowed_keywords(kind: str) -> set[str]:
    allowed = set(_COMMON_KEYWORDS)
    if kind == ENTITY_KIND:
        # An entity is found by name across the tenant; it never names a folder.
        allowed.discard("folder_path")
    if kind in TYPED_KINDS:
        allowed.add("type")
    if kind == SKILL_BUNDLE_KIND:
        allowed.add("version")
    return allowed


def _resource_declaration(kind: str, values: dict[str, str]) -> Declaration | str:
    unknown = set(values) - _allowed_keywords(kind)
    if unknown:
        article = "an" if kind[0] in "aeiou" else "a"
        return f"has an argument {article} {kind} does not take: {', '.join(sorted(unknown))}"
    name = values.get("name")
    if name is None:
        return "is missing a name"
    if not name.strip():
        return "has an empty name"
    type_ = values.get("type")
    if type_ is not None and not type_.strip():
        return "has an empty type"
    version = values.get("version")
    if version is not None and version.strip().lower() in ("", "latest"):
        version = None
    return Declaration(
        kind=kind,
        name=name,
        folder_path=normalize_folder_path(values.get("folder_path")) or "",
        type=type_,
        version=version,
    )


def _to_declaration(method: str, values: dict[str, str]) -> Declaration | str:
    """The declaration a call makes, or why it is not one."""
    kind = KIND_METHODS[method]
    if kind == CONNECTION_KIND:
        return _connection_declaration(values)
    return _resource_declaration(kind, values)


def _bound_name(statement: ast.stmt) -> str | None:
    """The single name an assignment binds, when it binds exactly one."""
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target = statement.targets[0]
        return target.id if isinstance(target, ast.Name) else None
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return statement.target.id
    return None


def _names_in_target(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        return set().union(*(_names_in_target(item) for item in target.elts))
    if isinstance(target, ast.Starred):
        return _names_in_target(target.value)
    return set()


def _bound_names(statement: ast.stmt) -> set[str]:
    """Every name a statement binds in its scope: assignment targets (chained, unpacked), a def, a class, an import, and whatever a nested suite (``if``, ``try``, ``with``, a loop) binds."""
    if isinstance(statement, ast.Assign):
        return set().union(*(_names_in_target(target) for target in statement.targets))
    if isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
        return _names_in_target(statement.target)
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {statement.name}
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return {
            alias.asname or alias.name.split(".")[0]
            for alias in statement.names
            if alias.name != "*"
        }
    bound: set[str] = set()
    if isinstance(statement, (ast.For, ast.AsyncFor)):
        bound |= _names_in_target(statement.target)
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        for item in statement.items:
            if item.optional_vars is not None:
                bound |= _names_in_target(item.optional_vars)
    for _, field in ast.iter_fields(statement):
        if isinstance(field, list):
            for item in field:
                if isinstance(item, ast.stmt):
                    bound |= _bound_names(item)
                elif isinstance(item, ast.ExceptHandler):
                    if item.name:
                        bound.add(item.name)
                    bound |= set().union(*(_bound_names(s) for s in item.body))
                elif isinstance(item, ast.match_case):
                    bound |= _pattern_captures(item.pattern)
                    bound |= set().union(*(_bound_names(s) for s in item.body))
    return bound


def _pattern_captures(pattern: ast.pattern) -> set[str]:
    """The names a ``match`` case pattern binds: ``case Point(x=x)``, ``case [first, *rest]``, ``case {**extra}``, ``case _ as whole``."""
    captures: set[str] = set()
    for node in ast.walk(pattern):
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            captures.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            captures.add(node.rest)
    return captures


def _statement_value(statement: ast.stmt) -> ast.expr | None:
    if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.Expr)):
        return statement.value
    return None


def _statement_lists(tree: ast.Module) -> list[tuple[ast.AST, list[ast.stmt]]]:
    """Every list of statements in the module (a body, an ``else``, a ``finally``), with the node that holds it."""
    lists: list[tuple[ast.AST, list[ast.stmt]]] = []
    for node in ast.walk(tree):
        for _, field in ast.iter_fields(node):
            if (
                isinstance(field, list)
                and field
                and all(isinstance(item, ast.stmt) for item in field)
            ):
                lists.append((node, field))
    return lists


def _owns_its_lines(body: list[ast.stmt], index: int, lines: list[str]) -> bool:
    """Whether ``body[index]`` can be cut out by whole lines: nothing but indentation precedes it on its first line (no sibling, no ``):`` of a header, no ``finally:``) and no sibling starts on its last line."""
    node = body[index]
    start, end = node.lineno, node.end_lineno or node.lineno
    if lines[start - 1][: node.col_offset].strip():
        return False
    if index + 1 < len(body) and body[index + 1].lineno <= end:
        return False
    return True


def _imports_helper(tree: ast.Module, before_line: int | None) -> bool:
    """Whether the module binds the SDK helper as ``resource`` before ``before_line`` (the class, which calls it at import time); ``resource as r`` does not count."""
    from ._model import SDK_MODULE

    for statement in tree.body:
        if (
            before_line is not None
            and (statement.end_lineno or statement.lineno) >= before_line
        ):
            continue
        if not isinstance(statement, ast.ImportFrom) or statement.level != 0:
            continue
        if statement.module != SDK_MODULE:
            continue
        for alias in statement.names:
            if alias.name == "*":
                return True
            if alias.name == SDK_HELPER_NAME and alias.asname in (
                None,
                SDK_HELPER_NAME,
            ):
                return True
    return False


def _helper_aliases(tree: ast.Module) -> tuple[set[str], set[str]]:
    """How the module can reach the SDK helper other than as ``resource``.

    Returns the names bound to the helper itself (``from uipath.resources import
    resource as r``) and the names bound to its module (``import uipath.resources
    as m``, ``from uipath import resources``, the ``uipath`` of a plain
    ``import uipath.resources``), through which ``<module>.resource`` is the helper.
    """
    from ._model import SDK_MODULE

    helper_names: set[str] = set()
    module_names: set[str] = set()
    parent, _, leaf = SDK_MODULE.rpartition(".")
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom) and statement.level == 0:
            if statement.module == SDK_MODULE:
                for alias in statement.names:
                    if alias.name == SDK_HELPER_NAME and alias.asname not in (
                        None,
                        SDK_HELPER_NAME,
                    ):
                        helper_names.add(alias.asname)  # type: ignore[arg-type]
            elif statement.module == parent:
                for alias in statement.names:
                    if alias.name == leaf:
                        module_names.add(alias.asname or alias.name)
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name == SDK_MODULE:
                    module_names.add(alias.asname or parent)
    return helper_names, module_names


def _dotted(node: ast.expr) -> str | None:
    """``a.b.c`` for an attribute chain of names, else None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return None if base is None else f"{base}.{node.attr}"
    return None


def _call_through_alias(
    call: ast.Call, helper_names: set[str], module_names: set[str]
) -> str | None:
    """The receiver of a ``<something>.<method>(...)`` call that reaches the SDK helper under another name, or None."""
    from ._model import SDK_MODULE

    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr not in KIND_METHODS:
        return None
    receiver = _dotted(func.value)
    if receiver is None or receiver == SDK_HELPER_NAME:
        return None
    if receiver in helper_names:
        return receiver
    if receiver.endswith(f".{SDK_HELPER_NAME}"):
        module = receiver[: -len(SDK_HELPER_NAME) - 1]
        if module in module_names or module == SDK_MODULE:
            return receiver
    return None


def _helper_rebound_at(tree: ast.Module) -> int | None:
    """The first line where ``resource`` is bound to something other than the SDK import, at module level or in ``ProjectResources``."""
    candidates: list[ast.stmt] = list(tree.body)
    for statement in tree.body:
        if isinstance(statement, ast.ClassDef) and statement.name == CLASS_NAME:
            candidates.extend(statement.body)
    for statement in candidates:
        if isinstance(statement, ast.ImportFrom):
            continue
        if SDK_HELPER_NAME in _bound_names(statement):
            return statement.lineno
    return None


def _class_info(tree: ast.Module, lines: list[str]) -> ClassInfo | None:
    for statement in tree.body:
        if isinstance(statement, ast.ClassDef) and statement.name == CLASS_NAME:
            first, last = statement.body[0], statement.body[-1]
            before_first = lines[first.lineno - 1][: first.col_offset]
            taken: set[str] = set()
            for member in statement.body:
                taken |= _bound_names(member)
            only_placeholder = len(statement.body) == 1 and (
                isinstance(first, ast.Pass)
                or (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and first.value.value is Ellipsis
                )
            )
            return ClassInfo(
                lineno=statement.lineno,
                end_lineno=statement.end_lineno or statement.lineno,
                body_lines=(first.lineno, last.end_lineno or last.lineno),
                indent=before_first,
                taken=frozenset(taken),
                only_placeholder=only_placeholder,
                # Code before the first body statement on its line is the
                # class header's end, whether the header is one line or several.
                inline=bool(before_first.strip()),
            )
    return None


_StatementFacts = tuple[str | None, tuple[int, int] | None, bool]


def _statement_facts(tree: ast.Module, lines: list[str]) -> dict[int, _StatementFacts]:
    """For each declaring call that is a statement's whole value, keyed by the call node: the name it binds, its removable line span, and whether it is alone in its block."""
    facts: dict[int, _StatementFacts] = {}
    for _, body in _statement_lists(tree):
        for index, node in enumerate(body):
            value = _statement_value(node)
            if not (isinstance(value, ast.Call) and _declared_method(value)):
                continue
            span = (node.lineno, node.end_lineno or node.lineno)
            facts[id(value)] = (
                _bound_name(node),
                span if _owns_its_lines(body, index, lines) else None,
                len(body) == 1,
            )
    return facts


def _read_call(call: ast.Call, method: str) -> Declaration | str:
    """The declaration a ``resource.<method>(...)`` call makes, or why it is skipped."""
    values = _literal_keywords(call)
    if isinstance(values, str):
        return values
    return _to_declaration(method, values)


def parse_declarations(source: str, file_name: str) -> ParsedDeclarations:
    """Reads the declarations in ``source``, the text of ``file_name``.

    Raises:
        DeclarationsSyntaxError: The file is not valid Python.
    """
    try:
        tree = ast.parse(source, filename=file_name)
    except SyntaxError as error:
        raise DeclarationsSyntaxError(file_name, error) from error

    lines = source.split("\n")
    facts = _statement_facts(tree, lines)
    helper_names, module_names = _helper_aliases(tree)
    declarations: list[ParsedDeclaration] = []
    diagnostics: list[str] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        aliased = _call_through_alias(call, helper_names, module_names)
        if aliased is not None:
            diagnostics.append(
                f"{file_name}:{call.lineno}: {aliased}.{call.func.attr}() reaches the SDK "  # type: ignore[attr-defined]
                f"helper under another name; declarations are read only as "
                f"{SDK_HELPER_NAME}.<kind>(...); skipped"
            )
            continue
        method = _declared_method(call)
        if method is None:
            continue
        result = _read_call(call, method)
        if isinstance(result, str):
            diagnostics.append(
                f"{file_name}:{call.lineno}: resource.{method}() {result}; skipped"
            )
            continue
        attribute, statement_lines, sole = facts.get(id(call), (None, None, False))
        declarations.append(
            ParsedDeclaration(
                declaration=result,
                attribute=attribute,
                lineno=call.lineno,
                statement_lines=statement_lines,
                sole_in_block=sole,
            )
        )

    declarations.sort(key=lambda parsed: parsed.lineno)
    project_resources = _class_info(tree, lines) if tree.body else None
    return ParsedDeclarations(
        declarations=declarations,
        diagnostics=diagnostics,
        project_resources=project_resources,
        imports_helper=_imports_helper(
            tree, project_resources.lineno if project_resources else None
        ),
        helper_rebound_at=_helper_rebound_at(tree),
    )
