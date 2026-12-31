import tempfile
import tomllib
import unittest
from pathlib import Path

from apply_uv_project_overrides import apply_overrides

CORE = "uipath-core @ file:///tmp/wheels/uipath_core-0.5.36-py3-none-any.whl"


class ApplyUvProjectOverridesTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.manifest = self.root / "pyproject.toml"

    def test_creates_project_configuration(self):
        self.manifest.write_text('[project]\nname = "fixture"\nversion = "0.1.0"\n')
        apply_overrides(self.manifest, [CORE])
        result = tomllib.loads(self.manifest.read_text())
        self.assertEqual(result["project"]["name"], "fixture")
        self.assertEqual(result["tool"]["uv"]["override-dependencies"], [CORE])

    def test_preserves_existing_constraints_and_source_paths(self):
        self.manifest.write_text(
            '[tool.uv]\noverride-dependencies = ["opentelemetry-sdk<1.40"]\n\n'
            '[tool.uv.sources]\nlocal = { path = "../local", editable = true }\n'
        )
        apply_overrides(self.manifest, [CORE])
        uv = tomllib.loads(self.manifest.read_text())["tool"]["uv"]
        self.assertEqual(uv["override-dependencies"], ["opentelemetry-sdk<1.40", CORE])
        self.assertEqual(uv["sources"]["local"]["path"], "../local")

    def test_rejects_duplicate_wheel_override_without_rewriting(self):
        before = '[tool.uv]\noverride-dependencies = ["UiPath_Core==0.5.35"]\n'
        self.manifest.write_text(before)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            apply_overrides(self.manifest, [CORE])
        self.assertEqual(self.manifest.read_text(), before)

    def test_rejects_applying_to_workspace_members(self):
        self.manifest.write_text('[tool.uv.workspace]\nmembers = ["child"]\n')
        child = self.root / "child" / "pyproject.toml"
        child.parent.mkdir()
        child.write_text('[project]\nname = "child"\nversion = "0.1.0"\n')
        with self.assertRaisesRegex(ValueError, "workspace-root"):
            apply_overrides(child, [CORE])
