import subprocess
import sys

SCRIPT = """
import importlib, pkgutil, sys

for name in ("uipath", "pydantic", "opentelemetry"):
    sys.modules[name] = None
import uipath_evals.scoring as scoring

for module in pkgutil.iter_modules(scoring.__path__):
    importlib.import_module(f"uipath_evals.scoring.{module.name}")
"""


def test_scoring_imports_without_the_sdk_or_pydantic() -> None:
    subprocess.run([sys.executable, "-c", SCRIPT], check=True)
