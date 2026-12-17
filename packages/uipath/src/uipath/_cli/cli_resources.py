"""``uipath resources``: the resources a coded project declares in ``uipath_resources.py``.

The file is the one place a project names the platform resources it uses
(see ``uipath.resources``), and ``bindings.json`` is derived from it, so the
bindings a package carries are exactly what the code declares. These commands
edit the file as text and never import it; they make no requests, so they work
offline. Looking a resource up in the tenant and adding it to a solution is the
``uip`` CLI's part (``uip codedagent resources``, ``uip function resources``),
which forwards to these commands.
"""

import json
import logging
from typing import Any

import click

from uipath.resources import ASSET_TYPES, BUCKET_TYPES, RESOURCE_KINDS

from ._telemetry import track_command
from ._utils._console import ConsoleLogger
from ._utils._context import CliContext

console = ConsoleLogger()
logger = logging.getLogger(__name__)

_KIND_CHOICES = list(RESOURCE_KINDS)
_PROJECT_PATH_HELP = (
    "Project folder, the one with pyproject.toml (default: current directory)"
)


def _project_path_option(f: Any) -> Any:
    return click.option("--project-path", help=_PROJECT_PATH_HELP)(f)


def _format_option(f: Any) -> Any:
    return click.option(
        "--format",
        "format",
        type=click.Choice(["json", "table"]),
        default=None,
        help="Output format (overrides the global --format)",
    )(f)


def _kind_option(help_text: str) -> Any:
    return click.option(
        "--kind",
        metavar="<kind>",
        help=f"{help_text}: one of {', '.join(_KIND_CHOICES)} (mcp_server and the other snake_case spellings work too)",
    )


def _wants_json() -> bool:
    """Whether the command runs with ``--format json``, on the command or on ``uipath`` itself."""
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return False
    if ctx.params.get("format") is not None:
        return ctx.params["format"] == "json"
    if isinstance(ctx.obj, CliContext):
        return ctx.obj.output_format == "json"
    return False


def _emit(data: Any) -> None:
    """Prints ``data`` as JSON when the CLI runs with ``--format json``."""
    click.echo(json.dumps(data, indent=2))


def _warn(message: str) -> None:
    """A warning, kept off stdout when stdout carries JSON."""
    if _wants_json():
        click.echo(f"Warning: {message}", err=True)
    else:
        console.warning(message)


def _row(declaration: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"kind": declaration.kind, "name": declaration.name}
    if declaration.id:
        row["id"] = declaration.id
    if declaration.folder_path:
        row["folderPath"] = declaration.folder_path
    if declaration.type:
        row["type"] = declaration.type
    if declaration.version:
        row["version"] = declaration.version
    return row


def _describe(declaration: Any) -> str:
    parts = [
        f"{declaration.kind} {click.style(declaration.name or declaration.id, fg='cyan')}"
    ]
    if declaration.id and declaration.name:
        parts.append(f"id {declaration.id}")
    if declaration.folder_path:
        parts.append(f"folder {declaration.folder_path}")
    if declaration.type:
        parts.append(f"type {declaration.type}")
    if declaration.version:
        parts.append(f"version {declaration.version}")
    return ", ".join(parts)


def _fail(message: str) -> None:
    if _wants_json():
        _emit({"error": message})
        click.get_current_context().exit(1)
    console.error(message)


def _resolve_root(project_path: str | None) -> str:
    from ._declarations._project import NotAProjectError, resolve_project_root

    try:
        return resolve_project_root(project_path)
    except NotAProjectError as error:
        _fail(str(error))
        raise AssertionError("unreachable") from error


def _checked_type(kind: str, type_: str | None) -> str | None:
    """``--type`` checked against the values the kind takes."""
    from ._declarations._model import TYPED_KINDS

    if type_ is None:
        return None
    if kind not in TYPED_KINDS:
        _fail(
            f"--type does not apply to a {kind}: only assets, buckets and processes "
            f"carry one (a connection takes --connector)."
        )
    if kind == "asset" and type_.lower() not in ASSET_TYPES:
        _fail(f'"{type_}" is not an asset type. Use one of: {", ".join(ASSET_TYPES)}.')
    if kind == "bucket" and type_.lower() not in BUCKET_TYPES:
        _fail(f'"{type_}" is not a bucket type. Use one of: {", ".join(BUCKET_TYPES)}.')
    return type_.lower() if kind in ("asset", "bucket") else type_


