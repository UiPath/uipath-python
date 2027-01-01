# type: ignore
import io
import json
import os
import zipfile
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from utils.project_details import ProjectDetails

import uipath._cli.cli_pack as cli_pack
from uipath._cli import cli
from uipath._cli.middlewares import MiddlewareResult
from uipath._cli.models.uipath_json_schema import RuntimeOptions, UiPathJsonConfig


def create_bindings_file(directory: str = "."):
    """Helper to create a default bindings.json file for tests."""
    bindings_content = {"version": "2.0", "resources": []}
    with open(os.path.join(directory, "bindings.json"), "w") as f:
        json.dump(bindings_content, f, indent=4)


def create_entry_points_file(entrypoint_type: str = "function", directory: str = "."):
    """Helper to create a default entry-points.json file for tests."""
    entry_points_content = {
        "$schema": "https://cloud.uipath.com/draft/2024-12/entry-point",
        "$id": "entry-points.json",
        "entryPoints": [
            {
                "filePath": "main",
                "uniqueId": "00000000-0000-0000-0000-000000000000",
                "type": entrypoint_type,
                "input": {
                    "type": "object",
                    "properties": {"input": {"type": "string"}},
                },
                "output": {"type": "string"},
            }
        ],
    }
    with open(os.path.join(directory, "entry-points.json"), "w") as f:
        json.dump(entry_points_content, f, indent=4)


def create_uipath_json(
    functions: dict[str, str] | None = None, pack_options: dict | None = None
):
    """Helper to create uipath.json with functions structure."""
    if functions is None:
        functions = {"main": "main.py:main"}

    config = {"functions": functions}
    if pack_options:
        config["packOptions"] = pack_options

    return config


