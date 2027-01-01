"""Tests for ``uipath resources`` and the bindings regeneration in ``pack`` and ``push``."""

import errno
import json
import os
import zipfile
from typing import Any
from unittest.mock import Mock

import click
import pytest
from click.testing import CliRunner
from utils.project_details import ProjectDetails  # type: ignore[import-not-found]

from tests.cli.utils.common import configure_env_vars
from uipath._cli import cli
from uipath._cli._declarations import _project
from uipath._cli.cli_resources import regenerate_bindings

CONNECTION_ID = "3121165f-ce9b-4503-8c10-289ae6b21bd8"
FILE = "uipath_resources.py"


def write_pyproject(project_details: ProjectDetails) -> None:
    with open("pyproject.toml", "w") as f:
        f.write(project_details.to_toml())


def read_file(path: str = FILE) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def read_bindings() -> dict[str, Any]:
    with open("bindings.json") as f:
        return json.load(f)


@pytest.fixture
def project(runner: CliRunner, temp_dir: str, project_details: ProjectDetails):
    with runner.isolated_filesystem(temp_dir=temp_dir):
        write_pyproject(project_details)
        yield


@pytest.mark.usefixtures("project")
class TestDeclarationsAccess:
    @pytest.mark.parametrize(
        ("operation", "args"),
        [
            ("read", ["add", "B", "--kind", "queue"]),
            ("read", ["remove", "A"]),
            ("read", ["list"]),
            ("read", ["generate-bindings"]),
            ("replace", ["add", "B", "--kind", "queue"]),
            ("replace", ["remove", "A"]),
        ],
    )
    def test_persistent_access_error_is_reported_as_json(
        self, runner: CliRunner, monkeypatch, operation, args
    ) -> None:
        assert (
            runner.invoke(cli, ["resources", "add", "A", "--kind", "queue"]).exit_code
            == 0
        )
        before = read_file()
        denied = Mock(side_effect=PermissionError(errno.EACCES, "Access denied"))
        monkeypatch.setattr(_project, "_WINDOWS_RETRY_DELAYS", (0, 0))
        if operation == "read":
            monkeypatch.setattr(_project, "open", denied, raising=False)
        else:
            monkeypatch.setattr(os, "replace", denied)

        result = runner.invoke(cli, ["--format", "json", "resources", *args])
        assert result.exit_code == 1
        assert json.loads(result.stdout) == {
            "error": f"Cannot access {FILE}. Check permissions and close any program "
            "using the file, then run the command again."
        }
        assert denied.call_count == 3
        assert read_file() == before

    def test_access_error_is_reported_to_the_console_and_logger(
        self, runner: CliRunner, monkeypatch
    ) -> None:
        assert (
            runner.invoke(cli, ["resources", "add", "A", "--kind", "queue"]).exit_code
            == 0
        )
        denied = Mock(side_effect=PermissionError(errno.EPERM, "Access denied"))
        monkeypatch.setattr(_project, "open", denied, raising=False)
        result = runner.invoke(cli, ["resources", "remove", "A"])
        assert result.exit_code == 1
        assert f"Cannot access {FILE}" in result.output
        assert "Traceback" not in result.output
        with pytest.raises(click.ClickException, match="Cannot access"):
            regenerate_bindings(os.getcwd(), via_logger=True)