def _connection_from_options(
    name: str | None,
    connection_id: str | None,
    connector: str | None,
    other_options_given: bool,
) -> Any:
    from ._declarations._model import (
        CONNECTION_ID_PATTERN,
        CONNECTION_KIND,
        Declaration,
    )

    if not (connection_id or "").strip() or not (connector or "").strip():
        _fail(
            "A connection is declared by its id and connector key: pass --id and "
            "--connector (uip codedagent resources add looks them up by name)."
        )
    assert connection_id is not None
    if not CONNECTION_ID_PATTERN.match(connection_id):
        _fail(f'"{connection_id}" is not a connection id (a GUID).')
    if other_options_given:
        _fail("--folder-path, --type and --version do not apply to a connection.")
    return Declaration(
        kind=CONNECTION_KIND,
        name=name or "",
        folder_path="",
        type=connector,
        id=connection_id,
    )


def _declared_folder(kind: str, name: str, folder_path: str | None) -> str:
    """The folder a declaration gets; an entity never has one, as in `uip`."""
    from ._declarations._model import ENTITY_KIND, normalize_folder_path

    if kind == ENTITY_KIND and folder_path is not None:
        _warn(
            f"--folder-path is ignored for an entity: {name} is declared without a folder."
        )
        return ""
    return normalize_folder_path(folder_path) or ""


def _declaration_from_options(
    name: str | None,
    kind: str,
    folder_path: str | None,
    type_: str | None,
    connection_id: str | None,
    connector: str | None,
    version: str | None,
) -> Any:
    from ._declarations._model import CONNECTION_KIND, SKILL_BUNDLE_KIND, Declaration

    if kind == CONNECTION_KIND:
        return _connection_from_options(
            name,
            connection_id,
            connector,
            folder_path is not None or type_ is not None or version is not None,
        )
    if not name or not name.strip():
        _fail("Pass the resource name, as Orchestrator shows it.")
    if connection_id is not None or connector is not None:
        _fail("--id and --connector apply to a connection only.")
    if version is not None and kind != SKILL_BUNDLE_KIND:
        _fail("--version applies to a skill bundle only.")
    assert name is not None
    if version is not None and version.strip().lower() in ("", "latest"):
        version = None
    return Declaration(
        kind=kind,
        name=name,
        folder_path=_declared_folder(kind, name, folder_path),
        type=_checked_type(kind, type_),
        version=version,
    )


def _saved_field(field_name: str, value: str | None) -> str:
    """How the file's declaration reads for a field: ``with type text``, ``as latest``, ``without a type``."""
    if value:
        return f"with {field_name} {value}"
    if field_name == "version":
        return "as latest"
    return f"without a {field_name}"


def _check_saved_declaration(
    file: Any, declaration: Any, explicit: frozenset[str]
) -> None:
    """Fails when the file already has a declaration this one would clash with.

    The same resource declared with another type or version (``explicit`` names
    the options the user passed, so ``--version latest`` against a pin counts):
    the file is the source of truth, so its line is edited, not overwritten.
    A different resource with the same binding key (``asset(name="Review.Shared")``
    against ``asset(name="Review", folder_path="Shared")``): the SDK could not
    tell their overrides apart.
    """
    from ._declarations._parser import parse_declarations

    if not file.exists:
        return
    saved = parse_declarations(file.content, file.relative_path).find(
        declaration.kind, declaration.key
    )
    if saved is None:
        return
    from ._declarations._model import CONNECTION_KIND

    current = saved.declaration
    is_connection = declaration.kind == CONNECTION_KIND
    if current.identity_fields != declaration.identity_fields and not is_connection:
        _fail(
            f'{declaration.label} would share the binding key "{declaration.key}" with '
            f"{_describe(current)} at {file.relative_path}:{saved.lineno}, so the SDK "
            f"could not tell their overrides apart. Rename one of them."
        )
    for field_name in explicit:
        wanted = getattr(declaration, field_name)
        has = getattr(current, field_name)
        if has != wanted:
            label = (
                "connector" if is_connection and field_name == "type" else field_name
            )
            _fail(
                f"{declaration.label} is already declared in {file.relative_path}:"
                f"{saved.lineno} {_saved_field(label, has)}. Edit or remove that line to change the "
                f"{label}, then run the command again."
            )


