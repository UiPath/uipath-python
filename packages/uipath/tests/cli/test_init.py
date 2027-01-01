import json
import os
import uuid
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from uipath._cli import cli
from uipath._cli.middlewares import MiddlewareResult


class TestInit:
    def _generate_pyproject(self, project_name: str | None = None):
        with open("pyproject.toml", "w") as f:
            f.write(
                f'[project]\nname = "{project_name if project_name else "test-project"}"\nversion = "0.1.0"\n'
                'description = "Test"\nauthors = [{name = "Test"}]\n'
                'requires-python = ">=3.11"\n'
            )

    def test_init_env_file_creation(self, runner: CliRunner, temp_dir: str) -> None:
        """Test .env file creation scenarios."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()
            # Test creation of new .env
            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert "Created '.env' file" in result.output

            assert os.path.exists(".env")

            # Test existing .env isn't overwritten
            original_content = "EXISTING=CONFIG"
            with open(".env", "w") as f:
                f.write(original_content)

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            with open(".env", "r") as f:
                assert f.read() == original_content

    def test_init_creates_empty_uipath_json(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init creates an empty uipath.json with functions structure."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()
            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert os.path.exists("uipath.json")
            assert "Created 'uipath.json' file" in result.output

            # Verify uipath.json has correct empty structure
            with open("uipath.json", "r") as f:
                config = json.load(f)
                assert "functions" in config
                assert isinstance(config["functions"], dict)
                assert len(config["functions"]) == 0

    def test_init_mints_agent_id_in_uipath_json(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """init writes a valid id into a newly created uipath.json."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()
            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            with open("uipath.json", "r") as f:
                config = json.load(f)
            assert "id" in config
            # Must be a valid UUID-shaped identifier.
            uuid.UUID(config["id"])

    def test_init_does_not_create_telemetry_file(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """init no longer writes .uipath/.telemetry.json; the id lives in uipath.json."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()
            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            assert not os.path.exists(os.path.join(".uipath", ".telemetry.json"))
            with open("uipath.json", "r") as f:
                uuid.UUID(json.load(f)["id"])

    def test_init_mints_agent_id_with_telemetry_disabled(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """id is still written when telemetry is opted out."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()
            result = runner.invoke(
                cli, ["init"], env={"UIPATH_TELEMETRY_ENABLED": "false"}
            )
            assert result.exit_code == 0

            assert not os.path.exists(os.path.join(".uipath", ".telemetry.json"))
            with open("uipath.json", "r") as f:
                config = json.load(f)
            uuid.UUID(config["id"])

    def test_init_preserves_existing_agent_id(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """init keeps an id already present in uipath.json (first writer wins)."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")
            with open("uipath.json", "w") as f:
                json.dump(
                    {
                        "id": "existing-agent-id",
                        "functions": {"main": "main.py:main"},
                    },
                    f,
                )
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            # Existing id must not be backfilled/overwritten.
            assert "with 'id'" not in result.output

            with open("uipath.json", "r") as f:
                assert json.load(f)["id"] == "existing-agent-id"

    def test_init_backfills_agent_id_from_telemetry(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """init backfills id on an existing uipath.json, reusing the telemetry key."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")
            with open("uipath.json", "w") as f:
                json.dump({"functions": {"main": "main.py:main"}}, f)
            os.makedirs(".uipath", exist_ok=True)
            with open(os.path.join(".uipath", ".telemetry.json"), "w") as f:
                json.dump({"ProjectKey": "legacy-project-key"}, f)
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert "Updated 'uipath.json' file with 'id'" in result.output

            with open("uipath.json", "r") as f:
                config = json.load(f)
            assert config["id"] == "legacy-project-key"
            # Existing fields are preserved.
            assert config["functions"]["main"] == "main.py:main"
            # The backfill is targeted: no defaulted fields are materialized.
            assert set(config.keys()) == {"functions", "id"}

    def test_init_with_existing_uipath_json(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test init when uipath.json already exists with functions."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create test script
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")

            # Create uipath.json with functions
            uipath_config = {"functions": {"main": "main.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)
            self._generate_pyproject()
            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            # Should generate entry-points.json
            assert os.path.exists("entry-points.json")
            assert "Created 'entry-points.json' file" in result.output

            # Verify entry-points.json has correct structure
            with open("entry-points.json", "r") as f:
                entry_points = json.load(f)
                assert "entryPoints" in entry_points
                assert len(entry_points["entryPoints"]) == 1
                assert entry_points["entryPoints"][0]["filePath"] == "main"
                assert "uniqueId" in entry_points["entryPoints"][0]

    def test_init_middleware_interaction(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test middleware integration."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                # Test middleware stopping execution with error
                mock_middleware.return_value = MiddlewareResult(
                    should_continue=False,
                    error_message="Middleware error",
                    should_include_stacktrace=False,
                )
                self._generate_pyproject()
                result = runner.invoke(cli, ["init"], env={})
                assert result.exit_code == 1
                assert "Middleware error" in result.output
                assert os.path.exists("uipath.json")

                # Test middleware allowing execution
                mock_middleware.return_value = MiddlewareResult(
                    should_continue=True,
                    error_message=None,
                    should_include_stacktrace=False,
                )

                result = runner.invoke(cli, ["init"], env={})
                assert result.exit_code == 0
                assert os.path.exists("uipath.json")

    def test_init_error_handling(self, runner: CliRunner, temp_dir: str) -> None:
        """Test error handling in init command."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create invalid Python file
            with open("invalid.py", "w") as f:
                f.write("def main(input: return input")  # Invalid syntax

            # Create uipath.json with reference to invalid file
            uipath_config = {"functions": {"main": "invalid.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)

            # Mock middleware to allow execution
            with patch("uipath._cli.cli_init.Middlewares.next") as mock_middleware:
                mock_middleware.return_value = MiddlewareResult(should_continue=True)
                self._generate_pyproject()
                result = runner.invoke(cli, ["init"], env={})

                # The command should fail due to invalid syntax
                assert result.exit_code == 1, (
                    f"Expected exit code 1, got {result.exit_code}. Output: {result.output}"
                )

    def test_init_config_generation(self, runner: CliRunner, temp_dir: str) -> None:
        """Test configuration file generation with different input/output schemas."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create test script with typed input/output
            script_content = """
from dataclasses import dataclass
from typing import Optional
import uuid
@dataclass
class Input:
    uuid_attribute: uuid.UUID
    message: str
    count: Optional[int] = None

@dataclass
class Output:
    result: str

def main(input: Input) -> Output:
    return Output(result=input.message)
"""
            with open("test.py", "w") as f:
                f.write(script_content)

            # Create uipath.json with function reference
            uipath_config = {"functions": {"main": "test.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert os.path.exists("entry-points.json")

            with open("entry-points.json", "r") as f:
                config = json.load(f)
                entry = config["entryPoints"][0]

                # Verify input schema
                assert "input" in entry
                input_schema = entry["input"]
                assert "message" in input_schema["properties"]
                assert "count" in input_schema["properties"]
                assert "message" in input_schema["required"]

                assert "uuid_attribute" in input_schema["properties"]
                assert "uuid_attribute" in input_schema["required"]
                assert input_schema["properties"]["uuid_attribute"]["type"] == "string"
                assert input_schema["properties"]["uuid_attribute"]["format"] == "uuid"

                # Verify output schema
                assert "output" in entry
                output_schema = entry["output"]
                assert "result" in output_schema["properties"]

    def test_schema_json_draft07_compliance(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that generated schemas comply with JSON Schema draft-07 specification."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create a comprehensive test script with all supported types
            script_content = """
from dataclasses import dataclass
from enum import Enum
from typing import List, Dict, Optional
from pydantic import BaseModel


class StringEnum(str, Enum):
    OPTION_A = "option_a"
    OPTION_B = "option_b"
    OPTION_C = "option_c"


class IntEnum(int, Enum):
    ONE = 1
    TWO = 2
    THREE = 3


class FloatEnum(float, Enum):
    PI = 3.14
    E = 2.71
    GOLDEN = 1.618


class BoolEnum(int, Enum):
    FALSE_VALUE = 0
    TRUE_VALUE = 1


class NestedPydanticModel(BaseModel):
    nested_field: str
    nested_number: int


@dataclass
class NestedDataclass:
    nested_str: str
    nested_int: int


@dataclass
class Input:
    string_field: str
    integer_field: int
    float_field: float
    boolean_field: bool
    list_of_strings: List[str]
    list_of_integers: List[int]
    dict_field: Dict[str, str]
    optional_string: Optional[str]
    optional_int: Optional[int]
    optional_list: Optional[List[str]]
    string_enum_field: StringEnum
    int_enum_field: IntEnum
    float_enum_field: FloatEnum
    bool_enum_field: BoolEnum
    pydantic_nested: NestedPydanticModel
    dataclass_nested: NestedDataclass
    list_of_objects: List[NestedDataclass]
    nested_list: List[List[str]]
    optional_with_default: Optional[str] = None
    int_with_default: int = 42


@dataclass
class Output:
    result: str
    success: bool


def main(input: Input) -> Output:
    return Output(result="test", success=True)
"""
            with open("comprehensive_types.py", "w") as f:
                f.write(script_content)

            # Create uipath.json with function reference
            uipath_config = {"functions": {"main": "comprehensive_types.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)
            self._generate_pyproject()

            # Run init command
            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert os.path.exists("entry-points.json")

            # Load and validate the generated config
            with open("entry-points.json", "r") as f:
                config = json.load(f)
                entry = config["entryPoints"][0]
                input_schema = entry["input"]
                output_schema = entry["output"]

            # Validate top-level structure
            assert input_schema["type"] == "object"
            assert "properties" in input_schema
            assert "required" in input_schema

            props = input_schema["properties"]
            required = input_schema["required"]

            # Test basic types
            assert props["string_field"]["type"] == "string"
            assert props["integer_field"]["type"] == "integer"
            assert props["float_field"]["type"] == "number"
            assert props["boolean_field"]["type"] == "boolean"

            # Test collections
            assert props["list_of_strings"]["type"] == "array"
            assert props["list_of_strings"]["items"]["type"] == "string"
            assert props["list_of_integers"]["type"] == "array"
            assert props["list_of_integers"]["items"]["type"] == "integer"
            assert props["dict_field"]["type"] == "object"

            # Test Optional types
            assert props["optional_string"]["type"] == "string"
            assert props["optional_int"]["type"] == "integer"
            assert props["optional_list"]["type"] == "array"

            # Test Enum types
            assert props["string_enum_field"]["type"] == "string"
            assert set(props["string_enum_field"]["enum"]) == {
                "option_a",
                "option_b",
                "option_c",
            }
            assert props["int_enum_field"]["type"] == "integer"
            assert set(props["int_enum_field"]["enum"]) == {1, 2, 3}
            assert props["float_enum_field"]["type"] == "number"
            assert set(props["float_enum_field"]["enum"]) == {3.14, 2.71, 1.618}

            # Test nested objects
            assert props["pydantic_nested"]["type"] == "object"
            assert props["dataclass_nested"]["type"] == "object"

            # Test required fields
            assert "string_field" in required
            assert "optional_with_default" not in required
            assert "int_with_default" not in required

            # Validate output schema
            assert output_schema["type"] == "object"
            assert output_schema["properties"]["result"]["type"] == "string"
            assert output_schema["properties"]["success"]["type"] == "boolean"

    def test_bindings_and_entrypoints_files_creation(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that bindings.json and entry-points.json files are created correctly."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            # Create a simple Python file
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")

            # Create uipath.json with function
            uipath_config = {"functions": {"main": "main.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert "Created 'bindings.json' file" in result.output
            assert "Created 'entry-points.json' file" in result.output

            assert os.path.exists("bindings.json")
            assert os.path.exists("entry-points.json")

            # Verify bindings.json has correct structure
            with open("bindings.json", "r") as f:
                bindings_data = json.load(f)
                assert "version" in bindings_data
                assert bindings_data["version"] == "2.0"
                assert "resources" in bindings_data
                assert isinstance(bindings_data["resources"], list)

            # Verify uipath.json still has functions
            with open("uipath.json", "r") as f:
                config = json.load(f)
                assert "functions" in config
                assert config["functions"]["main"] == "main.py:main"

    @pytest.mark.parametrize(
        ("input_model", "verify_other_field"),
        [
            (
                """
# pydantic BaseModel

from pydantic import BaseModel, Field
class InputModel(BaseModel):
    input_file: Attachment
    other_field: int | None = Field(default=None)""",
                True,
            ),
            (
                """
# dataclass

from dataclasses import dataclass
@dataclass
class InputModel:
    input_file: Attachment
    other_field: int | None = None""",
                True,
            ),
            (
                """
# regular class

class InputModel:
    input_file: Attachment
    other_field: int | None = None

    def __init__(self, input_file: Attachment, other_field: int | None = None):
        self.input_file = input_file
        self.other_field = other_field""",
                True,
            ),
            (
                """
# attachment class itself


from typing import TypeAlias
InputModel: TypeAlias = Attachment
""",
                False,
            ),
        ],
    )
    def test_schema_generation_resolves_attachments_pydantic_dataclass(
        self, runner: CliRunner, temp_dir: str, input_model: str, verify_other_field
    ) -> None:
        """Test that attachments are resolved in entry-points schema"""

        def verify_attachment_schema(schema, verify_other_field):
            assert "definitions" in schema
            assert "job-attachment" in schema["definitions"]
            assert schema["definitions"]["job-attachment"]["type"] == "object"
            assert (
                schema["definitions"]["job-attachment"]["x-uipath-resource-kind"]
                == "JobAttachment"
            )
            assert all(
                prop_name in schema["definitions"]["job-attachment"]["properties"]
                for prop_name in ["ID", "FullName", "MimeType", "Metadata"]
            )
            if not verify_other_field:
                return

            assert len(schema["properties"]) == 2
            assert all(
                prop_name in schema["properties"]
                for prop_name in ["input_file", "other_field"]
            )
            assert schema["required"] == ["input_file"]

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write(f"""
from uipath.platform.attachments import Attachment
{input_model}
def main(input: InputModel) -> InputModel: return input""")

            uipath_config = {"functions": {"main": "main.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)

            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})

            assert result.exit_code == 0
            assert "Created 'bindings.json' file" in result.output
            assert "Created 'entry-points.json' file" in result.output

            with open("entry-points.json", "r") as f:
                entrypoints = json.load(f)
                input_schema = entrypoints["entryPoints"][0]["input"]
                output_schema = entrypoints["entryPoints"][0]["output"]

            verify_attachment_schema(input_schema, verify_other_field)
            verify_attachment_schema(output_schema, verify_other_field)

    def test_init_creates_uiproj_with_function_type(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init creates project.uiproj with correct function type."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")

            uipath_config = {"functions": {"main": "main.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)

            self._generate_pyproject("my-project")

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert os.path.exists("project.uiproj")
            assert "Created 'project.uiproj' file" in result.output

            with open("project.uiproj", "r") as f:
                uiproj = json.load(f)
                assert uiproj["ProjectType"] == "Function"
                assert uiproj["Name"] == "my-project"
                assert uiproj["Description"] == "Test"
                assert uiproj["MainFile"] is None

    def test_init_aborts_on_unscaffolded_studio_web_project(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init stops before writing anything when only project.uiproj exists."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("project.uiproj", "w") as f:
                json.dump(
                    {
                        "Name": "My Function",
                        "ProjectType": "Function",
                        "MainFile": None,
                    },
                    f,
                )

            result = runner.invoke(cli, ["init"], env={})

            assert result.exit_code == 1
            assert "has not been scaffolded yet" in result.output
            assert "uipath new my-function" in result.output
            assert sorted(os.listdir(".")) == ["project.uiproj"]

    def test_init_aborts_on_unscaffolded_project_without_name(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init falls back to a placeholder name when uiproj has none."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("project.uiproj", "w") as f:
                json.dump({"ProjectType": "Function"}, f)

            result = runner.invoke(cli, ["init"], env={})

            assert result.exit_code == 1
            assert "uipath new <name>" in result.output
            assert sorted(os.listdir(".")) == ["project.uiproj"]

    def test_init_aborts_on_empty_directory(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init stops before writing anything in an empty directory."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            result = runner.invoke(cli, ["init"], env={})

            assert result.exit_code == 1
            assert "this directory is empty" in result.output
            assert "uipath new <name>" in result.output
            assert os.listdir(".") == []

    def test_init_aborts_on_unscaffolded_project_with_malformed_uiproj(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that an unreadable project.uiproj still yields the placeholder hint."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("project.uiproj", "w") as f:
                f.write("{ not json")

            result = runner.invoke(cli, ["init"], env={})

            assert result.exit_code == 1
            assert "uipath new <name>" in result.output
            assert sorted(os.listdir(".")) == ["project.uiproj"]

    def test_init_ignores_hidden_entries_when_detecting_unscaffolded_project(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that hidden files do not hide the unscaffolded Studio Web state."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("project.uiproj", "w") as f:
                json.dump({"Name": "Function", "ProjectType": "Function"}, f)
            os.makedirs(".uipath")
            with open(".env", "w") as f:
                f.write("")

            result = runner.invoke(cli, ["init"], env={})

            assert result.exit_code == 1
            assert "uipath new function" in result.output

    def test_init_proceeds_when_uiproj_has_siblings(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that an existing project.uiproj alongside sources does not trigger the guard."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("project.uiproj", "w") as f:
                json.dump({"Name": "my-project", "ProjectType": "Function"}, f)
            self._generate_pyproject("my-project")

            result = runner.invoke(cli, ["init"], env={})

            assert result.exit_code == 0
            assert "has not been scaffolded yet" not in result.output
            assert "Updated 'project.uiproj' file" in result.output

    def test_init_creates_uiproj_with_agent_type(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init creates project.uiproj with agent type."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")

            uipath_config = {"agents": {"main": "main.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)

            self._generate_pyproject("my-agent")

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert os.path.exists("project.uiproj")

            with open("project.uiproj", "r") as f:
                uiproj = json.load(f)
                assert uiproj["ProjectType"] == "Agent"
                assert uiproj["Name"] == "my-agent"

    def test_init_creates_uiproj_default_function_when_no_entrypoints(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init creates project.uiproj with Function type when no entrypoints."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert os.path.exists("project.uiproj")

            with open("project.uiproj", "r") as f:
                uiproj = json.load(f)
                assert uiproj["ProjectType"] == "Function"

    def test_init_updates_uiproj_and_warns_on_type_change(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init warns when project type changes in existing uiproj."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")

            # Create existing uiproj with Agent type
            with open("project.uiproj", "w") as f:
                json.dump(
                    {
                        "ProjectType": "Agent",
                        "Name": "my-project",
                        "Description": None,
                        "MainFile": None,
                    },
                    f,
                )

            # Configure as function
            uipath_config = {"functions": {"main": "main.py:main"}}
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)

            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert 'Project type changed from "Agent" to "Function"' in result.output
            assert "Updated 'project.uiproj' file" in result.output

            with open("project.uiproj", "r") as f:
                uiproj = json.load(f)
                assert uiproj["ProjectType"] == "Function"

    def test_init_mixed_entrypoints_warns(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init warns when there are mixed entrypoint types."""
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
                f.write(
                    '[project]\nname = "mixed-project"\nversion = "0.1.0"\n'
                    'description = "Mixed"\nauthors = [{name = "Test"}]\n'
                    'requires-python = ">=3.11"\n'
                )

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0
            assert "Mixed entrypoint types detected: [" in result.output
            assert (
                "We recommend using a single type for all entrypoints" in result.output
            )

    @pytest.mark.parametrize("entrypoint_kind", ["functions", "agents"])
    def test_init_vertical_solution_stamps_transaction_root(
        self, runner: CliRunner, temp_dir: str, entrypoint_kind: str
    ) -> None:
        """'_uipathVerticalSolution: true' stamps isTransactionRoot on entrypoints."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")
            with open("uipath.json", "w") as f:
                json.dump(
                    {
                        "runtimeOptions": {"_uipathVerticalSolution": True},
                        entrypoint_kind: {"main": "main.py:main"},
                    },
                    f,
                )
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            with open("entry-points.json", "r") as f:
                entry_points = json.load(f)["entryPoints"]
            assert len(entry_points) == 1
            assert entry_points[0]["isTransactionRoot"] is True

    @pytest.mark.parametrize(
        "runtime_options",
        [None, {}, {"_uipathVerticalSolution": False}],
    )
    def test_init_without_vertical_solution_omits_transaction_root(
        self, runner: CliRunner, temp_dir: str, runtime_options: dict[str, Any] | None
    ) -> None:
        """Entrypoints are not stamped when the flag is absent or false."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")
            uipath_config: dict[str, Any] = {"functions": {"main": "main.py:main"}}
            if runtime_options is not None:
                uipath_config["runtimeOptions"] = runtime_options
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            with open("entry-points.json", "r") as f:
                entry_points = json.load(f)["entryPoints"]
            assert "isTransactionRoot" not in entry_points[0]

    def test_init_rerun_syncs_transaction_root_with_vertical_solution_flag(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Rerunning init keeps or removes isTransactionRoot to match the flag."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("main.py", "w") as f:
                f.write("def main(input: str) -> str: return input")
            with open("uipath.json", "w") as f:
                json.dump(
                    {
                        "runtimeOptions": {"_uipathVerticalSolution": True},
                        "functions": {"main": "main.py:main"},
                    },
                    f,
                )
            self._generate_pyproject()

            assert runner.invoke(cli, ["init"], env={}).exit_code == 0
            with open("entry-points.json", "r") as f:
                assert json.load(f)["entryPoints"][0]["isTransactionRoot"] is True

            # Rerun with the flag still present: the stamp is kept.
            assert runner.invoke(cli, ["init"], env={}).exit_code == 0
            with open("entry-points.json", "r") as f:
                assert json.load(f)["entryPoints"][0]["isTransactionRoot"] is True

            # Remove the flag (keep the backfilled id and functions untouched).
            with open("uipath.json", "r") as f:
                uipath_config = json.load(f)
            del uipath_config["runtimeOptions"]["_uipathVerticalSolution"]
            with open("uipath.json", "w") as f:
                json.dump(uipath_config, f)

            assert runner.invoke(cli, ["init"], env={}).exit_code == 0
            with open("entry-points.json", "r") as f:
                assert "isTransactionRoot" not in json.load(f)["entryPoints"][0]

    def test_init_creates_studio_metadata_file(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init creates .uipath/studio_metadata.json with correct content."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            metadata_path = os.path.join(".uipath", "studio_metadata.json")
            assert os.path.exists(metadata_path)
            assert "studio_metadata.json" in result.output

            with open(metadata_path, "r") as f:
                metadata = json.load(f)
                assert "schemaVersion" in metadata
                assert "codeVersion" in metadata
                assert metadata["schemaVersion"] == 1
                assert metadata["codeVersion"] == "1.0.0"

    def test_init_does_not_overwrite_existing_studio_metadata(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Test that init does not overwrite existing studio_metadata.json."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._generate_pyproject()

            # Create existing metadata with different values
            os.makedirs(".uipath", exist_ok=True)
            existing_metadata = {"schemaVersion": 99, "codeVersion": "5.0.0"}
            with open(os.path.join(".uipath", "studio_metadata.json"), "w") as f:
                json.dump(existing_metadata, f)

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            with open(os.path.join(".uipath", "studio_metadata.json"), "r") as f:
                metadata = json.load(f)
                assert metadata["schemaVersion"] == 99
                assert metadata["codeVersion"] == "5.0.0"


class TestWriteMermaidFiles:
    def test_mermaid_file_starts_with_header_comment(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Generated .mermaid files begin with the clarifying header comment."""
        from uipath._cli.cli_init import MERMAID_FILE_HEADER, write_mermaid_files
        from uipath.runtime.schema import UiPathRuntimeGraph, UiPathRuntimeSchema

        ep = UiPathRuntimeSchema(
            filePath="main.py",
            uniqueId="main",
            type="function",
            input={},
            output={},
            graph=UiPathRuntimeGraph(),
        )

        with runner.isolated_filesystem(temp_dir=temp_dir):
            paths = write_mermaid_files([ep])
            assert len(paths) == 1
            contents = paths[0].read_text()
            assert contents.startswith(MERMAID_FILE_HEADER)
            assert "AUTO-GENERATED" in contents
            assert "uipath init" in contents


class TestEntryPointUniqueIdStability:
    def _entry_point_schema(self, file_path: str, unique_id: str) -> Any:
        from uipath.runtime.schema import UiPathRuntimeSchema

        return UiPathRuntimeSchema(
            filePath=file_path,
            uniqueId=unique_id,
            type="function",
            input={},
            output={},
        )

    def _write_project_files(self) -> None:
        with open("pyproject.toml", "w") as f:
            f.write(
                '[project]\nname = "test-project"\nversion = "0.1.0"\n'
                'description = "Test"\nauthors = [{name = "Test"}]\n'
                'requires-python = ">=3.11"\n'
            )
        with open("main.py", "w") as f:
            f.write("def main(input: str) -> str: return input")
        with open("uipath.json", "w") as f:
            json.dump({"functions": {"main": "main.py:main"}}, f)

    def test_init_keeps_entry_point_unique_id_across_runs(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """A second `uipath init` on an unchanged project keeps entry point ids."""
        with runner.isolated_filesystem(temp_dir=temp_dir):
            self._write_project_files()
            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            with open("entry-points.json", "r") as f:
                first = json.load(f)["entryPoints"][0]["uniqueId"]

            result = runner.invoke(cli, ["init"], env={})
            assert result.exit_code == 0

            with open("entry-points.json", "r") as f:
                second = json.load(f)["entryPoints"][0]["uniqueId"]

            assert first == second

    def test_write_entry_points_file_reuses_existing_unique_id(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """An entry point already in entry-points.json keeps its uniqueId."""
        from uipath._cli.cli_init import write_entry_points_file

        with runner.isolated_filesystem(temp_dir=temp_dir):
            existing = {
                "$schema": "https://cloud.uipath.com/draft/2024-12/entry-point",
                "$id": "entry-points.json",
                "entryPoints": [
                    {
                        "filePath": "main",
                        "uniqueId": "6e72953c-4edb-4d79-8916-a0346c2fd91a",
                        "type": "function",
                        "input": {},
                        "output": {},
                    }
                ],
            }
            with open("entry-points.json", "w") as f:
                json.dump(existing, f)

            write_entry_points_file(
                [self._entry_point_schema("main", str(uuid.uuid4()))]
            )

            with open("entry-points.json", "r") as f:
                entry_points = json.load(f)["entryPoints"]
            assert entry_points[0]["uniqueId"] == "6e72953c-4edb-4d79-8916-a0346c2fd91a"

    def test_write_entry_points_file_keeps_fresh_ids_for_new_entry_points(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """Entry points without an existing id get the schema's fresh uniqueId."""
        from uipath._cli.cli_init import write_entry_points_file

        with runner.isolated_filesystem(temp_dir=temp_dir):
            existing = {
                "$schema": "https://cloud.uipath.com/draft/2024-12/entry-point",
                "$id": "entry-points.json",
                "entryPoints": [
                    {
                        "filePath": "other",
                        "uniqueId": "0c34d779-78b1-4902-8657-a0ebf65d66af",
                        "type": "function",
                        "input": {},
                        "output": {},
                    }
                ],
            }
            with open("entry-points.json", "w") as f:
                json.dump(existing, f)

            fresh = str(uuid.uuid4())
            write_entry_points_file(
                [
                    self._entry_point_schema("main", fresh),
                    self._entry_point_schema("other", str(uuid.uuid4())),
                ]
            )

            with open("entry-points.json", "r") as f:
                entry_points = json.load(f)["entryPoints"]
            by_file_path = {ep["filePath"]: ep for ep in entry_points}
            assert by_file_path["main"]["uniqueId"] == fresh
            assert (
                by_file_path["other"]["uniqueId"]
                == "0c34d779-78b1-4902-8657-a0ebf65d66af"
            )

    def test_write_entry_points_file_tolerates_corrupt_existing_file(
        self, runner: CliRunner, temp_dir: str
    ) -> None:
        """A broken entry-points.json does not break init; ids are regenerated."""
        from uipath._cli.cli_init import write_entry_points_file

        with runner.isolated_filesystem(temp_dir=temp_dir):
            with open("entry-points.json", "w") as f:
                f.write("{not json")

            fresh = str(uuid.uuid4())
            path = write_entry_points_file([self._entry_point_schema("main", fresh)])

            assert path.name == "entry-points.json"
            with open("entry-points.json", "r") as f:
                entry_points = json.load(f)["entryPoints"]
            assert entry_points[0]["uniqueId"] == fresh