class TestPack:
    """Test pack command."""

    def test_pack_project_creation(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test project packing scenarios."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create necessary files for packing
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()

            # Mock middleware and run init to generate entry-points.json
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0
            assert os.path.exists(
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )

    def test_pyproject_missing_description(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test project packing scenarios."""
        project_details.description = None
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert (
                "pyproject.toml is missing the required field: project.description."
                in result.output
            )

    def test_pyproject_missing_authors(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test project packing scenarios."""
        project_details.authors = None
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert (
                """Project authors cannot be empty. Please specify authors in pyproject.toml:\n    authors = [{ name = "John Doe" }]"""
                in result.output
            )

    def test_pyproject_missing_requires_python(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        project_details.requires_python = None
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert (
                "'requires-python' field cannot be empty. Please specify it in pyproject.toml"
                in result.output
            )

    def test_pyproject_missing_project_name(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        project_details.name = ""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert (
                "Project name cannot be empty. Please specify a name in pyproject.toml."
                in result.output
            )

    def test_pyproject_invalid_name(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        project_details.name = "project < name"
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert """Project name contains invalid character: '<'""" in result.output

    def test_pyproject_invalid_description(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        project_details.description = "invalid project description &"
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert (
                """Project description contains invalid character: '&'"""
                in result.output
            )

    def test_pack_without_uipath_json(
        self, runner: CliRunner, temp_dir: str, project_details: ProjectDetails
    ) -> None:
        """Test packing when uipath.json is missing."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            create_bindings_file()
            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert (
                "uipath.json not found. Please run `uipath init` in the project directory."
                in result.output
            )

    def test_pack_without_pyproject_toml(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test packing when pyproject.toml is missing."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            create_bindings_file()
            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 1
            assert "pyproject.toml not found" in result.output

    def test_include_file_extensions(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test generating operate.json and its content."""
        xml_file_name = "test.xml"
        sh_file_name = "test.sh"
        md_file_name = "README.md"
        binary_file_name = "script.exe"
        binary_file_not_included = "report.xlsx"

        # Binary content for the exe file (simulating a simple executable)
        binary_content = b"\x4d\x5a\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00\xb8\x00\x00\x00\x00\x00\x00\x00\x40\x00\x00\x00\x00\x00\x00\x00"

        pack_options = {"fileExtensionsIncluded": [".xml", ".exe"]}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            with open(xml_file_name, "w") as f:
                f.write("<root><child>text</child></root>")
            with open(sh_file_name, "w") as f:
                f.write("#bin/sh\n echo 1")
            with open(md_file_name, "w") as f:
                f.write(".md file content")
            with open(binary_file_name, "wb") as f:  # Write binary file
                f.write(binary_content)
            with open(binary_file_not_included, "w") as f:
                f.write("---")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0
            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                assert f"content/{xml_file_name}" in z.namelist()
                assert f"content/{sh_file_name}" not in z.namelist()
                assert f"content/{md_file_name}" in z.namelist()
                assert f"content/{binary_file_not_included}" not in z.namelist()
                assert f"content/{binary_file_name}" in z.namelist()
                assert "content/pyproject.toml" in z.namelist()
                # Verify binary content is not corrupted
                extracted_binary_content = z.read(f"content/{binary_file_name}")
                assert extracted_binary_content == binary_content, (
                    "Binary file content was corrupted during packing"
                )

    def test_include_wheel_file_not_corrupted(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that .whl files included via packOptions are packed byte-for-byte.

        A .whl file is itself a zip archive full of arbitrary binary bytes. If it
        is not recognized as binary by the packager, it gets round-tripped through
        a text decode/encode (latin-1 -> UTF-8), which corrupts any byte >= 0x80
        and produces an invalid zip file at runtime.
        """
        wheel_file_name = "example_pkg-1.0.0-py3-none-any.whl"

        # Minimal valid zip (wheel) content, deliberately containing high bytes
        # (0x80-0xff) that would be mangled by a latin-1 -> UTF-8 round trip.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as wheel_zip:
            wheel_zip.writestr("example_pkg/__init__.py", bytes(range(256)) * 4)
        wheel_bytes = buf.getvalue()

        pack_options = {"fileExtensionsIncluded": [".whl"]}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            with open(wheel_file_name, "wb") as f:
                f.write(wheel_bytes)

            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0
            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                assert f"content/{wheel_file_name}" in z.namelist()
                extracted_wheel_bytes = z.read(f"content/{wheel_file_name}")
                assert extracted_wheel_bytes == wheel_bytes, (
                    ".whl file content was corrupted during packing"
                )

    def test_include_files(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test generating operate.json and its content."""
        file_to_add = "file_to_add.xml"
        random_file = "random_file.xml"
        pack_options = {"filesIncluded": [file_to_add]}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            with open(file_to_add, "w") as f:
                f.write("<root><child>text</child></root>")
            with open(random_file, "w") as f:
                f.write("<root><child>text</child></root>")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0
            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                assert f"content/{file_to_add}" in z.namelist()
                assert f"content/{random_file}" not in z.namelist()

    def test_include_subdir_files(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test generating operate.json and its content."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            os.mkdir("subdir")
            with open("subdir/should_be_included.py", "w") as f:
                f.write('print("This file should be included in the .nupkg")')

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0
            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                assert "content/subdir/should_be_included.py" in z.namelist()

    def test_successful_pack(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test error handling in pack command."""
        functions = {"agent1": "agent1.py:main", "agent2": "agent2.py:execute"}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(functions), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())

            # Create function files
            with open("agent1.py", "w") as f:
                f.write("def main(input): return input")
            with open("agent2.py", "w") as f:
                f.write("def execute(input): return input")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0
            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                assert result.exit_code == 0
                assert "content/agent1.py" in z.namelist()
                assert "content/agent2.py" in z.namelist()
                assert "Packaging project" in result.output
                assert f"Name       : {project_details.name}" in result.output
                assert f"Version    : {project_details.version}" in result.output
                assert f"Description: {project_details.description}" in result.output
                authors_dict = {
                    author["name"]: author for author in project_details.authors
                }
                assert f"Authors    : {', '.join(authors_dict.keys())}" in result.output
                assert "Project successfully packaged." in result.output

    def test_dependencies_version_formats(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that all dependency version formats are parsed correctly and included in operate.json."""

        # Update project details with comprehensive dependency examples
        project_details.dependencies = [
            # Simple package name
            "click",
            # Single version constraints
            "django>=4.0",
            "flask==2.3.0",
            "numpy>1.20.0",
            "pandas<=2.0.0",
            "scipy<1.11.0",
            "matplotlib~=3.5.0",
            "pytest!=7.1.0",
            # Complex version constraints
            "tensorflow>=2.10.0,<2.13.0",
            "torch>=1.12.0,<=1.13.1",
            # Package with extras
            "requests[security]>=2.28.0",
            "sqlalchemy[postgresql,mysql]>=1.4.0",
            # Environment markers (should be stripped)
            "pywin32>=227; sys_platform=='win32'",
            "uvloop>=0.17.0; python_version>='3.8' and sys_platform!='win32'",
            # Complex combination
            "cryptography[ssh]>=3.4.8,<4.0.0; python_version>='3.7'",
            # Edge cases
            "some-package_with.dots_and-dashes>=1.0.0",
            "CamelCasePackage==2.1.0",
        ]

        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create necessary files
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            # Run pack command
            result = runner.invoke(cli, ["pack", "./"], env={})

            # Assert pack was successful
            assert result.exit_code == 0, f"Pack failed with output: {result.output}"
            assert "Project successfully packaged." in result.output

            # Verify package was created
            package_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            assert os.path.exists(package_path)

            # Extract and verify operate.json content
            with zipfile.ZipFile(package_path, "r") as z:
                # Read operate.json
                operate_content = z.read("content/operate.json").decode("utf-8")
                operate_data = json.loads(operate_content)

                # Verify dependencies exist in operate.json
                assert "dependencies" in operate_data, (
                    "Dependencies should be present in operate.json"
                )

                dependencies = operate_data["dependencies"]

                # Expected parsed dependencies (name -> version_spec)
                expected_dependencies = {
                    # Simple package name
                    "click": "*",
                    # Single version constraints
                    "django": ">=4.0",
                    "flask": "==2.3.0",
                    "numpy": ">1.20.0",
                    "pandas": "<=2.0.0",
                    "scipy": "<1.11.0",
                    "matplotlib": "~=3.5.0",
                    "pytest": "!=7.1.0",
                    # Complex version constraints
                    "tensorflow": ">=2.10.0,<2.13.0",
                    "torch": ">=1.12.0,<=1.13.1",
                    # Package with extras (extras should be stripped)
                    "requests": ">=2.28.0",
                    "sqlalchemy": ">=1.4.0",
                    # Environment markers (markers should be stripped)
                    "pywin32": ">=227",
                    "uvloop": ">=0.17.0",
                    # Complex combination (extras and markers stripped)
                    "cryptography": ">=3.4.8,<4.0.0",
                    # Edge cases
                    "some-package_with.dots_and-dashes": ">=1.0.0",
                    "CamelCasePackage": "==2.1.0",
                }

                # Verify all expected dependencies are present
                for package_name, expected_version in expected_dependencies.items():
                    assert package_name in dependencies, (
                        f"Package '{package_name}' should be in dependencies"
                    )
                    actual_version = dependencies[package_name]
                    assert actual_version == expected_version, (
                        f"Package '{package_name}' should have version '{expected_version}', "
                        f"but got '{actual_version}'"
                    )

                # Verify no unexpected dependencies
                for package_name in dependencies:
                    assert package_name in expected_dependencies, (
                        f"Unexpected package '{package_name}' found in dependencies"
                    )

                # Verify specific edge cases
                assert len(dependencies) == len(expected_dependencies), (
                    f"Expected {len(expected_dependencies)} dependencies, "
                    f"but got {len(dependencies)}"
                )

                # Test that environment markers were properly stripped
                assert "pywin32" in dependencies
                assert dependencies["pywin32"] == ">=227"

                # Test that extras were properly stripped but version preserved
                assert "sqlalchemy" in dependencies
                assert dependencies["sqlalchemy"] == ">=1.4.0"

                # Test complex version constraints are preserved
                assert "tensorflow" in dependencies
                assert dependencies["tensorflow"] == ">=2.10.0,<2.13.0"

                # Verify operate.json structure is still correct
                assert (
                    operate_data["$schema"]
                    == "https://cloud.uipath.com/draft/2024-12/entry-point"
                )
                assert "projectId" in operate_data
                assert operate_data["targetRuntime"] == "python"
                assert operate_data["targetFramework"] == "Portable"

    def test_nupkg_contains_all_necessary_files(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        functions = {"agent1": "agent1.py:main", "agent2": "agent2.py:execute"}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(functions), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("uv.lock", "w") as f:
                f.write("# uv.lock content")

            # Create function files
            with open("agent1.py", "w") as f:
                f.write("def main(input): return input")
            with open("agent2.py", "w") as f:
                f.write("def execute(input): return input")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            assert os.path.exists(nupkg_path)

            # List of expected files in the package
            expected_files = [
                "content/uipath.json",
                "content/pyproject.toml",
                "content/operate.json",
                "content/entry-points.json",
                "content/bindings_v2.json",
                "content/uv.lock",
                "content/agent1.py",
                "content/agent2.py",
            ]

            with zipfile.ZipFile(nupkg_path, "r") as z:
                actual_files = set(z.namelist())
                for expected in expected_files:
                    assert expected in actual_files, f"Missing {expected} in nupkg"

    def test_no_uv_lock_with_nolock(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("uv.lock", "w") as f:
                f.write("# uv.lock content")
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})
            assert result.exit_code == 0

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            assert os.path.exists(nupkg_path)

            with zipfile.ZipFile(nupkg_path, "r") as z:
                actual_files = set(z.namelist())
                assert "content/uv.lock" not in actual_files, (
                    "uv.lock should not be in nupkg when --nolock is used"
                )

    def _write_project_without_lock(self, project_details: ProjectDetails) -> None:
        with open("uipath.json", "w") as f:
            json.dump(create_uipath_json(), f)
        with open("pyproject.toml", "w") as f:
            f.write(project_details.to_toml())
        with open("main.py", "w") as f:
            f.write("def main(input): return input")
        assert not os.path.exists("uv.lock")

    def _init_project(self, runner: CliRunner) -> None:
        with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
            mock_middleware.return_value = MiddlewareResult(should_continue=True)
            init_result = runner.invoke(cli, ["init"], env={})
            assert init_result.exit_code == 0

    def test_pack_ships_generated_uv_lock_without_writing_it_to_disk(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """A project without a uv.lock gets one in the package only.

        Developers who use another package manager locally never find a
        uv.lock in their working tree, while the robot still installs with
        'uv sync --locked'.
        """

        def fake_uv_lock(directory: str) -> bool:
            # uv writes the lock next to pyproject.toml; that is what gets moved out.
            with open(os.path.join(directory, "uv.lock"), "w") as f:
                f.write("# generated by uv lock")
            return True

        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._write_project_without_lock(project_details)
            self._init_project(runner)

            with patch(
                "uipath._cli._utils._uv_helpers.run_uv_lock", side_effect=fake_uv_lock
            ) as run_uv_lock:
                result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0, result.output
            run_uv_lock.assert_called_once_with("./")
            assert not os.path.exists("uv.lock"), "pack must not leave uv.lock behind"

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                assert z.namelist().count("content/uv.lock") == 1
                assert z.read("content/uv.lock") == b"# generated by uv lock"

    def test_pack_refreshes_an_existing_uv_lock_in_place(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """A project that keeps its own uv.lock gets it refreshed and shipped."""

        def fake_uv_lock(directory: str) -> bool:
            with open(os.path.join(directory, "uv.lock"), "w") as f:
                f.write("# refreshed")
            return True

        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._write_project_without_lock(project_details)
            with open("uv.lock", "w") as f:
                f.write("# stale")
            self._init_project(runner)

            with patch(
                "uipath._cli._utils._uv_helpers.run_uv_lock", side_effect=fake_uv_lock
            ) as run_uv_lock:
                result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0, result.output
            run_uv_lock.assert_called_once_with("./")
            with open("uv.lock") as f:
                assert f.read() == "# refreshed"

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                assert z.namelist().count("content/uv.lock") == 1
                assert z.read("content/uv.lock") == b"# refreshed"

    def test_pack_nolock_does_not_create_uv_lock(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """--nolock is the opt-out: no uv lock call and no uv.lock in the package."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._write_project_without_lock(project_details)
            self._init_project(runner)

            with patch("uipath._cli._utils._uv_helpers.run_uv_lock") as run_uv_lock:
                result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})

            assert result.exit_code == 0, result.output
            run_uv_lock.assert_not_called()
            assert not os.path.exists("uv.lock")

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                assert "content/uv.lock" not in z.namelist()

    def test_pack_warns_and_continues_when_uv_is_missing(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Without uv the package still builds, but the user is told what it costs."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._write_project_without_lock(project_details)
            self._init_project(runner)

            with (
                patch(
                    "uipath._cli._utils._uv_helpers.is_uv_available",
                    return_value=False,
                ),
                patch("uipath._cli._utils._uv_helpers.run_uv_lock") as run_uv_lock,
            ):
                result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0, result.output
            run_uv_lock.assert_not_called()
            assert "uv not found" in result.output
            assert "without uv.lock" in result.output

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            assert os.path.exists(nupkg_path)
            with zipfile.ZipFile(nupkg_path, "r") as z:
                assert "content/uv.lock" not in z.namelist()

    @pytest.mark.parametrize(
        "pack_options",
        [
            {"filesExcluded": ["uv.lock"]},
            {"includeUvLock": False},
        ],
        ids=["filesExcluded", "includeUvLock-false"],
    )
    @pytest.mark.parametrize("local_lock", [False, True], ids=["clean", "with-lock"])
    def test_pack_opt_out_applies_before_the_lock_is_generated(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
        pack_options: dict,
        local_lock: bool,
    ) -> None:
        """An opt-out in uipath.json yields the same package with or without a local uv.lock."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            if local_lock:
                with open("uv.lock", "w") as f:
                    f.write("# local lock")
            self._init_project(runner)

            with patch("uipath._cli._utils._uv_helpers.run_uv_lock") as run_uv_lock:
                result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0, result.output
            run_uv_lock.assert_not_called()
            assert os.path.exists("uv.lock") is local_lock

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                assert "content/uv.lock" not in z.namelist()

    def test_pack_ships_uv_toml_with_the_lock(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """uv.toml shapes the lock and the robot validates against it, so it ships too."""

        def fake_uv_lock(directory: str) -> bool:
            with open(os.path.join(directory, "uv.lock"), "w") as f:
                f.write("# generated by uv lock")
            return True

        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._write_project_without_lock(project_details)
            with open("uv.toml", "w") as f:
                f.write('exclude-newer = "2024-01-01T00:00:00Z"\n')
            self._init_project(runner)

            with patch(
                "uipath._cli._utils._uv_helpers.run_uv_lock", side_effect=fake_uv_lock
            ):
                result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0, result.output
            assert "Packaging uv.toml" in result.output

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                names = z.namelist()
                assert "content/uv.lock" in names
                assert "content/uv.toml" in names

            result = runner.invoke(cli, ["pack", "./", "--nolock"], env={})
            assert result.exit_code == 0, result.output
            with zipfile.ZipFile(nupkg_path, "r") as z:
                names = z.namelist()
                assert "content/uv.lock" not in names
                assert "content/uv.toml" not in names

    def test_pack_refuses_a_uv_toml_that_carries_credentials(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Credentials in an index URL must not leave the machine inside the package."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._write_project_without_lock(project_details)
            with open("uv.toml", "w") as f:
                f.write(
                    "[[index]]\n"
                    'name = "private"\n'
                    'url = "https://svc:s3cret-token@feed.example.com/simple"\n'
                )
            self._init_project(runner)

            with patch("uipath._cli._utils._uv_helpers.run_uv_lock", return_value=True):
                result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 1
            assert "uv.toml carries credentials" in result.output
            assert "https://***@feed.example.com/simple" in result.output
            assert "s3cret-token" not in result.output
            assert "packOptions.filesExcluded" in result.output
            assert not os.path.exists(
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )

    def test_files_excluded(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that files mentioned in filesExcluded are excluded from the package."""
        json_file_to_exclude = "config.json"
        json_file_to_include = "other.json"

        pack_options = {"filesExcluded": [json_file_to_exclude]}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Create files - .json files are included by default
            with open(json_file_to_exclude, "w") as f:
                f.write('{"should": "be excluded"}')
            with open(json_file_to_include, "w") as f:
                f.write('{"should": "be included"}')

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                # Excluded file should not be present
                assert f"content/{json_file_to_exclude}" not in z.namelist()
                # Other JSON file should still be present
                assert f"content/{json_file_to_include}" in z.namelist()

    def test_files_excluded_takes_precedence_over_included(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that filesExcluded takes precedence over filesIncluded."""
        conflicting_file = "conflicting.txt"

        pack_options = {
            "filesIncluded": [conflicting_file],
            "filesExcluded": [conflicting_file],
        }

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Create the conflicting file
            with open(conflicting_file, "w") as f:
                f.write("This file should be excluded despite being in filesIncluded")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                # File should be excluded (exclusion takes precedence)
                assert f"content/{conflicting_file}" not in z.namelist()

    def test_filename_vs_path_exclusion(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that filename exclusion only affects root directory, path exclusion affects specific paths."""
        pack_options = {"filesExcluded": ["config.json", "subdir2/settings.json"]}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Create directories
            os.mkdir("subdir1")
            os.mkdir("subdir2")

            # Create files with same names in different locations
            with open("config.json", "w") as f:  # Root - should be excluded
                f.write('{"root": "config"}')
            with open("subdir1/config.json", "w") as f:  # Subdir - should be included
                f.write('{"subdir1": "config"}')
            with open("subdir2/config.json", "w") as f:  # Subdir - should be included
                f.write('{"subdir2": "config"}')

            with open("settings.json", "w") as f:  # Root - should be included
                f.write('{"root": "settings"}')
            with open("subdir1/settings.json", "w") as f:  # Subdir - should be included
                f.write('{"subdir1": "settings"}')
            with open(
                "subdir2/settings.json", "w"
            ) as f:  # Specific path - should be excluded
                f.write('{"subdir2": "settings"}')

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                # Filename exclusion: only affects root directory
                assert "content/config.json" not in z.namelist()  # Root excluded
                assert "content/subdir1/config.json" in z.namelist()  # Subdir included
                assert "content/subdir2/config.json" in z.namelist()  # Subdir included

                # Path exclusion: only affects specific path
                assert "content/settings.json" in z.namelist()  # Root included
                assert (
                    "content/subdir1/settings.json" in z.namelist()
                )  # Different path included
                assert (
                    "content/subdir2/settings.json" not in z.namelist()
                )  # Specific path excluded

    def test_filename_vs_path_inclusion(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that filename inclusion only affects root directory, path inclusion affects specific paths."""
        pack_options = {"filesIncluded": ["data.txt", "subdir1/config.txt"]}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Create directories
            os.mkdir("subdir1")
            os.mkdir("subdir2")

            # Create .txt files (not included by default extension)
            with open("data.txt", "w") as f:  # Root - should be included by filename
                f.write("root data")
            with open("subdir1/data.txt", "w") as f:  # Subdir - should NOT be included
                f.write("subdir1 data")
            with open(
                "subdir2/data.txt", "w"
            ) as f:  # Different subdir - should NOT be included
                f.write("subdir2 data")

            with open("config.txt", "w") as f:  # Root - should NOT be included
                f.write("root config")
            with open(
                "subdir1/config.txt", "w"
            ) as f:  # Specific path - should be included
                f.write("subdir1 config")
            with open(
                "subdir2/config.txt", "w"
            ) as f:  # Different path - should NOT be included
                f.write("subdir2 config")

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                # Filename inclusion: only affects root directory
                assert "content/data.txt" in z.namelist()  # Root included
                assert (
                    "content/subdir1/data.txt" not in z.namelist()
                )  # Subdir not included
                assert (
                    "content/subdir2/data.txt" not in z.namelist()
                )  # Subdir not included

                # Path inclusion: only affects specific path
                assert "content/config.txt" not in z.namelist()  # Root not included
                assert (
                    "content/subdir1/config.txt" in z.namelist()
                )  # Specific path included
                assert (
                    "content/subdir2/config.txt" not in z.namelist()
                )  # Different path not included

    def test_directory_name_vs_path_exclusion(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that directory exclusion by name only affects root level, by path affects specific paths."""
        pack_options = {"directoriesExcluded": ["temp", "tests/old"]}

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(pack_options=pack_options), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Create directory structure
            os.makedirs("temp")  # Root level - should be excluded
            os.makedirs("src/temp")  # Nested - should be included
            os.makedirs("tests/old")  # Specific path - should be excluded
            os.makedirs("tests/new")  # Different path - should be included
            os.makedirs("old")  # Root level - should be included

            # Create JSON files in each directory (included by default)
            with open("temp/config.json", "w") as f:
                f.write('{"location": "root temp"}')
            with open("src/temp/config.json", "w") as f:
                f.write('{"location": "src temp"}')
            with open("tests/old/config.json", "w") as f:
                f.write('{"location": "tests old"}')
            with open("tests/new/config.json", "w") as f:
                f.write('{"location": "tests new"}')
            with open("old/config.json", "w") as f:
                f.write('{"location": "root old"}')

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                # Directory name exclusion: only affects root level
                assert (
                    "content/temp/config.json" not in z.namelist()
                )  # Root temp excluded
                assert (
                    "content/src/temp/config.json" in z.namelist()
                )  # Nested temp included

                # Directory path exclusion: only affects specific path
                assert (
                    "content/tests/old/config.json" not in z.namelist()
                )  # Specific path excluded
                assert (
                    "content/tests/new/config.json" in z.namelist()
                )  # Different path included
                assert "content/old/config.json" in z.namelist()  # Root old included

    def test_bindings_v2_naming_in_nupkg(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that bindings.json is named bindings_v2.json in the .nupkg."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create necessary files for packing
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            # Create bindings.json with some test resources
            bindings_content = {
                "version": "2.0",
                "resources": [
                    {
                        "resource": "asset",
                        "key": "test-asset",
                        "value": {
                            "name": {
                                "defaultValue": "test-asset",
                                "isExpression": False,
                                "displayName": "Asset Name",
                            }
                        },
                        "metadata": {
                            "BindingsVersion": "2.2",
                            "ActivityName": "retrieve",
                        },
                    }
                ],
            }
            with open("bindings.json", "w") as f:
                json.dump(bindings_content, f, indent=4)

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            assert os.path.exists(nupkg_path)

            with zipfile.ZipFile(nupkg_path, "r") as z:
                # Verify bindings file is named bindings_v2.json in the package
                assert "content/bindings_v2.json" in z.namelist()

                # Verify the content is correct
                bindings_v2_content = z.read("content/bindings_v2.json").decode("utf-8")
                bindings_v2_data = json.loads(bindings_v2_content)

                assert bindings_v2_data["version"] == "2.0"
                assert len(bindings_v2_data["resources"]) == 1
                assert bindings_v2_data["resources"][0]["resource"] == "asset"
                assert bindings_v2_data["resources"][0]["key"] == "test-asset"

    def test_bindings_v2_omits_missing_display_name_in_nupkg(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """A binding value without displayName is packed without a null displayName."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            bindings_content = {
                "version": "2.0",
                "resources": [
                    {
                        "resource": "trigger",
                        "key": "EventTrigger",
                        "value": {
                            "ConnectionId": {
                                "defaultValue": "conn-1",
                                "isExpression": False,
                            }
                        },
                    }
                ],
            }
            with open("bindings.json", "w") as f:
                json.dump(bindings_content, f, indent=4)

            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                bindings_v2_data = json.loads(
                    z.read("content/bindings_v2.json").decode("utf-8")
                )
            value = bindings_v2_data["resources"][0]["value"]["ConnectionId"]
            assert "displayName" not in value

    def test_evals_and_evaluations_directories_excluded(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that evals and evaluations directories are excluded from the nupkg."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")

            os.makedirs("evals")
            os.makedirs("evaluations")
            os.makedirs("other_dir")

            with open("evals/test_eval.json", "w") as f:
                f.write('{"eval": "data"}')
            with open("evaluations/test_evaluation.json", "w") as f:
                f.write('{"evaluation": "data"}')
            with open("other_dir/included.json", "w") as f:
                f.write('{"should": "be included"}')

            # Mock middleware and run init
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            assert os.path.exists(nupkg_path)

            with zipfile.ZipFile(nupkg_path, "r") as z:
                assert "content/evals/test_eval.json" not in z.namelist()
                assert "content/evaluations/test_evaluation.json" not in z.namelist()
                assert "content/other_dir/included.json" in z.namelist()

    def test_generate_operate_file(self, runner: CliRunner, temp_dir: str) -> None:
        """Test generating operate.json from entry-points."""
        from uipath._cli.models.runtime_schema import EntryPoint

        with runner.isolated_filesystem(temp_dir=temp_dir):
            create_bindings_file()

            entrypoints = [
                EntryPoint(
                    filePath="agent1.py",
                    uniqueId="agent1-id",
                    type="agent",
                    input={"type": "object", "properties": {}},
                    output={"type": "object", "properties": {}},
                )
            ]

            config = UiPathJsonConfig(
                runtimeOptions=RuntimeOptions(is_conversational=False),
                id="00000000-0000-0000-0000-000000000001",
            )
            operate_data = cli_pack.generate_operate_file(entrypoints, config)

            assert (
                operate_data["$schema"]
                == "https://cloud.uipath.com/draft/2024-12/entry-point"
            )
            assert operate_data["projectId"] == "00000000-0000-0000-0000-000000000001"
            assert operate_data["main"] == "agent1.py"
            assert operate_data["contentType"] == "agent"
            assert operate_data["targetFramework"] == "Portable"
            assert operate_data["targetRuntime"] == "python"
            assert operate_data["runtimeOptions"] == {
                "requiresUserInteraction": False,
                "isAttended": False,
                "isConversational": False,
            }
            assert "internalAttributes" not in operate_data

    @pytest.mark.parametrize(
        "internal_attributes, expected",
        [
            (
                {"models": "model1@1.0.1, model2", "other": "x"},
                {"models": "model1@1.0.1, model2", "other": "x"},
            ),
            ({}, None),
        ],
    )
    def test_generate_operate_file_copies_internal_attributes(
        self,
        internal_attributes: dict[str, str],
        expected: dict[str, str] | None,
    ) -> None:
        from uipath._cli.models.runtime_schema import EntryPoint

        entrypoints = [
            EntryPoint(
                filePath="agent1.py",
                uniqueId="agent1-id",
                type="agent",
                input={"type": "object", "properties": {}},
                output={"type": "object", "properties": {}},
            )
        ]
        config = UiPathJsonConfig.model_validate(
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "internalAttributes": internal_attributes,
            }
        )

        operate_data = cli_pack.generate_operate_file(entrypoints, config)

        assert operate_data.get("internalAttributes") == expected

    @pytest.mark.parametrize(
        "internal_attributes",
        [{"models": 3}, {"other": None}, {"other": {"a": "b"}}, ["models"]],
    )
    def test_internal_attributes_that_are_not_strings_are_refused(
        self, internal_attributes
    ) -> None:
        with pytest.raises(ValidationError, match="internalAttributes"):
            UiPathJsonConfig.model_validate({"internalAttributes": internal_attributes})

    def test_pack_fails_with_the_reasons_when_uipath_json_is_not_valid(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            config = create_uipath_json()
            config["internalAttributes"] = {"models": 3}
            with open("uipath.json", "w") as f:
                json.dump(config, f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 1
            assert (
                "uipath.json is not valid. "
                "internalAttributes.models: Input should be a valid string"
            ) in result.output
            assert "Traceback" not in result.output

    def test_pack_fails_with_the_reason_when_uipath_json_is_not_json(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                f.write('{"internalAttributes": {"models": "model1",}}')
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 1
            # The parser's own reason differs between Python versions.
            assert "uipath.json is not valid JSON. " in result.output
            assert not isinstance(result.exception, json.JSONDecodeError)

    def test_pack_writes_internal_attributes_to_operate_json(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        internal_attributes = {"models": "model1@1.0.1", "other": "x"}
        with runner.isolated_filesystem(temp_dir=temp_dir):
            config = create_uipath_json()
            config["internalAttributes"] = internal_attributes
            with open("uipath.json", "w") as f:
                json.dump(config, f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                operate_data = json.loads(z.read("content/operate.json"))
            assert operate_data["internalAttributes"] == internal_attributes

    def test_pack_uses_agent_id_as_project_id(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """operate.json projectId is sourced from uipath.json#id."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            config = create_uipath_json()
            config["id"] = "00000000-0000-0000-0000-000000000001"
            with open("uipath.json", "w") as f:
                json.dump(config, f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                operate_data = json.loads(z.read("content/operate.json"))
            assert operate_data["projectId"] == "00000000-0000-0000-0000-000000000001"

    def test_pack_fails_when_id_is_not_a_guid(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """pack fails when uipath.json#id is set but is not a valid GUID."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            config = create_uipath_json()
            config["id"] = "not-a-guid"
            with open("uipath.json", "w") as f:
                json.dump(config, f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code != 0
            assert "must be a valid GUID" in result.output

    def test_pack_falls_back_to_telemetry_project_key(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Without id, operate.json projectId falls back to the telemetry key."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # uipath.json deliberately has no id (legacy project).
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()
            create_entry_points_file()
            os.makedirs(".uipath", exist_ok=True)
            with open(os.path.join(".uipath", ".telemetry.json"), "w") as f:
                json.dump({"ProjectKey": "telemetry-fallback-key"}, f)

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg", "r"
            ) as z:
                operate_data = json.loads(z.read("content/operate.json"))
            assert operate_data["projectId"] == "telemetry-fallback-key"

    def test_pack_telemetry_fallback_from_outside_project_dir(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """The legacy telemetry fallback resolves against the packed directory, not CWD."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            os.makedirs("project")
            with open(os.path.join("project", "uipath.json"), "w") as f:
                json.dump(create_uipath_json(), f)
            with open(os.path.join("project", "pyproject.toml"), "w") as f:
                f.write(project_details.to_toml())
            with open(os.path.join("project", "main.py"), "w") as f:
                f.write("def main(input): return input")
            create_bindings_file(directory="project")
            create_entry_points_file(directory="project")
            os.makedirs(os.path.join("project", ".uipath"), exist_ok=True)
            with open(os.path.join("project", ".uipath", ".telemetry.json"), "w") as f:
                json.dump({"ProjectKey": "telemetry-fallback-key"}, f)

            result = runner.invoke(cli, ["pack", "./project"], env={})
            assert result.exit_code == 0

            # the package itself is written under the caller's CWD
            with zipfile.ZipFile(
                f".uipath/{project_details.name}.{project_details.version}.nupkg",
                "r",
            ) as z:
                operate_data = json.loads(z.read("content/operate.json"))
            assert operate_data["projectId"] == "telemetry-fallback-key"

    def test_generate_bindings_content(self, runner: CliRunner, temp_dir: str) -> None:
        """Test generating bindings content."""
        bindings_data = cli_pack.generate_bindings_content()

        assert bindings_data.version == "2.0"
        assert bindings_data.resources == []

    def test_generate_entrypoints_file(self, runner: CliRunner, temp_dir: str) -> None:
        """Test generating entry-points.json from entry-points structure."""
        from uipath._cli.models.runtime_schema import EntryPoint

        entrypoints = [
            EntryPoint(
                filePath="agent1.py",
                uniqueId="agent1-id",
                type="agent",
                input={"type": "object", "properties": {}},
                output={"type": "object", "properties": {}},
            ),
            EntryPoint(
                filePath="agent2.py",
                uniqueId="agent2-id",
                type="agent",
                input={"type": "object", "properties": {}},
                output={"type": "object", "properties": {}},
            ),
        ]

        entrypoints_data = cli_pack.generate_entrypoints_file(entrypoints)

        assert (
            entrypoints_data["$schema"]
            == "https://cloud.uipath.com/draft/2024-12/entry-point"
        )
        assert entrypoints_data["$id"] == "entry-points.json"
        assert len(entrypoints_data["entryPoints"]) == 2
        assert entrypoints_data["entryPoints"][0]["filePath"] == "agent1.py"
        assert entrypoints_data["entryPoints"][1]["filePath"] == "agent2.py"

    def test_package_descriptor_content(self, runner: CliRunner, temp_dir: str) -> None:
        """Test generating package-descriptor.json content."""
        from uipath._cli.models.runtime_schema import EntryPoint

        entrypoints = [
            EntryPoint(
                filePath="agent1.py",
                uniqueId="agent1-id",
                type="agent",
                input={"type": "object", "properties": {}},
                output={"type": "object", "properties": {}},
            ),
            EntryPoint(
                filePath="agent2.py",
                uniqueId="agent2-id",
                type="agent",
                input={"type": "object", "properties": {}},
                output={"type": "object", "properties": {}},
            ),
        ]

        expected_files = {
            "operate.json": "content/operate.json",
            "entry-points.json": "content/entry-points.json",
            "bindings.json": "content/bindings_v2.json",
            "agent1.py": "agent1.py",
            "agent2.py": "agent2.py",
        }

        content = cli_pack.generate_package_descriptor_content(entrypoints)

        assert (
            content["$schema"]
            == "https://cloud.uipath.com/draft/2024-12/package-descriptor"
        )
        assert len(content["files"]) == 5
        assert content["files"] == expected_files

    def test_is_conversational_in_operate_json(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that is_conversational is correctly placed in operate.json runtimeOptions."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create necessary files for packing
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_bindings_file()

            # Mock middleware and run init to generate entry-points.json
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            # Modify uipath.json to set is_conversational to true
            with open("uipath.json", "r") as f:
                config = json.load(f)

            # Add runtimeOptions with isConversational set to true
            config["runtimeOptions"] = {"isConversational": True}

            with open("uipath.json", "w") as f:
                json.dump(config, f, indent=2)

            # Run pack command
            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            # Extract and verify operate.json content
            package_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            assert os.path.exists(package_path)

            with zipfile.ZipFile(package_path, "r") as z:
                # Read operate.json
                operate_content = z.read("content/operate.json").decode("utf-8")
                operate_data = json.loads(operate_content)

                # Verify runtimeOptions exists
                assert "runtimeOptions" in operate_data, (
                    "runtimeOptions should be present in operate.json"
                )

                # Verify isConversational is present and set to true
                assert "isConversational" in operate_data["runtimeOptions"], (
                    "isConversational should be present in runtimeOptions"
                )
                assert operate_data["runtimeOptions"]["isConversational"] is True, (
                    "isConversational should be set to true"
                )

                # Verify default runtimeOptions fields are still present
                assert (
                    operate_data["runtimeOptions"]["requiresUserInteraction"] is False
                )
                assert operate_data["runtimeOptions"]["isAttended"] is False

    def test_pack_warns_mixed_entrypoint_types(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that pack warns when there are mixed entrypoint types."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("agent.py", "w") as f:
                f.write("def agent_main(input: str) -> str: return input")
            with open("func.py", "w") as f:
                f.write("def func_main(input: str) -> str: return input")

            uipath_config = {
                "agents": {"my_agent": "agent.py:agent_main"},
                "functions": {"my_func": "func.py:func_main"},
            }
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            create_bindings_file()

            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                init_result = runner.invoke(cli, ["init"], env={})
                assert init_result.exit_code == 0

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0
            assert "Mixed entrypoint types detected: [" in result.output
            assert (
                "We recommend using a single type for all entrypoints" in result.output
            )


class TestPackMetadataConflicts:
    """Test that project files cannot shadow generated package metadata."""

    def _setup_project(self, project_details: ProjectDetails, pack_options=None):
        with open("uipath.json", "w") as f:
            json.dump(create_uipath_json(pack_options=pack_options), f)
        with open("pyproject.toml", "w") as f:
            f.write(project_details.to_toml())
        with open("main.py", "w") as f:
            f.write("def main(input): return input")
        create_bindings_file()
        create_entry_points_file()

    @pytest.mark.parametrize(
        "conflicting_file",
        ["operate.json", "package-descriptor.json", "bindings_v2.json"],
    )
    def test_pack_fails_when_metadata_file_exists_in_project(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
        conflicting_file: str,
    ) -> None:
        """Test that a project file named like generated metadata blocks packing."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._setup_project(project_details)
            with open(conflicting_file, "w") as f:
                json.dump({"stale": True}, f)

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 1
            assert "These project files clash with generated package metadata:" in (
                result.output
            )
            assert f"- {conflicting_file}" in result.output
            assert "packOptions.filesExcluded" in result.output
            assert "specs/uipath.spec.md#4-packoptions" in result.output
            assert not os.path.exists(
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )

    def test_pack_reports_all_conflicting_files(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that every conflicting file is listed, not just the first one."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._setup_project(project_details)
            for conflicting_file in ("operate.json", "package-descriptor.json"):
                with open(conflicting_file, "w") as f:
                    json.dump({}, f)

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 1
            assert "- operate.json" in result.output
            assert "- package-descriptor.json" in result.output

    def test_pack_conflict_detection_is_case_insensitive(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that a case variant is rejected, since extraction is case-insensitive."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._setup_project(project_details)
            with open("Operate.json", "w") as f:
                json.dump({}, f)

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 1
            assert "- Operate.json" in result.output

    def test_pack_allows_metadata_names_in_subdirectories(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that the same file name below the project root is not a conflict."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._setup_project(project_details)
            os.makedirs("fixtures")
            with open(os.path.join("fixtures", "operate.json"), "w") as f:
                json.dump({"fixture": True}, f)

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0
            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                names = z.namelist()
                assert "content/fixtures/operate.json" in names
                assert names.count("content/operate.json") == 1

    def test_pack_succeeds_when_conflicting_file_is_excluded(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that packOptions.filesExcluded resolves the conflict."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._setup_project(
                project_details, pack_options={"filesExcluded": ["operate.json"]}
            )
            with open("operate.json", "w") as f:
                json.dump({"stale": True}, f)

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0
            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                names = z.namelist()
                assert names.count("content/operate.json") == 1
                assert json.loads(z.read("content/operate.json")) != {"stale": True}

    def test_nupkg_has_no_duplicate_entries(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that a packed project never contains duplicate archive entries."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._setup_project(project_details)

            result = runner.invoke(cli, ["pack", "./"], env={})
            assert result.exit_code == 0

            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                names = z.namelist()
                assert len(names) == len(set(names))

    def test_pack_without_bindings_file(
        self,
        runner: CliRunner,
        temp_dir: str,
        project_details: ProjectDetails,
    ) -> None:
        """Test that packing works when bindings.json is absent."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("uipath.json", "w") as f:
                json.dump(create_uipath_json(), f)
            with open("pyproject.toml", "w") as f:
                f.write(project_details.to_toml())
            with open("main.py", "w") as f:
                f.write("def main(input): return input")
            create_entry_points_file()

            result = runner.invoke(cli, ["pack", "./"], env={})

            assert result.exit_code == 0, result.output
            nupkg_path = (
                f".uipath/{project_details.name}.{project_details.version}.nupkg"
            )
            with zipfile.ZipFile(nupkg_path, "r") as z:
                assert "content/bindings_v2.json" not in z.namelist()