def _resolved_kind(kind: str | None) -> str:
    from ._declarations._model import resolve_kind

    if kind is None:
        _fail(f"Pass --kind with one of: {', '.join(_KIND_CHOICES)}.")
    assert kind is not None
    resolved = resolve_kind(kind)
    if resolved is None:
        _fail(
            f'"{kind}" is not a resource kind. Use one of: {", ".join(_KIND_CHOICES)}.'
        )
    assert resolved is not None
    return resolved


def _sync_summary(sync: Any) -> str:
    """One line on what a regeneration did, for the console or the log."""
    state = "Updated" if sync.changed else "Unchanged"
    if sync.declarations_file is None:
        return (
            f"{state} {sync.path}: no uipath_resources.py in the project, so its "
            f"generated bindings were dropped; {sync.kept} hand-written kept."
        )
    return (
        f"{state} {sync.path} from {sync.declarations_file}: "
        f"{sync.derived} declared, {sync.kept} hand-written kept."
    )


def _report_sync(sync: Any, quiet: bool = False) -> None:
    for warning in sync.warnings:
        _warn(warning)
    if quiet:
        return
    console.success(
        _sync_summary(sync).replace(sync.path, click.style(sync.path, fg="cyan"), 1)
    )


@click.group()
def resources() -> None:
    """Declare the resources the project uses, in uipath_resources.py.

    \b
    The file is the one place a coded project names the platform resources it
    uses; bindings.json is derived from it by `uipath resources generate-bindings`,
    `uipath pack` and `uipath push`. These commands work offline and never
    import the file.

    \b
    Examples:
        uipath resources add InvoiceThreshold --kind asset --folder-path Finance/Shared --type integer
        uipath resources add InvoiceReview --kind queue
        uipath resources add "Finance Slack" --kind connection --id 3121165f-ce9b-4503-8c10-289ae6b21bd8 --connector uipath-slack
        uipath resources list
        uipath resources remove InvoiceReview
        uipath resources generate-bindings
    """  # noqa: D301


@resources.command(name="add")
@click.argument("name", required=False)
@_kind_option("Resource kind")
@click.option(
    "--folder-path",
    help="Folder the resource sits in. Omit it for a resource the solution creates. An entity takes none.",
)
@click.option(
    "--type",
    "type_",
    help=(
        "Asset value type (text, integer, bool, credential, secret, json), bucket "
        "provider (orchestrator, amazon, azure) or process kind."
    ),
)
@click.option("--id", "connection_id", help="A connection's id (a GUID)")
@click.option("--connector", help="A connection's connector key, e.g. uipath-slack")
@click.option(
    "--version",
    help="A skill bundle's pinned version; omit it or pass 'latest' to take the newest at run start.",
)
@click.option(
    "--skip-verify",
    is_flag=True,
    hidden=True,
    help="Accepted for parity with `uip <tool> resources add`; declarations here are never looked up.",
)
@_format_option
@_project_path_option
@track_command("resources add")
def add(
    name: str | None,
    kind: str | None,
    folder_path: str | None,
    type_: str | None,
    connection_id: str | None,
    connector: str | None,
    version: str | None,
    skip_verify: bool,
    format: str | None,
    project_path: str | None,
) -> None:
    """Declare a resource in uipath_resources.py.

    Creates the file, with the import and the ProjectResources class, when
    the project has none, and appends the declaration as a new attribute.
    A resource of the same kind and key that is already declared leaves the
    file unchanged. Nothing is looked up: the declaration is written as given.

    \b
    Examples:
        uipath resources add InvoiceThreshold --kind asset --folder-path Finance/Shared --type integer
        uipath resources add InvoiceReview --kind queue
        uipath resources add Invoices --kind bucket --type orchestrator
        uipath resources add "Finance Slack" --kind connection --id 3121165f-ce9b-4503-8c10-289ae6b21bd8 --connector uipath-slack
        uipath resources add finance --kind skillBundle --folder-path Shared/Skills --version 7
    """  # noqa: D301
    from ._declarations._editor import DeclarationsFileError, insert_declaration
    from ._declarations._parser import DeclarationsSyntaxError
    from ._declarations._project import (
        DeclarationsChangedError,
        DeclarationsLockedError,
        UnsafePathError,
        read_declarations_file,
        write_declarations_file,
    )

    root = _resolve_root(project_path)
    resolved_kind = _resolved_kind(kind)
    declaration = _declaration_from_options(
        name, resolved_kind, folder_path, type_, connection_id, connector, version
    )

    # A connection's connector is stored as the declaration's type.
    explicit = frozenset(
        name
        for name, value in (
            ("type", type_ if type_ is not None else connector),
            ("version", version),
        )
        if value is not None
    )
    try:
        file = read_declarations_file(root)
        _check_saved_declaration(file, declaration, explicit)
        result = insert_declaration(file.content, declaration, file.relative_path)
        if result.added:
            write_declarations_file(file, result.source)
    except (
        DeclarationsSyntaxError,
        DeclarationsFileError,
        DeclarationsChangedError,
        DeclarationsLockedError,
        UnsafePathError,
    ) as error:
        _fail(str(error))
        return
    _report_added(file, declaration, result)


