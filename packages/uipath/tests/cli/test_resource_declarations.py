"""Tests for reading, editing and deriving bindings from ``uipath_resources.py``."""

import errno
import json
import os
import stat
import tempfile
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import DEFAULT, Mock

import pytest

from uipath._cli._declarations import _project
from uipath._cli._declarations._bindings import (
    BindingsDerivationError,
    BindingsFileError,
    binding_entry,
    derive_bindings,
    sync_bindings,
)
from uipath._cli._declarations._editor import (
    DeclarationsFileError,
    insert_declaration,
    remove_declaration,
    render_declaration,
    to_python_identifier,
)
from uipath._cli._declarations._model import Declaration, resolve_kind
from uipath._cli._declarations._parser import (
    DeclarationsSyntaxError,
    parse_declarations,
)
from uipath._cli._declarations._project import (
    DeclarationsChangedError,
    DeclarationsFile,
    DeclarationsLockedError,
    UnsafePathError,
    _exclusive_lock,
    read_declarations_file,
    write_declarations_file,
)

FILE = "uipath_resources.py"
CONNECTION_ID = "3121165f-ce9b-4503-8c10-289ae6b21bd8"


def src(body: str) -> str:
    return textwrap.dedent(body).lstrip("\n")


class TestParse:
    def test_reads_every_kind_with_its_arguments(self) -> None:
        source = src(
            f'''
            """The project's resources."""
            from uipath.resources import resource


            class ProjectResources:
                threshold = resource.asset(name="InvoiceThreshold", folder_path="Finance/Shared", type="integer")
                review = resource.queue(name="Review")  # the project's own folder
                files = resource.bucket(name='Invoices', folder_path='.', type='orchestrator')
                runner = resource.process(name="Runner", folder_path="solution_folder", type="agent")
                docs = resource.mcp_server(name="Docs", folder_path="Shared")
                invoices = resource.entity(name="Invoices")
                slack = resource.connection(id="{CONNECTION_ID}", connector="uipath-slack", name="Finance Slack")
                skills = resource.skill_bundle(name="finance", folder_path="Shared/Skills", version="7")
                latest = resource.skill_bundle(name="ops", version="latest")
            '''
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.diagnostics == []
        assert parsed.imports_helper
        assert [p.attribute for p in parsed.declarations] == [
            "threshold",
            "review",
            "files",
            "runner",
            "docs",
            "invoices",
            "slack",
            "skills",
            "latest",
        ]
        assert parsed.resources == [
            Declaration(
                kind="asset",
                name="InvoiceThreshold",
                folder_path="Finance/Shared",
                type="integer",
            ),
            Declaration(kind="queue", name="Review"),
            Declaration(kind="bucket", name="Invoices", type="orchestrator"),
            Declaration(kind="process", name="Runner", type="agent"),
            Declaration(kind="mcpServer", name="Docs", folder_path="Shared"),
            Declaration(kind="entity", name="Invoices"),
            Declaration(
                kind="connection",
                name="Finance Slack",
                type="uipath-slack",
                id=CONNECTION_ID,
            ),
            Declaration(
                kind="skillBundle",
                name="finance",
                folder_path="Shared/Skills",
                version="7",
            ),
            Declaration(kind="skillBundle", name="ops"),
        ]
        assert [d.key for d in parsed.resources][:2] == [
            "InvoiceThreshold.Finance/Shared",
            "Review",
        ]
        assert parsed.resources[6].key == CONNECTION_ID

    @pytest.mark.parametrize(
        ("call", "reason"),
        [
            ("resource.asset(name=ASSET_NAME)", "has a non-literal name"),
            ('resource.queue("Review")', "has a positional argument"),
            ('resource.queue(name=f"{x}")', "has a non-literal name"),
            ("resource.queue(**kwargs)", "unpacks its arguments"),
            ('resource.queue(folder_path="Shared")', "is missing a name"),
            ('resource.queue(name="")', "has an empty name"),
            (
                'resource.queue(name="Q", type="text")',
                "has an argument a queue does not take: type",
            ),
            (
                'resource.bucket(name="B", region="eu")',
                "has an argument a bucket does not take: region",
            ),
            ('resource.connection(connector="x")', "is missing an id"),
            (
                'resource.connection(id="nope", connector="x")',
                "has an id that is not a connection id (a GUID)",
            ),
            (f'resource.connection(id="{CONNECTION_ID}")', "is missing a connector"),
            (
                f'resource.connection(id="{CONNECTION_ID}", connector=" ")',
                "has an empty connector",
            ),
            (
                f'resource.connection(id="{CONNECTION_ID}", connector="x", folder_path="F")',
                "has an argument a connection does not take: folder_path",
            ),
        ],
    )
    def test_a_call_that_breaks_the_rules_is_a_diagnostic_with_its_line(
        self, call: str, reason: str
    ) -> None:
        source = src(
            f"""
            from uipath.resources import resource


            class ProjectResources:
                good = resource.queue(name="Good")
                bad = {call}
            """
        )
        parsed = parse_declarations(source, FILE)
        assert [d.name for d in parsed.resources] == ["Good"]
        assert len(parsed.diagnostics) == 1
        assert parsed.diagnostics[0].startswith(f"{FILE}:6: resource.")
        assert parsed.diagnostics[0].endswith(f"{reason}; skipped")

    def test_calls_in_comments_and_strings_are_not_declarations(self) -> None:
        source = src(
            """
            from uipath.resources import resource

            # old = resource.queue(name="Old")
            DOC = 'resource.queue(name="InString")'


            class ProjectResources:
                review = resource.queue(name="Review")
            """
        )
        assert [d.name for d in parse_declarations(source, FILE).resources] == [
            "Review"
        ]

    def test_a_call_nested_in_an_expression_is_read_but_not_a_statement(self) -> None:
        source = src(
            """
            from uipath.resources import resource


            class ProjectResources:
                queues = [resource.queue(name="Nested")]
            """
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.resources == [Declaration(kind="queue", name="Nested")]
        assert parsed.declarations[0].attribute is None
        assert parsed.declarations[0].statement_lines is None

    def test_an_aliased_helper_is_not_the_import(self) -> None:
        source = "from uipath.resources import resource as r\n\n\nclass ProjectResources:\n    pass\n"
        parsed = parse_declarations(source, FILE)
        assert not parsed.imports_helper
        assert parsed.project_resources is not None
        assert parsed.project_resources.only_placeholder

    def test_a_syntax_error_names_the_line(self) -> None:
        with pytest.raises(DeclarationsSyntaxError, match=rf"{FILE}:2: "):
            parse_declarations(
                'class ProjectResources:\n    x = resource.queue(name="A"\n', FILE
            )

    def test_find_matches_kind_and_key_without_case_on_the_kind(self) -> None:
        source = src(
            """
            from uipath.resources import resource


            class ProjectResources:
                a = resource.asset(name="A", folder_path="Shared")
            """
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.find("Asset", "A.Shared") is not None
        assert parsed.find("asset", "A") is None

    def test_a_declaration_sharing_its_line_is_read_but_not_removable(self) -> None:
        source = src(
            """
            from uipath.resources import resource


            class ProjectResources:
                a = resource.queue(name="A"); b = resource.queue(name="B")
                c = resource.queue(name="C")
            """
        )
        parsed = parse_declarations(source, FILE)
        assert [p.attribute for p in parsed.declarations] == ["a", "b", "c"]
        assert [p.statement_lines for p in parsed.declarations] == [None, None, (6, 6)]

    def test_an_inline_class_body_is_read_but_flagged(self) -> None:
        parsed = parse_declarations(
            'class ProjectResources: a = resource.queue(name="A")\n', FILE
        )
        assert parsed.resources == [Declaration(kind="queue", name="A")]
        assert parsed.project_resources is not None
        assert parsed.project_resources.inline
        assert parsed.declarations[0].statement_lines is None

    def test_every_bound_name_in_the_class_is_taken(self) -> None:
        source = src(
            """
            class ProjectResources:
                review = alias = 42
                first, second = 1, 2
                total: int = 0
                def helper(self): ...
            """
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.project_resources is not None
        assert parsed.project_resources.taken == {
            "review",
            "alias",
            "first",
            "second",
            "total",
            "helper",
        }

    def test_a_multi_line_header_with_an_inline_body_is_flagged(self) -> None:
        source = (
            'class ProjectResources(\n    object\n): a = resource.queue(name="A")\n'
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.project_resources is not None
        assert parsed.project_resources.inline

    def test_sole_statement_in_a_block_is_marked(self) -> None:
        source = src(
            """
            import os
            from uipath.resources import resource


            class ProjectResources:
                a = resource.queue(name="A")
                if os.name == "nt":
                    b = resource.queue(name="B")
            """
        )
        parsed = parse_declarations(source, FILE)
        assert [(p.attribute, p.sole_in_block) for p in parsed.declarations] == [
            ("a", False),
            ("b", True),
        ]

    def test_a_repeated_keyword_is_unreadable(self) -> None:
        source = 'from uipath.resources import resource\n\n\nclass ProjectResources:\n    q = resource.queue(name="First", name="Second")\n'
        parsed = parse_declarations(source, FILE)
        assert parsed.resources == []
        assert parsed.diagnostics == [
            f"{FILE}:5: resource.queue() repeats the keyword name; skipped"
        ]

    @pytest.mark.parametrize(
        ("source", "receiver"),
        [
            (
                'from uipath.resources import resource as r\n\n\nclass ProjectResources:\n    q = r.queue(name="Review")\n',
                "r",
            ),
            (
                'from uipath import resources\n\n\nclass ProjectResources:\n    q = resources.resource.queue(name="Review")\n',
                "resources.resource",
            ),
            (
                'import uipath.resources as m\n\n\nclass ProjectResources:\n    q = m.resource.queue(name="Review")\n',
                "m.resource",
            ),
            (
                'import uipath.resources\n\n\nclass ProjectResources:\n    q = uipath.resources.resource.queue(name="Review")\n',
                "uipath.resources.resource",
            ),
        ],
        ids=["as-alias", "from-package", "module-alias", "full-path"],
    )
    def test_a_call_that_reaches_the_helper_under_another_name_is_a_diagnostic(
        self, source: str, receiver: str
    ) -> None:
        parsed = parse_declarations(source, FILE)
        assert parsed.resources == []
        assert parsed.diagnostics == [
            f"{FILE}:5: {receiver}.queue() reaches the SDK helper under another name; declarations are read only as resource.<kind>(...); skipped"
        ]

    def test_an_import_used_only_for_annotations_is_fine(self) -> None:
        source = (
            "import uipath.resources\nfrom uipath.resources import resource\n\n\n"
            'class ProjectResources:\n    q: uipath.resources.ResourceHandle = resource.queue(name="Review")\n'
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.diagnostics == []
        assert [d.name for d in parsed.resources] == ["Review"]
        assert parsed.imports_helper

    def test_an_unrelated_object_with_a_queue_method_is_not_a_declaration(self) -> None:
        source = 'from uipath.resources import resource\nimport boto3\n\n\nclass ProjectResources:\n    q = boto3.queue(name="Other")\n    r = resource.queue(name="Review")\n'
        parsed = parse_declarations(source, FILE)
        assert parsed.diagnostics == []
        assert [d.name for d in parsed.resources] == ["Review"]

    def test_an_import_below_the_class_does_not_count(self) -> None:
        source = "class ProjectResources:\n    pass\n\n\nfrom uipath.resources import resource\n"
        parsed = parse_declarations(source, FILE)
        assert not parsed.imports_helper
        result = insert_declaration(
            source, Declaration(kind="queue", name="Review"), FILE
        )
        assert result.source.startswith(
            "from uipath.resources import resource\nclass ProjectResources:\n"
        )
        compile(result.source, FILE, "exec")

    def test_names_bound_by_imports_and_nested_suites_are_taken(self) -> None:
        source = src(
            """
            import os


            class ProjectResources:
                from math import pi as review
                import json as review_2
                if os.name == "nt":
                    invoices = 1
                else:
                    for item, other in []:
                        pass
                try:
                    attempt = 1
                except ValueError as failure:
                    pass
                with open("x") as handle:
                    pass
            """
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.project_resources is not None
        assert parsed.project_resources.taken == {
            "review",
            "review_2",
            "invoices",
            "item",
            "other",
            "attempt",
            "failure",
            "handle",
        }

    def test_names_bound_in_match_cases_are_taken(self) -> None:
        source = src(
            """
            import os


            class ProjectResources:
                match os.name:
                    case "nt":
                        review = 42
                    case [first, *rest]:
                        pass
                    case {"k": value, **extra}:
                        pass
                    case str() as whole:
                        pass
            """
        )
        parsed = parse_declarations(source, FILE)
        assert parsed.project_resources is not None
        assert parsed.project_resources.taken == {
            "review",
            "first",
            "rest",
            "value",
            "extra",
            "whole",
        }

    @pytest.mark.parametrize(
        "source",
        [
            'from uipath.resources import resource\n\n\nclass ProjectResources(\n    object\n): review = resource.queue(name="Review")\n',
            'from uipath.resources import resource\n\n\nclass ProjectResources:\n    try:\n        pass\n    finally: review = resource.queue(name="Review")\n',
        ],
        ids=["header-closing-line", "inline-finally"],
    )
    def test_a_declaration_after_code_on_its_line_is_not_removable(
        self, source: str
    ) -> None:
        parsed = parse_declarations(source, FILE)
        assert [p.declaration.name for p in parsed.declarations] == ["Review"]
        assert parsed.declarations[0].statement_lines is None


class TestResolveKind:
    @pytest.mark.parametrize(
        ("value", "kind"),
        [
            ("asset", "asset"),
            ("mcpServer", "mcpServer"),
            ("mcp_server", "mcpServer"),
            ("MCPSERVER", "mcpServer"),
            ("skill-bundle", "skillBundle"),
            ("widget", None),
        ],
    )
    def test_accepts_binding_kinds_and_method_names(
        self, value: str, kind: str | None
    ) -> None:
        assert resolve_kind(value) == kind


class TestIdentifier:
    @pytest.mark.parametrize(
        ("name", "taken", "expected"),
        [
            ("InvoiceThreshold", set(), "invoice_threshold"),
            ("Finance Slack", set(), "finance_slack"),
            ("my-queue.v2", set(), "my_queue_v2"),
            ("2FA", set(), "_2_fa"),
            ("class", set(), "class_"),
            ("resource", set(), "resource_2"),
            ("Review", {"review"}, "review_2"),
            ("Review", {"review", "review_2"}, "review_3"),
            ("***", set(), "resource_2"),
        ],
    )
    def test_snake_case_unique_and_never_a_keyword(
        self, name: str, taken: set[str], expected: str
    ) -> None:
        assert to_python_identifier(name, taken) == expected


class TestInsert:
    def test_a_blank_file_becomes_a_new_file(self) -> None:
        result = insert_declaration(
            "",
            Declaration(
                kind="asset",
                name="InvoiceThreshold",
                folder_path="Finance/Shared",
                type="integer",
            ),
            FILE,
        )
        assert result.added
        assert result.attribute == "invoice_threshold"
        assert result.source == src(
            """
            from uipath.resources import resource


            class ProjectResources:
                invoice_threshold = resource.asset(name="InvoiceThreshold", folder_path="Finance/Shared", type="integer")
            """
        )

    def test_appends_after_the_last_member_with_the_class_indent(self) -> None:
        source = src(
            """
            from uipath.resources import resource


            class ProjectResources:
              review = resource.queue(name="Review")

              def helper(self):
                  return 1
            """
        )
        result = insert_declaration(
            source, Declaration(kind="queue", name="Review 2"), FILE
        )
        assert result.added
        assert result.attribute == "review_2"
        assert result.source.endswith(
            '      return 1\n  review_2 = resource.queue(name="Review 2")\n'
        )

    def test_the_same_kind_and_key_is_not_added_twice(self) -> None:
        source = insert_declaration(
            "", Declaration(kind="queue", name="Review"), FILE
        ).source
        again = insert_declaration(
            source, Declaration(kind="queue", name="Review"), FILE
        )
        assert not again.added
        assert again.source == source
        # Same name in another folder, or another kind with the same name, is another resource.
        assert insert_declaration(
            source, Declaration(kind="queue", name="Review", folder_path="Shared"), FILE
        ).added
        assert insert_declaration(
            source, Declaration(kind="asset", name="Review"), FILE
        ).added

    def test_replaces_a_placeholder_body_and_adds_the_import_after_docstring_and_future(
        self,
    ) -> None:
        source = '"""Resources."""\nfrom __future__ import annotations\n\n\nclass ProjectResources:\n    ...\n'
        result = insert_declaration(
            source, Declaration(kind="queue", name="Review"), FILE
        )
        assert result.source == (
            '"""Resources."""\nfrom __future__ import annotations\n'
            "from uipath.resources import resource\n\n\n"
            'class ProjectResources:\n    review = resource.queue(name="Review")\n'
        )

    def test_the_import_goes_after_a_shebang_and_encoding_cookie(self) -> None:
        source = "#!/usr/bin/env python\n# -*- coding: utf-8 -*-\n\n\nclass ProjectResources:\n    pass\n"
        result = insert_declaration(
            source, Declaration(kind="queue", name="Review"), FILE
        )
        assert result.source.startswith(
            "#!/usr/bin/env python\n# -*- coding: utf-8 -*-\nfrom uipath.resources import resource\n"
        )

    def test_keeps_crlf_line_endings(self) -> None:
        source = 'from uipath.resources import resource\r\n\r\n\r\nclass ProjectResources:\r\n    a = resource.queue(name="A")\r\n'
        result = insert_declaration(source, Declaration(kind="queue", name="B"), FILE)
        assert result.source == source + '    b = resource.queue(name="B")\r\n'

    def test_a_file_without_the_class_is_refused(self) -> None:
        with pytest.raises(DeclarationsFileError, match="no `class ProjectResources:`"):
            insert_declaration(
                "x = 1\n", Declaration(kind="queue", name="Review"), FILE
            )

    def test_an_inline_class_body_is_refused(self) -> None:
        source = 'from uipath.resources import resource\n\n\nclass ProjectResources: a = resource.queue(name="A")\n'
        with pytest.raises(
            DeclarationsFileError, match=rf"{FILE}:4: .*own indented lines"
        ):
            insert_declaration(source, Declaration(kind="queue", name="B"), FILE)

    def test_a_chained_assignment_counts_as_a_taken_name(self) -> None:
        source = "from uipath.resources import resource\n\n\nclass ProjectResources:\n    review = alias = 42\n"
        result = insert_declaration(
            source, Declaration(kind="queue", name="Review"), FILE
        )
        assert result.attribute == "review_2"

    def test_a_multi_line_header_with_an_inline_body_is_refused(self) -> None:
        source = 'from uipath.resources import resource\n\n\nclass ProjectResources(\n    object\n): a = resource.queue(name="A")\n'
        with pytest.raises(
            DeclarationsFileError, match=rf"{FILE}:4: .*own indented lines"
        ):
            insert_declaration(source, Declaration(kind="queue", name="B"), FILE)

    @pytest.mark.parametrize(
        ("source", "line"),
        [
            (
                'from uipath.resources import resource\n\n\nclass ProjectResources:\n    resource = "inventory"\n',
                5,
            ),
            (
                "from uipath.resources import resource\nresource = None\n\n\nclass ProjectResources:\n    pass\n",
                2,
            ),
        ],
        ids=["in-class", "at-module-level"],
    )
    def test_a_rebound_helper_name_refuses_the_edit(
        self, source: str, line: int
    ) -> None:
        with pytest.raises(
            DeclarationsFileError,
            match=rf"{FILE}:{line}: the name `resource` is bound to something other",
        ):
            insert_declaration(source, Declaration(kind="queue", name="Review"), FILE)

    def test_renders_a_connection_by_id_and_connector(self) -> None:
        line = render_declaration(
            "slack",
            Declaration(
                kind="connection",
                name="Finance Slack",
                type="uipath-slack",
                id=CONNECTION_ID,
            ),
        )
        assert (
            line
            == f'    slack = resource.connection(id="{CONNECTION_ID}", connector="uipath-slack", name="Finance Slack")'
        )
        unnamed = insert_declaration(
            "",
            Declaration(
                kind="connection", name="", type="uipath-slack", id=CONNECTION_ID
            ),
            FILE,
        )
        assert unnamed.attribute == "uipath_slack"

    def test_renders_a_skill_bundle_version_and_escapes_quotes(self) -> None:
        assert (
            render_declaration(
                "s", Declaration(kind="skillBundle", name='a"b', version="7")
            )
            == '    s = resource.skill_bundle(name="a\\"b", version="7")'
        )
        assert (
            render_declaration(
                "m", Declaration(kind="mcpServer", name="Docs", folder_path="Shared")
            )
            == '    m = resource.mcp_server(name="Docs", folder_path="Shared")'
        )


class TestRemove:
    SOURCE = src(
        """
        from uipath.resources import resource


        class ProjectResources:
            a = resource.queue(name="A")
            b = resource.asset(
                name="B",
                folder_path="Shared",
            )  # multi-line
        """
    )

    def _target(self, parsed, name: str):
        return next(p for p in parsed.declarations if p.declaration.name == name)

    def test_removes_the_whole_statement(self) -> None:
        parsed = parse_declarations(self.SOURCE, FILE)
        result = remove_declaration(self.SOURCE, self._target(parsed, "B"), FILE)
        assert result.attribute == "b"
        assert (
            result.source
            == 'from uipath.resources import resource\n\n\nclass ProjectResources:\n    a = resource.queue(name="A")\n'
        )

    def test_the_last_member_leaves_a_pass(self) -> None:
        parsed = parse_declarations(self.SOURCE, FILE)
        once = remove_declaration(self.SOURCE, self._target(parsed, "A"), FILE).source
        parsed = parse_declarations(once, FILE)
        twice = remove_declaration(once, self._target(parsed, "B"), FILE)
        assert twice.source.endswith("class ProjectResources:\n    pass\n")

    @pytest.mark.parametrize(
        "body",
        [
            '    q = [resource.queue(name="N")]',
            '    q = resource.queue(name="N"); r = resource.queue(name="R")',
        ],
        ids=["nested", "shared-line"],
    )
    def test_a_declaration_that_does_not_own_its_lines_is_left_to_the_user(
        self, body: str
    ) -> None:
        source = f"from uipath.resources import resource\n\n\nclass ProjectResources:\n{body}\n"
        parsed = parse_declarations(source, FILE)
        target = self._target(parsed, "N")
        with pytest.raises(
            DeclarationsFileError, match=f"{FILE}:5: .*remove it by hand"
        ):
            remove_declaration(source, target, FILE)

    def test_the_only_declaration_in_a_nested_block_leaves_a_pass(self) -> None:
        source = (
            "import os\nfrom uipath.resources import resource\n\n\nclass ProjectResources:\n"
            '    a = resource.queue(name="A")\n    if os.name == "nt":\n        b = resource.queue(name="B")\n'
        )
        parsed = parse_declarations(source, FILE)
        result = remove_declaration(source, self._target(parsed, "B"), FILE)
        assert result.source.endswith('    if os.name == "nt":\n        pass\n')
        compile(result.source, FILE, "exec")

    def test_a_declaration_on_the_header_line_is_left_to_the_user(self) -> None:
        source = 'from uipath.resources import resource\n\n\nclass ProjectResources(\n    object\n): review = resource.queue(name="Review")\n'
        parsed = parse_declarations(source, FILE)
        target = self._target(parsed, "Review")
        with pytest.raises(DeclarationsFileError, match="remove it by hand"):
            remove_declaration(source, target, FILE)


class TestWriteDeclarationsFile:
    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks")
    def test_a_link_planted_at_the_path_is_never_written_through(
        self, tmp_path
    ) -> None:
        target = tmp_path / "elsewhere.txt"
        link = tmp_path / "uipath_resources.py"
        os.symlink(
            target, link
        )  # dangling: isfile() is False, open("w") would create the target
        file = DeclarationsFile(
            path=str(link),
            relative_path="uipath_resources.py",
            content="",
            exists=False,
        )
        with pytest.raises(UnsafePathError, match="symbolic link"):
            write_declarations_file(file, "x = 1\n")
        assert not target.exists()
        # newline="": on Windows text mode writes "\r\n", so the file would no
        # longer match the content read and be refused for that, not as a link.
        target.write_text("keep me\n", newline="")
        file = DeclarationsFile(
            path=str(link),
            relative_path="uipath_resources.py",
            content="keep me\n",
            exists=True,
        )
        with pytest.raises(UnsafePathError):
            write_declarations_file(file, "x = 1\n")
        assert target.read_text() == "keep me\n"

    def test_a_held_lock_makes_the_next_writer_give_up_in_time(self, tmp_path) -> None:
        path = tmp_path / "uipath_resources.py"
        with _exclusive_lock(str(path)):
            started = time.monotonic()
            with pytest.raises(
                DeclarationsLockedError, match="Another command is editing"
            ):
                with _exclusive_lock(str(path), timeout=0.2):
                    pass
            assert time.monotonic() - started < 2

    def test_the_lock_file_is_private_and_outside_the_project(self, tmp_path) -> None:
        path = tmp_path / "uipath_resources.py"
        with _exclusive_lock(str(path)):
            pass
        assert [name for name in os.listdir(tmp_path) if "lock" in name] == []
        if hasattr(os, "getuid"):
            folder = os.path.join(
                tempfile.gettempdir(), f"uipath-resources-{os.getuid()}"
            )
            assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700

    def test_read_retries_when_windows_is_replacing_the_file(
        self, tmp_path, monkeypatch
    ) -> None:
        (tmp_path / FILE).write_bytes(b"a = 1\r\n")
        monkeypatch.setattr(_project, "_WINDOWS_RETRY_DELAYS", (0,))
        busy = PermissionError(errno.EACCES, "Permission denied")
        opener = Mock(wraps=open, side_effect=[busy, DEFAULT])
        monkeypatch.setattr(_project, "open", opener, raising=False)

        assert read_declarations_file(str(tmp_path)).content == "a = 1\r\n"
        assert opener.call_count == 2

    def test_replace_retries_when_a_windows_reader_has_the_file_open(
        self, tmp_path, monkeypatch
    ) -> None:
        path = tmp_path / FILE
        path.write_text("before")
        file = read_declarations_file(str(tmp_path))
        monkeypatch.setattr(_project, "_WINDOWS_RETRY_DELAYS", (0,))
        busy = PermissionError(errno.EACCES, "Access denied")
        monkeypatch.setattr(busy, "winerror", 5, raising=False)
        replace = Mock(wraps=os.replace, side_effect=[busy, DEFAULT])
        monkeypatch.setattr(os, "replace", replace)

        write_declarations_file(file, "after")
        assert replace.call_count == 2
        assert path.read_text() == "after"
        assert list(tmp_path.iterdir()) == [path]

    def test_retry_does_not_overwrite_an_intervening_edit(
        self, tmp_path, monkeypatch
    ) -> None:
        path = tmp_path / FILE
        path.write_text("before")
        file = read_declarations_file(str(tmp_path))
        monkeypatch.setattr(_project, "_WINDOWS_RETRY_DELAYS", (0,))

        def edit_and_fail(source, destination) -> None:
            path.write_text("edited")
            raise PermissionError(errno.EACCES, "Access denied")

        monkeypatch.setattr(os, "replace", edit_and_fail)
        with pytest.raises(DeclarationsChangedError):
            write_declarations_file(file, "after")
        assert path.read_text() == "edited"
        assert list(tmp_path.iterdir()) == [path]

    @pytest.mark.parametrize(
        ("delays", "winerror", "attempts"),
        [((0, 0), 32, 3), ((), 5, 1), ((0, 0), 1314, 1)],
        ids=["persistent-sharing-violation", "no-retries", "other-permission-error"],
    )
    def test_failed_replace_preserves_the_original_and_surfaces_the_error(
        self, tmp_path, monkeypatch, delays, winerror, attempts
    ) -> None:
        path = tmp_path / FILE
        path.write_text("before")
        file = read_declarations_file(str(tmp_path))
        monkeypatch.setattr(_project, "_WINDOWS_RETRY_DELAYS", delays)
        denied = PermissionError(errno.EACCES, "Access denied")
        monkeypatch.setattr(denied, "winerror", winerror, raising=False)
        replace = Mock(side_effect=denied)
        monkeypatch.setattr(os, "replace", replace)
        with pytest.raises(DeclarationsLockedError, match=FILE) as caught:
            write_declarations_file(file, "after")
        assert caught.value.__cause__ is denied
        assert replace.call_count == attempts
        assert path.read_text() == "before"
        assert list(tmp_path.iterdir()) == [path]

    def test_concurrent_writers_never_lose_a_line(self, tmp_path) -> None:
        path = tmp_path / "uipath_resources.py"
        path.write_text("")

        def append(line: str) -> None:
            for _ in range(200):
                file = read_declarations_file(str(tmp_path))
                try:
                    write_declarations_file(file, file.content + line + "\n")
                    return
                except DeclarationsChangedError:
                    continue
            raise AssertionError(f"{line} never got written")

        lines = [f"line_{i} = {i}" for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(append, lines))
        assert sorted(path.read_text().splitlines()) == sorted(lines)

    def test_writes_through_a_temporary_file_and_leaves_none_behind(
        self, tmp_path
    ) -> None:
        path = tmp_path / "uipath_resources.py"
        file = DeclarationsFile(
            path=str(path),
            relative_path="uipath_resources.py",
            content="",
            exists=False,
        )
        write_declarations_file(file, "x = 1\n")
        assert path.read_text() == "x = 1\n"
        assert [name for name in os.listdir(tmp_path) if name.endswith(".tmp")] == []

    def test_a_file_changed_since_it_was_read_is_not_overwritten(
        self, tmp_path
    ) -> None:
        path = tmp_path / "uipath_resources.py"
        path.write_text("a = 1\n")
        file = DeclarationsFile(
            path=str(path),
            relative_path="uipath_resources.py",
            content="a = 1\n",
            exists=True,
        )
        path.write_text("a = 1\nb = 2\n")
        with pytest.raises(
            DeclarationsChangedError, match="changed while the command ran"
        ):
            write_declarations_file(file, "a = 1\nc = 3\n")
        assert path.read_text() == "a = 1\nb = 2\n"

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX permissions")
    def test_rewrites_keep_the_files_permissions(self, tmp_path) -> None:
        declarations = tmp_path / "uipath_resources.py"
        declarations.write_text(
            "from uipath.resources import resource\n\n\nclass ProjectResources:\n    pass\n"
        )
        declarations.chmod(0o664)
        file = DeclarationsFile(
            path=str(declarations),
            relative_path="uipath_resources.py",
            content=declarations.read_text(),
            exists=True,
        )
        write_declarations_file(file, file.content + "# edited\n")
        assert stat.S_IMODE(declarations.stat().st_mode) == 0o664
        bindings = tmp_path / "bindings.json"
        bindings.write_text('{"version": "2.0", "resources": []}')
        bindings.chmod(0o644)
        sync_bindings(str(tmp_path))
        assert stat.S_IMODE(bindings.stat().st_mode) == 0o644

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX permissions")
    def test_a_new_file_gets_the_umask_default_not_owner_only(self, tmp_path) -> None:
        path = tmp_path / "uipath_resources.py"
        file = DeclarationsFile(
            path=str(path),
            relative_path="uipath_resources.py",
            content="",
            exists=False,
        )
        old = os.umask(0o022)
        try:
            write_declarations_file(file, "x = 1\n")
        finally:
            os.umask(old)
        assert stat.S_IMODE(path.stat().st_mode) == 0o644


class TestDeriveBindings:
    def test_entry_shapes(self) -> None:
        asset = binding_entry(
            Declaration(
                kind="asset",
                name="InvoiceThreshold",
                folder_path="Finance/Shared",
                type="integer",
            )
        )
        assert asset == {
            "resource": "asset",
            "key": "InvoiceThreshold.Finance/Shared",
            "value": {
                "name": {
                    "defaultValue": "InvoiceThreshold",
                    "isExpression": False,
                    "displayName": "Name",
                },
                "folderPath": {
                    "defaultValue": "Finance/Shared",
                    "isExpression": False,
                    "displayName": "Folder Path",
                },
            },
            "metadata": {
                "BindingsVersion": "2.2",
                "SubType": "integer",
                "Source": "code",
            },
        }
        queue = binding_entry(Declaration(kind="queue", name="Review"))
        assert queue["key"] == "Review"
        assert queue["value"]["folderPath"]["defaultValue"] == "."
        assert queue["metadata"] == {"BindingsVersion": "2.2", "Source": "code"}
        connection = binding_entry(
            Declaration(
                kind="connection", name="Slack", type="uipath-slack", id=CONNECTION_ID
            )
        )
        assert connection == {
            "resource": "connection",
            "key": CONNECTION_ID,
            "value": {
                "ConnectionId": {
                    "defaultValue": CONNECTION_ID,
                    "isExpression": False,
                    "displayName": "Connection",
                }
            },
            "metadata": {
                "BindingsVersion": "2.2",
                "Connector": "uipath-slack",
                "UseConnectionService": "true",
                "SolutionsSupport": "true",
                "Source": "code",
            },
        }
        bundle = binding_entry(
            Declaration(
                kind="skillBundle",
                name="finance",
                folder_path="Shared/Skills",
                version="7",
            )
        )
        assert bundle["key"] == "finance.Shared/Skills"
        assert bundle["value"]["version"] == {
            "defaultValue": "7",
            "isExpression": False,
            "displayName": "Version",
        }
        assert (
            binding_entry(Declaration(kind="skillBundle", name="ops"))["value"][
                "version"
            ]["defaultValue"]
            == "latest"
        )

    def test_keeps_hand_written_entries_and_replaces_derived_and_same_key_ones(
        self,
    ) -> None:
        base = {
            "version": "2.1",
            "resources": [
                {
                    "resource": "mcpServer",
                    "key": "Legacy",
                    "value": {},
                    "metadata": {"BindingsVersion": "2.2"},
                },
                {
                    "resource": "queue",
                    "key": "Gone",
                    "value": {},
                    "metadata": {"Source": "code"},
                },
                {"resource": "Asset", "key": "A.Shared", "value": {"old": True}},
            ],
        }
        declared = [
            Declaration(kind="asset", name="A", folder_path="Shared", type="text"),
            Declaration(kind="queue", name="Review"),
        ]
        derived = derive_bindings(declared, base)
        assert derived.document["version"] == "2.1"
        assert [(r["resource"], r["key"]) for r in derived.document["resources"]] == [
            ("mcpServer", "Legacy"),
            ("asset", "A.Shared"),
            ("queue", "Review"),
        ]
        assert (derived.derived, derived.kept) == (2, 1)
        assert derived.document["resources"][1]["metadata"]["SubType"] == "text"

    def test_no_base_gives_version_2_0_and_duplicates_are_reported_once(self) -> None:
        declared = [
            Declaration(kind="asset", name="A", type="text"),
            Declaration(kind="asset", name="A", type="json"),
            Declaration(kind="asset", name="A", type="text"),
        ]
        derived = derive_bindings(declared, None)
        assert derived.document["version"] == "2.0"
        assert derived.derived == 1
        assert derived.warnings == [
            'asset "A" is declared more than once with different types; the first declaration is used.'
        ]
        assert derived.errors == []

    def test_skill_bundles_pinned_to_different_versions_are_reported(self) -> None:
        declared = [
            Declaration(kind="skillBundle", name="finance", version="7"),
            Declaration(kind="skillBundle", name="finance", version="8"),
            Declaration(kind="skillBundle", name="finance", version="7"),
        ]
        derived = derive_bindings(declared, None)
        assert derived.derived == 1
        assert (
            derived.document["resources"][0]["value"]["version"]["defaultValue"] == "7"
        )
        assert derived.warnings == [
            'skillBundle "finance" is declared more than once with different versions; the first declaration is used.'
        ]

    def test_distinct_declarations_sharing_a_key_are_an_error(self) -> None:
        declared = [
            Declaration(kind="asset", name="Review", folder_path="Shared"),
            Declaration(kind="asset", name="Review.Shared"),
        ]
        derived = derive_bindings(declared, None)
        assert derived.derived == 1
        assert derived.warnings == []
        assert derived.errors == [
            'asset "Review.Shared" without a folder and asset "Review" in folder "Shared" '
            'would share the binding key "Review.Shared", so the SDK could not tell their '
            "overrides apart; rename one of them."
        ]

    def test_other_top_level_fields_of_the_base_document_are_kept(self) -> None:
        base = {
            "$schema": "https://example/bindings",
            "version": "2.1",
            "resources": [],
            "custom": True,
        }
        derived = derive_bindings([Declaration(kind="queue", name="Q")], base)
        assert derived.document["$schema"] == "https://example/bindings"
        assert derived.document["custom"] is True
        assert derived.document["version"] == "2.1"
        assert [r["key"] for r in derived.document["resources"]] == ["Q"]
        assert base["resources"] == []

    def test_a_hand_written_entry_for_a_different_resource_with_the_same_key_is_an_error(
        self,
    ) -> None:
        base = {
            "version": "2.0",
            "resources": [
                {
                    "resource": "asset",
                    "key": "Review.Shared",
                    "value": {
                        "name": {
                            "defaultValue": "Review.Shared",
                            "isExpression": False,
                            "displayName": "Name",
                        },
                        "folderPath": {
                            "defaultValue": ".",
                            "isExpression": False,
                            "displayName": "Folder Path",
                        },
                    },
                }
            ],
        }
        derived = derive_bindings(
            [Declaration(kind="asset", name="Review", folder_path="Shared")], base
        )
        assert len(derived.errors) == 1
        assert (
            'would replace the hand-written binding "Review.Shared" for asset "Review.Shared" without a folder'
            in derived.errors[0]
        )

    def test_a_hand_written_entry_for_the_same_resource_is_replaced(self) -> None:
        base = {
            "version": "2.0",
            "resources": [
                {
                    "resource": "Asset",
                    "key": "Review.Shared",
                    "value": {
                        "name": {
                            "defaultValue": "Review",
                            "isExpression": False,
                            "displayName": "Name",
                        },
                        "folderPath": {
                            "defaultValue": "Shared",
                            "isExpression": False,
                            "displayName": "Folder Path",
                        },
                    },
                    "metadata": {"BindingsVersion": "2.0"},
                }
            ],
        }
        derived = derive_bindings(
            [
                Declaration(
                    kind="asset", name="Review", folder_path="Shared", type="text"
                )
            ],
            base,
        )
        assert derived.errors == []
        assert (derived.kept, derived.derived) == (0, 1)
        assert derived.document["resources"][0]["metadata"]["Source"] == "code"

    def test_connections_are_the_same_resource_whatever_their_label(self) -> None:
        declared = [
            Declaration(
                kind="connection",
                name="Finance Slack",
                type="uipath-slack",
                id=CONNECTION_ID,
            ),
            Declaration(
                kind="connection", name="", type="uipath-slack", id=CONNECTION_ID
            ),
        ]
        derived = derive_bindings(declared, None)
        assert (derived.derived, derived.warnings, derived.errors) == (1, [], [])

    def test_one_connection_id_with_two_connectors_is_an_error(self) -> None:
        declared = [
            Declaration(
                kind="connection", name="Slack", type="uipath-slack", id=CONNECTION_ID
            ),
            Declaration(
                kind="connection", name="Slack", type="uipath-teams", id=CONNECTION_ID
            ),
        ]
        derived = derive_bindings(declared, None)
        assert derived.derived == 1
        assert len(derived.errors) == 1
        assert 'of connector "uipath-teams"' in derived.errors[0]
        assert 'of connector "uipath-slack"' in derived.errors[0]

    def test_connection_ids_compare_without_case(self) -> None:
        upper = CONNECTION_ID.upper()
        base = {
            "version": "2.0",
            "resources": [
                {
                    "resource": "Connection",
                    "key": upper,
                    "value": {
                        "ConnectionId": {
                            "defaultValue": upper,
                            "isExpression": False,
                            "displayName": "Connection",
                        }
                    },
                    "metadata": {"Connector": "uipath-slack"},
                }
            ],
        }
        declared = [
            Declaration(
                kind="connection", name="Slack", type="uipath-slack", id=CONNECTION_ID
            ),
            Declaration(kind="connection", name="Slack", type="uipath-slack", id=upper),
        ]
        derived = derive_bindings(declared, base)
        assert (derived.kept, derived.derived, derived.errors) == (0, 1, [])
        assert [r["key"] for r in derived.document["resources"]] == [CONNECTION_ID]


class TestSyncBindings:
    def test_without_any_file_nothing_happens(self, tmp_path) -> None:
        assert sync_bindings(str(tmp_path)) is None
        assert not os.path.exists(tmp_path / "bindings.json")

    def test_without_a_declarations_file_generated_entries_are_dropped(
        self, tmp_path
    ) -> None:
        document = {
            "version": "2.0",
            "resources": [
                {
                    "resource": "queue",
                    "key": "Stale",
                    "value": {},
                    "metadata": {"Source": "code"},
                },
                {
                    "resource": "mcpServer",
                    "key": "Hand",
                    "value": {},
                    "metadata": {"BindingsVersion": "2.2"},
                },
            ],
        }
        (tmp_path / "bindings.json").write_text(json.dumps(document))
        sync = sync_bindings(str(tmp_path))
        assert sync is not None
        assert (sync.declarations_file, sync.declared, sync.kept, sync.changed) == (
            None,
            0,
            1,
            True,
        )
        assert [
            r["key"]
            for r in json.loads((tmp_path / "bindings.json").read_text())["resources"]
        ] == ["Hand"]
        # Nothing generated is left, so a hand-written file is not touched again.
        assert sync_bindings(str(tmp_path)) is None

    def test_a_hand_written_bindings_file_is_left_alone_without_declarations(
        self, tmp_path
    ) -> None:
        content = '{"version": "2.0",\n  "resources": [{"resource": "queue", "key": "Hand", "value": {}}]}'
        (tmp_path / "bindings.json").write_text(content)
        assert sync_bindings(str(tmp_path)) is None
        assert (tmp_path / "bindings.json").read_text() == content
        (tmp_path / "bindings.json").write_text("{}")
        assert sync_bindings(str(tmp_path)) is None

    def test_writes_bindings_json_and_reports_unchanged_on_a_rerun(
        self, tmp_path
    ) -> None:
        (tmp_path / "uipath_resources.py").write_text(
            'from uipath.resources import resource\n\n\nclass ProjectResources:\n    a = resource.queue(name="A")\n    b = resource.asset(name="A", type="text")\n    c = resource.asset(name="A", type="json")\n'
        )
        sync = sync_bindings(str(tmp_path))
        assert sync is not None
        assert (sync.declared, sync.derived, sync.kept, sync.changed) == (3, 2, 0, True)
        assert sync.warnings == [
            'asset "A" is declared more than once with different types; the first declaration is used.'
        ]
        document = json.loads((tmp_path / "bindings.json").read_text())
        assert [(r["resource"], r["key"]) for r in document["resources"]] == [
            ("queue", "A"),
            ("asset", "A"),
        ]
        again = sync_bindings(str(tmp_path))
        assert again is not None
        assert not again.changed
        assert not [name for name in os.listdir(tmp_path) if name.endswith(".tmp")]

    def test_an_unreadable_declaration_keeps_the_previous_bindings(
        self, tmp_path
    ) -> None:
        previous = '{"version": "2.0", "resources": [{"resource": "queue", "key": "Old", "value": {}, "metadata": {"Source": "code"}}]}'
        (tmp_path / "bindings.json").write_text(previous)
        (tmp_path / "uipath_resources.py").write_text(
            'from uipath.resources import resource\n\n\nclass ProjectResources:\n    a = resource.queue(name="A")\n    bad = resource.queue(name=NAME)\n'
        )
        with pytest.raises(BindingsDerivationError) as error:
            sync_bindings(str(tmp_path))
        assert error.value.problems == [
            "uipath_resources.py:6: resource.queue() has a non-literal name; skipped"
        ]
        assert (tmp_path / "bindings.json").read_text() == previous

    def test_colliding_declarations_keep_the_previous_bindings(self, tmp_path) -> None:
        (tmp_path / "uipath_resources.py").write_text(
            'from uipath.resources import resource\n\n\nclass ProjectResources:\n    a = resource.asset(name="Review", folder_path="Shared")\n    b = resource.asset(name="Review.Shared")\n'
        )
        with pytest.raises(
            BindingsDerivationError, match="would share the binding key"
        ):
            sync_bindings(str(tmp_path))
        assert not (tmp_path / "bindings.json").exists()

    def test_reads_src_uipath_resources_py_too(self, tmp_path) -> None:
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "uipath_resources.py").write_text(
            'from uipath.resources import resource\n\n\nclass ProjectResources:\n    a = resource.queue(name="A")\n'
        )
        sync = sync_bindings(str(tmp_path))
        assert sync is not None
        assert sync.declarations_file == os.path.join("src", "uipath_resources.py")
        assert (tmp_path / "bindings.json").exists()

    def test_a_broken_bindings_file_stops_the_sync(self, tmp_path) -> None:
        (tmp_path / "uipath_resources.py").write_text(
            "from uipath.resources import resource\n\n\nclass ProjectResources:\n    pass\n"
        )
        (tmp_path / "bindings.json").write_text("not json")
        with pytest.raises(BindingsFileError, match="not valid JSON"):
            sync_bindings(str(tmp_path))
        (tmp_path / "bindings.json").write_text('{"version": "2.0"}')
        with pytest.raises(BindingsFileError, match='"resources" list'):
            sync_bindings(str(tmp_path))