@pytest.mark.usefixtures("project")
class TestResourcesAdd:
    def test_creates_the_file_with_import_class_and_declaration(
        self, runner: CliRunner
    ) -> None:
        result = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "InvoiceThreshold",
                "--kind",
                "asset",
                "--folder-path",
                "Finance/Shared",
                "--type",
                "integer",
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Created uipath_resources.py" in result.output
        assert read_file() == (
            "from uipath.resources import resource\n\n\n"
            "class ProjectResources:\n"
            '    invoice_threshold = resource.asset(name="InvoiceThreshold", folder_path="Finance/Shared", type="integer")\n'
        )

    def test_appends_to_an_existing_file_and_re_adding_leaves_it_unchanged(
        self, runner: CliRunner
    ) -> None:
        assert (
            runner.invoke(
                cli, ["resources", "add", "Review", "--kind", "queue"]
            ).exit_code
            == 0
        )
        result = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Invoices",
                "--kind",
                "bucket",
                "--type",
                "Orchestrator",
            ],
        )
        assert result.exit_code == 0, result.output
        before = read_file()
        assert before.endswith(
            '    review = resource.queue(name="Review")\n'
            '    invoices = resource.bucket(name="Invoices", type="orchestrator")\n'
        )
        again = runner.invoke(cli, ["resources", "add", "Review", "--kind", "queue"])
        assert again.exit_code == 0
        assert "already declared" in again.output
        assert read_file() == before

    def test_the_projects_own_folder_is_written_without_a_folder(
        self, runner: CliRunner
    ) -> None:
        for folder in [".", "solution_folder", ""]:
            runner.invoke(
                cli,
                [
                    "resources",
                    "add",
                    f"Q{folder}",
                    "--kind",
                    "queue",
                    "--folder-path",
                    folder,
                ],
            )
        assert "folder_path" not in read_file()

    def test_an_entity_is_declared_without_a_folder(self, runner: CliRunner) -> None:
        result = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Invoices",
                "--kind",
                "entity",
                "--folder-path",
                "Finance",
            ],
        )
        assert result.exit_code == 0, result.output
        assert "--folder-path is ignored for an entity" in result.output
        assert 'invoices = resource.entity(name="Invoices")' in read_file()

    def test_declares_a_connection_by_id_and_connector(self, runner: CliRunner) -> None:
        result = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Finance Slack",
                "--kind",
                "connection",
                "--id",
                CONNECTION_ID,
                "--connector",
                "uipath-slack",
            ],
        )
        assert result.exit_code == 0, result.output
        assert (
            f'finance_slack = resource.connection(id="{CONNECTION_ID}", connector="uipath-slack", name="Finance Slack")'
            in read_file()
        )

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (["X", "--kind", "connection"], "pass --id and --connector"),
            (
                ["X", "--kind", "connection", "--id", "nope", "--connector", "x"],
                "is not a connection id",
            ),
            (
                [
                    "X",
                    "--kind",
                    "connection",
                    "--id",
                    CONNECTION_ID,
                    "--connector",
                    "  ",
                ],
                "pass --id and --connector",
            ),
            (
                [
                    "X",
                    "--kind",
                    "connection",
                    "--id",
                    CONNECTION_ID,
                    "--connector",
                    "x",
                    "--folder-path",
                    "F",
                ],
                "do not apply to a connection",
            ),
            (["X"], "Pass --kind"),
            (["X", "--kind", "widget"], '"widget" is not a resource kind'),
            (["--kind", "queue"], "Pass the resource name"),
            (
                ["X", "--kind", "queue", "--type", "text"],
                "--type does not apply to a queue",
            ),
            (
                ["X", "--kind", "asset", "--type", "float"],
                '"float" is not an asset type',
            ),
            (["X", "--kind", "bucket", "--type", "s3"], '"s3" is not a bucket type'),
            (
                ["X", "--kind", "queue", "--version", "7"],
                "--version applies to a skill bundle only",
            ),
            (
                ["X", "--kind", "queue", "--id", CONNECTION_ID],
                "--id and --connector apply to a connection only",
            ),
        ],
    )
    def test_invalid_options_fail_without_writing(
        self, runner: CliRunner, args: list[str], message: str
    ) -> None:
        result = runner.invoke(cli, ["resources", "add", *args])
        assert result.exit_code == 1, result.output
        assert message in result.output
        assert not os.path.exists(FILE)

    def test_kind_accepts_the_method_spelling_and_any_case(
        self, runner: CliRunner
    ) -> None:
        assert (
            runner.invoke(
                cli,
                [
                    "resources",
                    "add",
                    "Docs",
                    "--kind",
                    "mcp_server",
                    "--folder-path",
                    "Shared",
                ],
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(cli, ["resources", "add", "Idx", "--kind", "INDEX"]).exit_code
            == 0
        )
        assert (
            runner.invoke(
                cli,
                [
                    "resources",
                    "add",
                    "finance",
                    "--kind",
                    "skillBundle",
                    "--version",
                    "7",
                ],
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(
                cli,
                [
                    "resources",
                    "add",
                    "ops",
                    "--kind",
                    "skill_bundle",
                    "--version",
                    "latest",
                ],
            ).exit_code
            == 0
        )
        content = read_file()
        assert (
            'docs = resource.mcp_server(name="Docs", folder_path="Shared")' in content
        )
        assert 'idx = resource.index(name="Idx")' in content
        assert 'finance = resource.skill_bundle(name="finance", version="7")' in content
        assert 'ops = resource.skill_bundle(name="ops")' in content

    def test_re_adding_with_another_type_fails_and_names_the_line(
        self, runner: CliRunner
    ) -> None:
        runner.invoke(
            cli, ["resources", "add", "A", "--kind", "asset", "--type", "text"]
        )
        result = runner.invoke(
            cli, ["resources", "add", "A", "--kind", "asset", "--type", "json"]
        )
        assert result.exit_code == 1
        assert (
            'asset "A" is already declared in uipath_resources.py:5 with type text'
            in result.output
        )
        assert 'type="text"' in read_file()

    def test_an_explicit_latest_against_a_pinned_bundle_fails(
        self, runner: CliRunner
    ) -> None:
        runner.invoke(
            cli,
            ["resources", "add", "finance", "--kind", "skillBundle", "--version", "7"],
        )
        result = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "finance",
                "--kind",
                "skillBundle",
                "--version",
                "latest",
            ],
        )
        assert result.exit_code == 1
        assert (
            'skillBundle "finance" is already declared in uipath_resources.py:5 with version 7'
            in result.output
        )
        assert 'version="7"' in read_file()
        # Without --version the pin is simply already declared.
        assert (
            runner.invoke(
                cli, ["resources", "add", "finance", "--kind", "skillBundle"]
            ).exit_code
            == 0
        )

    def test_a_different_resource_with_the_same_key_is_refused(
        self, runner: CliRunner
    ) -> None:
        runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Review",
                "--kind",
                "asset",
                "--folder-path",
                "Shared",
            ],
        )
        result = runner.invoke(
            cli, ["resources", "add", "Review.Shared", "--kind", "asset"]
        )
        assert result.exit_code == 1
        assert 'would share the binding key "Review.Shared"' in result.output
        assert "Review.Shared" not in read_file().replace(
            '"Review", folder_path="Shared"', ""
        )

    def test_re_adding_a_connection_with_another_connector_fails_and_another_label_does_not(
        self, runner: CliRunner
    ) -> None:
        base = ["--kind", "connection", "--id", CONNECTION_ID]
        assert (
            runner.invoke(
                cli,
                [
                    "resources",
                    "add",
                    "Finance Slack",
                    *base,
                    "--connector",
                    "uipath-slack",
                ],
            ).exit_code
            == 0
        )
        other = runner.invoke(
            cli,
            ["resources", "add", "Finance Slack", *base, "--connector", "uipath-teams"],
        )
        assert other.exit_code == 1
        assert (
            "is already declared in uipath_resources.py:5 with connector uipath-slack"
            in other.output
        )
        relabelled = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Slack (finance)",
                *base,
                "--connector",
                "uipath-slack",
                "--format",
                "json",
            ],
        )
        assert relabelled.exit_code == 0, relabelled.output
        assert json.loads(relabelled.stdout)["added"] is False
        assert read_file().count("resource.connection(") == 1

    def test_a_file_without_the_class_fails(self, runner: CliRunner) -> None:
        with open(FILE, "w") as f:
            f.write(
                "from uipath.resources import resource\n\nx = resource.queue(name='A')\n"
            )
        result = runner.invoke(cli, ["resources", "add", "B", "--kind", "queue"])
        assert result.exit_code == 1
        assert "no `class ProjectResources:`" in result.output

    def test_skip_verify_is_accepted_for_uip_parity(self, runner: CliRunner) -> None:
        result = runner.invoke(
            cli, ["resources", "add", "Review", "--kind", "queue", "--skip-verify"]
        )
        assert result.exit_code == 0, result.output

    def test_json_output(self, runner: CliRunner) -> None:
        result = runner.invoke(
            cli,
            [
                "--format",
                "json",
                "resources",
                "add",
                "Review",
                "--kind",
                "queue",
                "--folder-path",
                "Shared",
            ],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == {
            "added": True,
            "kind": "queue",
            "name": "Review",
            "folderPath": "Shared",
            "attribute": "review",
            "file": FILE,
        }

    def test_project_path_points_at_another_folder(
        self, runner: CliRunner, project_details: ProjectDetails
    ) -> None:
        os.mkdir("other")
        with open(os.path.join("other", "pyproject.toml"), "w") as f:
            f.write(project_details.to_toml())
        result = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Review",
                "--kind",
                "queue",
                "--project-path",
                "other",
            ],
        )
        assert result.exit_code == 0, result.output
        assert os.path.exists(os.path.join("other", FILE))
        assert not os.path.exists(FILE)

    def test_outside_a_project_fails(self, runner: CliRunner) -> None:
        os.mkdir("empty")
        result = runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Review",
                "--kind",
                "queue",
                "--project-path",
                "empty",
            ],
        )
        assert result.exit_code == 1
        assert "No pyproject.toml" in result.output