def _report_added(file: Any, declaration: Any, result: Any) -> None:
    if _wants_json():
        _emit(
            {
                "added": result.added,
                **_row(declaration),
                **({"attribute": result.attribute} if result.attribute else {}),
                "file": file.relative_path,
            }
        )
        return
    if not result.added:
        console.info(
            f"{_describe(declaration)} is already declared in {file.relative_path}."
        )
        return
    verb = "Created" if not file.exists else "Updated"
    console.success(
        f"{verb} {click.style(file.relative_path, fg='cyan')}: "
        f"{click.style(result.attribute or '', fg='cyan')} = {_describe(declaration)}"
    )
    console.hint(
        f"Run {click.style('uipath resources generate-bindings', fg='cyan')} to regenerate "
        f"bindings.json now; pack and push do it for you."
    )


@resources.command(name="list")
@_kind_option("Only declarations of this kind")
@_format_option
@_project_path_option
@track_command("resources list")
def list_declarations(
    kind: str | None, format: str | None, project_path: str | None
) -> None:
    """List the resources declared in uipath_resources.py.

    A declaration the CLI cannot read (a value that is not a string literal)
    is reported as a warning with its line and left out.

    \b
    Examples:
        uipath resources list
        uipath resources list --kind asset
        uipath --format json resources list
    """  # noqa: D301
    from ._declarations._parser import DeclarationsSyntaxError, parse_declarations
    from ._declarations._project import DeclarationsLockedError, read_declarations_file

    root = _resolve_root(project_path)
    wanted = _resolved_kind(kind) if kind else None
    try:
        file = read_declarations_file(root)
    except DeclarationsLockedError as error:
        _fail(str(error))
        return
    rows: list[Any] = []
    if file.exists:
        try:
            parsed = parse_declarations(file.content, file.relative_path)
        except DeclarationsSyntaxError as error:
            _fail(str(error))
            return
        for diagnostic in parsed.diagnostics:
            _warn(diagnostic)
        rows = [
            parsed_declaration
            for parsed_declaration in parsed.declarations
            if wanted is None or parsed_declaration.declaration.kind == wanted
        ]

    if _wants_json():
        _emit(
            [
                {
                    **_row(row.declaration),
                    **({"attribute": row.attribute} if row.attribute else {}),
                }
                for row in rows
            ]
        )
        return
    if not file.exists:
        console.info(
            f"No {file.relative_path} in the project; "
            f"run {click.style('uipath resources add', fg='cyan')} to declare a resource."
        )
        return
    if not rows:
        console.info(
            f"No {wanted + ' ' if wanted else ''}declarations in {file.relative_path}."
        )
        return
    for row in rows:
        attribute = f"{row.attribute} = " if row.attribute else ""
        console.info(f"  {attribute}{_describe(row.declaration)}")


