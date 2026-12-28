import logging
from typing import Optional

logger: logging.Logger = logging.getLogger("uipath")


def setup_logging(should_debug: Optional[bool] = None) -> None:
    """Configure logging for the CLI."""
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            fmt="%(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    for name in ("uipath", "uipath_evals"):
        package = logging.getLogger(name)
        if package.handlers:
            continue
        package.addHandler(handler)
        package.setLevel(logging.DEBUG if should_debug else logging.INFO)

        # Prevent propagation to root logger to avoid duplicate logs
        package.propagate = False