@pytest.mark.usefixtures("project")
class TestResourcesList:
    def test_lists_declarations_and_warns_on_unreadable_ones(
        self, runner: CliRunner
    ) -> None:
        with open(FILE, "w") as f:
            f.write(
                "from uipath.resources import resource\n\n\nclass ProjectResources:\n"
                '    a = resource.asset(name="A", folder_path="Shared", type="text")\n'
                '    q = resource.queue(name="Q")\n'
                "    bad = resource.queue(name=NAME)\n"
            )
        result = runner.invoke(cli, ["resources", "list"])
        assert result.exit_code == 0, result.output
        assert (
            "uipath_resources.py:7: resource.queue() has a non-literal name; skipped"
            in result.output
        )
        assert "a = asset A, folder Shared, type text" in result.output
        assert "q = queue Q" in result.output
        only_assets = runner.invoke(
            cli, ["resources", "list", "--kind", "asset", "--format", "json"]
        )
        assert json.loads(only_assets.stdout) == [
            {
                "kind": "asset",
                "name": "A",
                "folderPath": "Shared",
                "type": "text",
                "attribute": "a",
            }
        ]

    def test_without_a_file_says_so_and_json_is_an_empty_list(
        self, runner: CliRunner
    ) -> None:
        result = runner.invoke(cli, ["resources", "list"])
        assert result.exit_code == 0
        assert "No uipath_resources.py in the project" in result.output
        assert (
            json.loads(
                runner.invoke(cli, ["--format", "json", "resources", "list"]).stdout
            )
            == []
        )

    def test_a_syntax_error_fails(self, runner: CliRunner) -> None:
        with open(FILE, "w") as f:
            f.write('class ProjectResources:\n    x = resource.queue(name="A"\n')
        result = runner.invoke(cli, ["resources", "list"])
        assert result.exit_code == 1
        assert "uipath_resources.py:2:" in result.output