@resources.command(name="remove")
@click.argument("name", required=False)
@_kind_option("Resource kind; omit it when the name alone identifies the declaration")
@click.option(
    "--folder-path",
    help="The folder the declaration names; pass it when the same name is declared in several folders.",
)
@click.option("--id", "connection_id", help="A connection's id (a GUID)")
@_format_option
@_project_path_option
@track_command("resources remove")
def remove(
    name: str | None,
    kind: str | None,
    folder_path: str | None,
    connection_id: str | None,
    format: str | None,
    project_path: str | None,
) -> None:
    """Remove a declaration from uipath_resources.py.

    Finds the one declaration matching the name (exactly) and whatever else
    you pass: --kind, --folder-path, or --id for a connection. No match is an
    error, and so is more than one: the matches are listed so you can pass
    --folder-path or --kind to pick one. The statement is cut out as a whole.
    Code that still uses the attribute is left to you; the binding leaves
    bindings.json at the next `uipath resources generate-bindings`, pack or push.

    \b
    Examples:
        uipath resources remove InvoiceReview
        uipath resources remove InvoiceThreshold --kind asset --folder-path Finance/Shared
        uipath resources remove --kind connection --id 3121165f-ce9b-4503-8c10-289ae6b21bd8
    """  # noqa: D301
    from ._declarations._editor import DeclarationsFileError, remove_declaration
    from ._declarations._model import normalize_folder_path
    from ._declarations._parser import DeclarationsSyntaxError, parse_declarations
    from ._declarations._project import (
        DeclarationsChangedError,
        DeclarationsLockedError,
        UnsafePathError,
        read_declarations_file,
        write_declarations_file,
    )

    root = _resolve_root(project_path)
    wanted_kind = _resolved_kind(kind) if kind is not None else None
    if not (name or "").strip() and not (connection_id or "").strip():
        _fail("Pass the resource name as declared, or --id for a connection.")
    wanted_folder = (
        normalize_folder_path(folder_path) or "" if folder_path is not None else None
    )

    try:
        file = read_declarations_file(root)
        if not file.exists:
            _fail(f"No {file.relative_path} in the project; nothing to remove.")
        parsed = parse_declarations(file.content, file.relative_path)
    except (DeclarationsSyntaxError, DeclarationsLockedError) as error:
        _fail(str(error))
        return
    for diagnostic in parsed.diagnostics:
        _warn(diagnostic)

    asked = _describe_request(wanted_kind, name, connection_id, wanted_folder)
    target = _the_one_match(
        _matching_declarations(parsed, wanted_kind, name, connection_id, wanted_folder),
        asked,
        file.relative_path,
    )
    try:
        result = remove_declaration(file.content, target, file.relative_path)
        write_declarations_file(file, result.source)
    except (
        DeclarationsFileError,
        DeclarationsChangedError,
        DeclarationsLockedError,
        UnsafePathError,
    ) as error:
        _fail(str(error))
        return

    if _wants_json():
        _emit(
            {
                "removed": True,
                **_row(target.declaration),
                **({"attribute": result.attribute} if result.attribute else {}),
                "line": target.lineno,
                "file": file.relative_path,
            }
        )
        return
    attribute = f" ({result.attribute})" if result.attribute else ""
    console.success(
        f"Removed {_describe(target.declaration)}{attribute} from {file.relative_path}."
    )
    if result.attribute:
        console.hint(
            f"Code that still uses ProjectResources.{result.attribute} needs updating; "
            f"the binding leaves bindings.json at the next `uipath resources generate-bindings`, pack or push."
        )


def _matching_declarations(
    parsed: Any,
    kind: str | None,
    name: str | None,
    connection_id: str | None,
    folder: str | None,
) -> list[Any]:
    """The declarations that match every option given; an option left out matches anything."""
    return [
        candidate
        for candidate in parsed.declarations
        if (kind is None or candidate.declaration.kind == kind)
        and (not name or candidate.declaration.name == name)
        and (
            connection_id is None
            or (candidate.declaration.id or "").lower() == connection_id.lower()
        )
        and (folder is None or candidate.declaration.folder_path == folder)
    ]


def _describe_request(
    kind: str | None, name: str | None, connection_id: str | None, folder: str | None
) -> str:
    """What the user asked to remove, for the messages: ``asset "Review" in folder "Shared"``."""
    parts = [kind or "resource"]
    if name:
        parts.append(f'"{name}"')
    if connection_id:
        parts.append(f"with id {connection_id}")
    if folder:
        parts.append(f'in folder "{folder}"')
    elif folder == "":
        parts.append("without a folder")
    return " ".join(parts)


