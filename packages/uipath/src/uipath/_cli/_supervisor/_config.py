"""Settings of the supervisor process."""

import math
import os
import sys
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass, field

from uipath._cli._server_contract import STOP_ESCALATION_SECONDS, STOP_GRACE_SECONDS

COOPERATIVE_STOP_TIMEOUT_SECONDS = STOP_GRACE_SECONDS + STOP_ESCALATION_SECONDS + 2.0
KILL_CONFIRM_SECONDS = 10.0

SUPERVISOR_ENV = "UIPATH_SERVER_SUPERVISOR"
MAX_JOBS_ENV = "UIPATH_SERVER_MAX_JOBS"
SPARES_ENV = "UIPATH_SERVER_SPARES"
WORKER_MODEL_ENV = "UIPATH_SERVER_WORKER_MODEL"
WORKER_REUSE_LIMIT_ENV = "UIPATH_SERVER_WORKER_REUSE_LIMIT"
STOP_TIMEOUT_ENV = "UIPATH_SERVER_STOP_TIMEOUT_SECONDS"
WORKER_ENV_PREFIX = "UIPATH_SERVER_WORKER_ENV_"

DEFAULT_MAX_JOBS = 8
DEFAULT_SPARES = 1
# Spawned workers retain imported modules and their globals across jobs.
DEFAULT_WORKER_REUSE_LIMIT = 1

WORKER_MODELS = ("auto", "fork", "spawn")


def _number(
    environ: Mapping[str, str],
    name: str,
    convert: Callable[[str], float],
    default: float,
) -> float:
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return convert(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None


def _configured_tmpdir(value: str | None) -> str | None:
    # Leave the default directory to the pipe transport when TMPDIR is unset.
    return os.path.realpath(value) if value else None


def take_worker_environment(
    environ: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    """Remove the worker-only settings from an environment and return them.

    A variable named ``UIPATH_SERVER_WORKER_ENV_<NAME>`` is a setting for the
    processes that run jobs; it must not act on the process that reads it.

    Args:
        environ: The environment to take from; defaults to the process environment.

    Returns:
        The settings by ``<NAME>``. A variable that is exactly the prefix is
        removed and not returned.

    Raises:
        ValueError: When a POSIX worker overrides the supervisor's TMPDIR setting.
    """
    env = os.environ if environ is None else environ
    # On POSIX, the listener, client and socket cleanup must share one TMPDIR.
    worker_tmpdir = env.get(f"{WORKER_ENV_PREFIX}TMPDIR")
    if (
        sys.platform != "win32"
        and worker_tmpdir is not None
        and _configured_tmpdir(worker_tmpdir) != _configured_tmpdir(env.get("TMPDIR"))
    ):
        raise ValueError(
            f"{WORKER_ENV_PREFIX}TMPDIR must match TMPDIR on POSIX. "
            "Set TMPDIR on the supervisor so both ends use the same pipe directory."
        )
    taken: dict[str, str] = {}
    for key in [key for key in env if key.startswith(WORKER_ENV_PREFIX)]:
        value = env.pop(key)
        name = key[len(WORKER_ENV_PREFIX) :]
        if name:
            taken[name] = value
    if sys.platform != "win32" and worker_tmpdir is not None:
        # A longer alias can exceed the Unix socket path limit even for the same directory.
        taken["TMPDIR"] = env.get("TMPDIR", "")
    return taken


@dataclass(frozen=True)
class SupervisorConfig:
    """Everything the supervisor process needs to know to start.

    Attributes:
        pipe_name: The pipe the supervisor serves.
        max_jobs: How many jobs may run at once.
        spares: How many idle workers to keep ready.
        worker_model: "auto", "fork" or "spawn".
        reuse_limit: Maximum jobs per reusable worker, including its first job.
        stop_timeout: Seconds a graceful stop may take before the worker is ended.
        worker_environment: Environment variables set in every worker process.
    """

    pipe_name: str
    max_jobs: int = DEFAULT_MAX_JOBS
    spares: int = DEFAULT_SPARES
    worker_model: str = "auto"
    reuse_limit: int = DEFAULT_WORKER_REUSE_LIMIT
    stop_timeout: float = COOPERATIVE_STOP_TIMEOUT_SECONDS
    worker_environment: Mapping[str, str] = field(default_factory=dict, hash=False)

    @classmethod
    def resolve(
        cls,
        pipe_name: str,
        max_jobs: int | None,
        spares: int | None,
        environ: Mapping[str, str] | None = None,
    ) -> "SupervisorConfig":
        """Combine the command line with the environment and the defaults.

        Args:
            pipe_name: The pipe to serve.
            max_jobs: The command-line limit, or None.
            spares: The command-line number of spares, or None.
            environ: The environment to read; defaults to the process environment.

        Returns:
            The resolved configuration, with spares capped at max_jobs.

        Raises:
            ValueError: When a value is out of range or an environment variable is
                not a number.
        """
        env = os.environ if environ is None else environ
        if max_jobs is None:
            max_jobs = int(_number(env, MAX_JOBS_ENV, int, DEFAULT_MAX_JOBS))
        if spares is None:
            spares = int(_number(env, SPARES_ENV, int, DEFAULT_SPARES))
        reuse_limit = int(
            _number(env, WORKER_REUSE_LIMIT_ENV, int, DEFAULT_WORKER_REUSE_LIMIT)
        )
        stop_timeout = float(
            _number(env, STOP_TIMEOUT_ENV, float, COOPERATIVE_STOP_TIMEOUT_SECONDS)
        )
        worker_model = env.get(WORKER_MODEL_ENV, "").strip().lower() or "auto"
        if max_jobs < 1:
            raise ValueError(f"max_jobs must be at least 1, got {max_jobs}")
        if spares < 0:
            raise ValueError(f"spares must not be negative, got {spares}")
        if reuse_limit < 1:
            raise ValueError(
                f"{WORKER_REUSE_LIMIT_ENV} must be at least 1, got {reuse_limit}"
            )
        if not math.isfinite(stop_timeout) or stop_timeout <= 0:
            raise ValueError(
                f"{STOP_TIMEOUT_ENV} must be a finite number above 0, "
                f"got {stop_timeout}"
            )
        if worker_model not in WORKER_MODELS:
            raise ValueError(
                f"{WORKER_MODEL_ENV} must be one of {', '.join(WORKER_MODELS)}, "
                f"got {worker_model!r}"
            )
        return cls(
            pipe_name,
            max_jobs,
            min(spares, max_jobs),
            worker_model,
            reuse_limit,
            stop_timeout,
        )