@pytest.mark.usefixtures("project")
class TestResourcesRemove:
    def _declare(self, runner: CliRunner) -> None:
        with open(FILE, "w") as f:
            f.write(
                "from uipath.resources import resource\n\n\nclass ProjectResources:\n"
                '    threshold = resource.asset(name="InvoiceThreshold", folder_path="Finance/Shared", type="integer")\n'
                '    threshold_2 = resource.asset(name="InvoiceThreshold", folder_path="Shared", type="integer")\n'
                '    review = resource.queue(name="Review")\n'
                '    review_entity = resource.entity(name="Review")\n'
                f'    slack = resource.connection(id="{CONNECTION_ID}", connector="uipath-slack", name="Finance Slack")\n'
                '    a = resource.queue(name="A"); b = resource.queue(name="B")\n'
            )

    def test_the_name_alone_removes_a_unique_declaration(
        self, runner: CliRunner
    ) -> None:
        self._declare(runner)
        result = runner.invoke(cli, ["resources", "remove", "Finance Slack"])
        assert result.exit_code == 0, result.output
        assert "Removed connection Finance Slack" in result.output
        assert "ProjectResources.slack needs updating" in result.output
        assert CONNECTION_ID not in read_file()

    def test_a_missing_declaration_is_an_error(self, runner: CliRunner) -> None:
        self._declare(runner)
        before = read_file()
        result = runner.invoke(cli, ["resources", "remove", "Missing"])
        assert result.exit_code == 1
        assert (
            'No resource "Missing" is declared in uipath_resources.py' in result.output
        )
        wrong_folder = runner.invoke(
            cli,
            [
                "resources",
                "remove",
                "Review",
                "--kind",
                "queue",
                "--folder-path",
                "Shared",
            ],
        )
        assert wrong_folder.exit_code == 1
        assert 'No queue "Review" in folder "Shared" is declared' in wrong_folder.output
        assert read_file() == before

    def test_several_matches_are_listed_and_nothing_is_removed(
        self, runner: CliRunner
    ) -> None:
        self._declare(runner)
        before = read_file()
        by_folder = runner.invoke(cli, ["resources", "remove", "InvoiceThreshold"])
        assert by_folder.exit_code == 1
        assert 'resource "InvoiceThreshold" matches 2 declarations' in by_folder.output
        assert (
            "line 5: asset InvoiceThreshold, folder Finance/Shared" in by_folder.output
        )
        assert "line 6: asset InvoiceThreshold, folder Shared" in by_folder.output
        assert "Pass --kind, --folder-path or --id to pick one" in by_folder.output
        by_kind = runner.invoke(cli, ["resources", "remove", "Review"])
        assert by_kind.exit_code == 1
        assert "line 7: queue Review; line 8: entity Review" in by_kind.output
        assert read_file() == before

    def test_folder_kind_and_id_pick_one(self, runner: CliRunner) -> None:
        self._declare(runner)
        assert (
            runner.invoke(
                cli,
                ["resources", "remove", "InvoiceThreshold", "--folder-path", "Shared"],
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(
                cli, ["resources", "remove", "Review", "--kind", "entity"]
            ).exit_code
            == 0
        )
        result = runner.invoke(
            cli,
            [
                "resources",
                "remove",
                "--kind",
                "connection",
                "--id",
                CONNECTION_ID,
                "--format",
                "json",
            ],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == {
            "removed": True,
            "kind": "connection",
            "name": "Finance Slack",
            "id": CONNECTION_ID,
            "type": "uipath-slack",
            "attribute": "slack",
            "line": 7,
            "file": FILE,
        }
        content = read_file()
        assert 'folder_path="Shared"' not in content
        assert "resource.entity" not in content
        assert CONNECTION_ID not in content
        assert (
            'threshold = resource.asset(name="InvoiceThreshold", folder_path="Finance/Shared"'
            in content
        )
        assert 'review = resource.queue(name="Review")' in content

    def test_a_declaration_sharing_its_line_is_refused(self, runner: CliRunner) -> None:
        self._declare(runner)
        result = runner.invoke(cli, ["resources", "remove", "A"])
        assert result.exit_code == 1
        assert (
            'uipath_resources.py:10: the queue "A" declaration shares its line'
            in result.output
        )
        assert (
            'a = resource.queue(name="A"); b = resource.queue(name="B")' in read_file()
        )

    def test_removing_the_last_declaration_leaves_a_valid_class(
        self, runner: CliRunner
    ) -> None:
        runner.invoke(cli, ["resources", "add", "Review", "--kind", "queue"])
        assert runner.invoke(cli, ["resources", "remove", "Review"]).exit_code == 0
        assert read_file().endswith("class ProjectResources:\n    pass\n")
        assert (
            runner.invoke(
                cli, ["resources", "add", "Review", "--kind", "queue"]
            ).exit_code
            == 0
        )
        assert read_file().endswith(
            'class ProjectResources:\n    review = resource.queue(name="Review")\n'
        )

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            ([], "Pass the resource name as declared, or --id"),
            (["X", "--kind", "widget"], '"widget" is not a resource kind'),
            (["X"], "nothing to remove"),
        ],
    )
    def test_invalid_options_fail(
        self, runner: CliRunner, args: list[str], message: str
    ) -> None:
        result = runner.invoke(cli, ["resources", "remove", *args])
        assert result.exit_code == 1, result.output
        assert message in result.output