def _the_one_match(matches: list[Any], asked: str, file_name: str) -> Any:
    """The single matching declaration; none or several is an error that names them."""
    if not matches:
        _fail(
            f"No {asked} is declared in {file_name}. "
            f"Run `uipath resources list` to see the declarations."
        )
    if len(matches) > 1:
        listed = "; ".join(
            f"line {m.lineno}: {_describe(m.declaration)}" for m in matches
        )
        _fail(
            f"{asked} matches {len(matches)} declarations in {file_name}: {listed}. "
            f"Pass --kind, --folder-path or --id to pick one."
        )
    return matches[0]


@resources.command(name="generate-bindings")
@_format_option
@_project_path_option
@track_command("resources generate-bindings")
def generate_bindings(format: str | None, project_path: str | None) -> None:
    """Write bindings.json from the declarations in uipath_resources.py.

    One binding per declared resource, after the hand-written entries the
    declarations leave in place (an entry of the same kind and key is
    replaced). `uipath pack` and `uipath push` run this first, so the
    package carries exactly what the code declares.

    \b
    Examples:
        uipath resources generate-bindings
    """  # noqa: D301
    from ._declarations._bindings import (
        BindingsDerivationError,
        BindingsFileError,
        sync_bindings,
    )
    from ._declarations._model import DECLARATIONS_FILE_NAME
    from ._declarations._parser import DeclarationsSyntaxError
    from ._declarations._project import DeclarationsLockedError, UnsafePathError

    root = _resolve_root(project_path)
    try:
        sync = sync_bindings(root)
    except BindingsDerivationError as error:
        _fail(
            "bindings.json was not written; fix these declarations first:\n  "
            + "\n  ".join(error.problems)
        )
        return
    except (
        DeclarationsSyntaxError,
        BindingsFileError,
        DeclarationsLockedError,
        UnsafePathError,
    ) as error:
        _fail(str(error))
        return
    if sync is None or (sync.declarations_file is None and not sync.changed):
        _fail(
            f"No {DECLARATIONS_FILE_NAME} in the project; "
            f"run `uipath resources add` to declare a resource first."
        )
        return
    if _wants_json():
        _emit(
            {
                "file": sync.path,
                "declarationsFile": sync.declarations_file,
                "declared": sync.declared,
                "derived": sync.derived,
                "kept": sync.kept,
                "changed": sync.changed,
                "warnings": sync.warnings,
            }
        )
        return
    _report_sync(sync)


def regenerate_bindings(root: str, *, via_logger: bool = False) -> None:
    """Regenerates ``bindings.json`` before a pack, push, debug or eval.

    A project with neither ``uipath_resources.py`` nor ``bindings.json`` is left
    alone. A declaration that cannot be read, or two that collide, stop the
    command before anything is written: a package built on bindings that miss
    one would deploy wrong.

    Args:
        root: The project folder.
        via_logger: Report through ``logging`` instead of the console. Debug
            and eval call this inside their execution loop, where the console
            stream is not theirs to write to (on Windows, click refuses it).
            An error is then raised as a ``click.ClickException`` for the
            command's own handler to report.
    """
    from ._declarations._bindings import (
        BindingsDerivationError,
        BindingsFileError,
        sync_bindings,
    )
    from ._declarations._parser import DeclarationsSyntaxError
    from ._declarations._project import DeclarationsLockedError, UnsafePathError

    try:
        sync = sync_bindings(root)
    except BindingsDerivationError as error:
        message = (
            "bindings.json was not regenerated; fix these declarations in "
            "uipath_resources.py first:\n  " + "\n  ".join(error.problems)
        )
        if via_logger:
            raise click.ClickException(message) from error
        console.error(message)
    except (
        DeclarationsSyntaxError,
        BindingsFileError,
        DeclarationsLockedError,
        UnsafePathError,
    ) as error:
        if via_logger:
            raise click.ClickException(str(error)) from error
        console.error(str(error))
    if sync is None:
        return
    if not via_logger:
        _report_sync(sync, quiet=not sync.changed)
        return
    for warning in sync.warnings:
        logger.warning(warning)
    if sync.changed:
        logger.info(_sync_summary(sync))
