import subprocess
import sys

import pytest

SCRIPT = """
import importlib, pkgutil, sys

package, *blocked = sys.argv[1:]
for name in blocked:
    sys.modules[name] = None
root = importlib.import_module(package)
for module in pkgutil.walk_packages(root.__path__, f"{package}."):
    importlib.import_module(module.name)
"""


@pytest.mark.parametrize(
    ("package", "blocked"),
    [
        ("uipath_evals", ["uipath", "opentelemetry"]),
        ("uipath_evals.scoring", ["uipath", "opentelemetry", "pydantic"]),
    ],
)
def test_imports_without(package: str, blocked: list[str]) -> None:
    subprocess.run([sys.executable, "-c", SCRIPT, package, *blocked], check=True)