@pytest.mark.usefixtures("project")
class TestResourcesBindings:
    def test_writes_bindings_json_over_the_hand_written_entries(
        self, runner: CliRunner
    ) -> None:
        with open("bindings.json", "w") as f:
            json.dump(
                {
                    "version": "2.0",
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
                    ],
                },
                f,
            )
        runner.invoke(cli, ["resources", "add", "Review", "--kind", "queue"])
        runner.invoke(
            cli,
            [
                "resources",
                "add",
                "Slack",
                "--kind",
                "connection",
                "--id",
                CONNECTION_ID,
                "--connector",
                "uipath-slack",
            ],
        )
        result = runner.invoke(cli, ["resources", "generate-bindings"])
        assert result.exit_code == 0, result.output
        assert "2 declared, 1 hand-written kept" in result.output
        document = read_bindings()
        assert [(r["resource"], r["key"]) for r in document["resources"]] == [
            ("mcpServer", "Legacy"),
            ("queue", "Review"),
            ("connection", CONNECTION_ID),
        ]
        assert document["resources"][1]["metadata"] == {
            "BindingsVersion": "2.2",
            "Source": "code",
        }
        again = runner.invoke(
            cli, ["resources", "generate-bindings", "--format", "json"]
        )
        assert json.loads(again.stdout)["changed"] is False

    def test_without_a_declarations_file_fails(self, runner: CliRunner) -> None:
        result = runner.invoke(cli, ["resources", "generate-bindings"])
        assert result.exit_code == 1
        assert "No uipath_resources.py in the project" in result.output
        assert not os.path.exists("bindings.json")

    def test_a_broken_bindings_json_fails(self, runner: CliRunner) -> None:
        runner.invoke(cli, ["resources", "add", "Review", "--kind", "queue"])
        with open("bindings.json", "w") as f:
            f.write("{")
        result = runner.invoke(cli, ["resources", "generate-bindings"])
        assert result.exit_code == 1
        assert "not valid JSON" in result.output


def _write_packable_project(project_details: ProjectDetails) -> None:
    write_pyproject(project_details)
    with open("uipath.json", "w") as f:
        json.dump({"functions": {"main": "main.py:main"}}, f)
    with open("main.py", "w") as f:
        f.write("def main(input): return input\n")
    with open("entry-points.json", "w") as f:
        json.dump(
            {
                "$schema": "https://cloud.uipath.com/draft/2024-12/entry-point",
                "$id": "entry-points.json",
                "entryPoints": [
                    {
                        "filePath": "main",
                        "uniqueId": "00000000-0000-0000-0000-000000000000",
                        "type": "function",
                        "input": {"type": "object", "properties": {}},
                        "output": {"type": "object", "properties": {}},
                    }
                ],
            },
            f,
        )


class TestBindingsRegeneration:
    def test_pack_derives_the_packaged_bindings_from_the_declarations(
        self, runner: CliRunner, temp_dir: str, project_details: ProjectDetails
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            _write_packable_project(project_details)
            with open("bindings.json", "w") as f:
                json.dump(
                    {
                        "version": "2.0",
                        "resources": [
                            {
                                "resource": "mcpServer",
                                "key": "Legacy",
                                "value": {},
                                "metadata": {"BindingsVersion": "2.2"},
                            },
                            {
                                "resource": "queue",
                                "key": "Stale",
                                "value": {},
                                "metadata": {"Source": "code"},
                            },
                        ],
                    },
                    f,
                )
            with open(FILE, "w") as f:
                f.write(
                    "from uipath.resources import resource\n\n\nclass ProjectResources:\n"
                    '    threshold = resource.asset(name="InvoiceThreshold", folder_path="Finance/Shared", type="integer")\n'
                )
            result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})
            assert result.exit_code == 0, result.output
            assert "Updated" in result.output
            assert "bindings.json" in result.output
            assert [
                (r["resource"], r["key"]) for r in read_bindings()["resources"]
            ] == [
                ("mcpServer", "Legacy"),
                ("asset", "InvoiceThreshold.Finance/Shared"),
            ]
            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            ) as z:
                packaged = json.loads(z.read("content/bindings_v2.json"))
                assert "content/uipath_resources.py" in z.namelist()
            assert [r["key"] for r in packaged["resources"]] == [
                "Legacy",
                "InvoiceThreshold.Finance/Shared",
            ]
            assert packaged["resources"][1]["metadata"]["SubType"] == "integer"

    def test_pack_without_a_declarations_file_keeps_bindings_json(
        self, runner: CliRunner, temp_dir: str, project_details: ProjectDetails
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            _write_packable_project(project_details)
            bindings = {
                "version": "2.0",
                "resources": [{"resource": "queue", "key": "Hand", "value": {}}],
            }
            with open("bindings.json", "w") as f:
                json.dump(bindings, f, indent=4)
            result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})
            assert result.exit_code == 0, result.output
            assert read_bindings() == bindings

    def test_pack_stops_on_a_broken_declarations_file(
        self, runner: CliRunner, temp_dir: str, project_details: ProjectDetails
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            _write_packable_project(project_details)
            with open(FILE, "w") as f:
                f.write('class ProjectResources:\n    x = resource.queue(name="A"\n')
            result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})
            assert result.exit_code == 1
            assert "uipath_resources.py:2:" in result.output
            assert not os.path.exists(".uipath")

    def test_pack_stops_on_an_unreadable_declaration_and_keeps_the_bindings(
        self, runner: CliRunner, temp_dir: str, project_details: ProjectDetails
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            _write_packable_project(project_details)
            previous = {
                "version": "2.0",
                "resources": [
                    {
                        "resource": "queue",
                        "key": "Old",
                        "value": {},
                        "metadata": {"Source": "code"},
                    }
                ],
            }
            with open("bindings.json", "w") as f:
                json.dump(previous, f)
            with open(FILE, "w") as f:
                f.write(
                    "from uipath.resources import resource\n\n\nclass ProjectResources:\n    a = resource.queue(name=NAME)\n"
                )
            result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})
            assert result.exit_code == 1, result.output
            assert "bindings.json was not regenerated" in result.output
            assert (
                "uipath_resources.py:5: resource.queue() has a non-literal name"
                in result.output
            )
            assert read_bindings() == previous
            assert not os.path.exists(".uipath")

    def test_pack_drops_generated_bindings_once_the_declarations_file_is_gone(
        self, runner: CliRunner, temp_dir: str, project_details: ProjectDetails
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            _write_packable_project(project_details)
            with open("bindings.json", "w") as f:
                json.dump(
                    {
                        "$schema": "https://example/bindings",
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
                    },
                    f,
                )
            result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})
            assert result.exit_code == 0, result.output
            assert "generated bindings were dropped" in result.output
            document = read_bindings()
            assert [r["key"] for r in document["resources"]] == ["Hand"]
            assert document["$schema"] == "https://example/bindings"

    def test_push_regenerates_bindings_before_anything_else(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
        mock_env_vars: dict[str, str],
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            configure_env_vars(mock_env_vars)
            os.environ.pop("UIPATH_PROJECT_ID", None)
            _write_packable_project(project_details)
            with open(FILE, "w") as f:
                f.write(
                    "from uipath.resources import resource\n\n\nclass ProjectResources:\n"
                    '    review = resource.queue(name="Review")\n'
                )
            # The push stops at the missing project id, after the bindings were derived.
            result = runner.invoke(cli, ["push", "./", "--ignore-resources"])
            assert result.exit_code == 1, result.output
            assert "UIPATH_PROJECT_ID environment variable not found" in result.output
            assert [r["key"] for r in read_bindings()["resources"]] == ["Review"]


def _write_declarations_and_stale_bindings() -> None:
    with open(FILE, "w") as f:
        f.write(
            "from uipath.resources import resource\n\n\nclass ProjectResources:\n"
            '    review = resource.queue(name="Review")\n'
        )
    with open("bindings.json", "w") as f:
        json.dump({"version": "2.0", "resources": []}, f)


def _recording_studio_client(seen: list[list[str]]):
    """A Studio client whose override fetch records the bindings file as it is at that moment."""
    from unittest.mock import AsyncMock, Mock

    async def get_resource_overwrites() -> dict[str, Any]:
        seen.append([r["key"] for r in read_bindings()["resources"]])
        return {}

    client = Mock()
    client.get_resource_overwrites = AsyncMock(side_effect=get_resource_overwrites)
    return client


class TestOverridesRegeneration:
    def test_eval_regenerates_bindings_before_fetching_overrides(
        self, runner: CliRunner, temp_dir: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from contextlib import ExitStack
        from unittest.mock import patch

        from tests.cli.eval.test_eval_resource_overwrites import (
            _enter_base_patches,
            _make_mock_factory,
            _make_mock_runtime,
            _write_project_files,
        )

        monkeypatch.setenv("UIPATH_PROJECT_ID", "project-123")
        with runner.isolated_filesystem(temp_dir=temp_dir):
            _write_project_files()
            _write_declarations_and_stale_bindings()
            seen: list[list[str]] = []
            mock_runtime = _make_mock_runtime()
            with ExitStack() as stack:
                _enter_base_patches(stack, _make_mock_factory(mock_runtime))
                stack.enter_context(
                    patch(
                        "uipath._cli._evals._resource_overwrites.StudioClient",
                        return_value=_recording_studio_client(seen),
                    )
                )
                result = runner.invoke(cli, ["eval"])
            assert result.exit_code == 0, result.output
            assert seen == [["Review"]]

    def test_debug_regenerates_bindings_before_fetching_overrides(
        self, runner: CliRunner, temp_dir: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from contextlib import ExitStack
        from unittest.mock import AsyncMock, Mock, patch

        from uipath._cli.middlewares import MiddlewareResult

        monkeypatch.setenv("UIPATH_PROJECT_ID", "project-123")
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("entrypoint.py", "w") as f:
                f.write("def main(input): return {'result': 'success'}")
            with open("uipath.json", "w") as f:
                json.dump({"functions": {"main": "entrypoint.py:main"}}, f)
            _write_declarations_and_stale_bindings()
            seen: list[list[str]] = []

            mock_runtime = Mock()
            mock_runtime.dispose = AsyncMock()
            mock_runtime.get_schema = AsyncMock(return_value=Mock(metadata=None))
            mock_factory = Mock()
            mock_factory.new_runtime = AsyncMock(return_value=mock_runtime)
            mock_factory.get_settings = AsyncMock(
                return_value=Mock(trace_settings=None)
            )
            mock_factory.dispose = AsyncMock()
            mock_debug_runtime = Mock()
            mock_debug_runtime.dispose = AsyncMock()
            mock_mock_runtime = Mock()
            mock_mock_runtime.execute = AsyncMock(
                return_value=Mock(status="SUCCESSFUL", output={})
            )

            with ExitStack() as stack:
                stack.enter_context(
                    patch(
                        "uipath._cli.cli_debug.Middlewares.next",
                        return_value=MiddlewareResult(
                            should_continue=True,
                            info_message=None,
                            error_message=None,
                            should_include_stacktrace=False,
                        ),
                    )
                )
                stack.enter_context(
                    patch(
                        "uipath._cli.cli_debug.UiPathRuntimeFactoryRegistry.get",
                        return_value=mock_factory,
                    )
                )
                stack.enter_context(patch("uipath._cli.cli_debug.get_debug_bridge"))
                stack.enter_context(
                    patch(
                        "uipath._cli.cli_debug.UiPathDebugRuntime",
                        return_value=mock_debug_runtime,
                    )
                )
                stack.enter_context(
                    patch(
                        "uipath._cli.cli_debug.UiPathMockRuntime",
                        return_value=mock_mock_runtime,
                    )
                )
                stack.enter_context(
                    patch(
                        "uipath._cli.cli_debug.StudioClient",
                        return_value=_recording_studio_client(seen),
                    )
                )
                runner.invoke(cli, ["debug", "main", "{}"])
            assert seen == [["Review"]]
