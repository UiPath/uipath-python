"""Which typed jobs a server accepts: its own runtime on a resume, one tenant for its life."""

from ._server_contract import (
    EXIT_CODE_REFUSED,
    JobEndReason,
    PythonJobSettings,
    PythonServerRunJobResult,
    PythonServerRunRequest,
)

__all__ = ["Admission"]


def _pair(job: PythonJobSettings) -> str:
    return f"{job.organizationId or ''}/{job.tenantId or ''}"


class Admission:
    """Refuses the typed requests that break a server's runtime or tenant rule.

    A request without a typed job description is never refused.
    """

    def __init__(self, runtime_version: str) -> None:
        """Create the check.

        Args:
            runtime_version: The version this server runs.
        """
        self._runtime_version = runtime_version
        self._pinned: str | None = None

    def refusal(
        self, request: PythonServerRunRequest
    ) -> PythonServerRunJobResult | None:
        """Decide whether to refuse a request; the first admitted tenant is pinned.

        Args:
            request: The request to check.

        Returns:
            The result to send back when the request is refused, else None.
        """
        job = request.job
        if job is None:
            return None
        required = job.runtimeVersion
        if (
            request.resumeVersion is not None
            and required
            and required != self._runtime_version
        ):
            return PythonServerRunJobResult(
                EXIT_CODE_REFUSED,
                f"The job resumes on runtime {required}, but this server runs "
                f"{self._runtime_version}",
                JobEndReason.RUNTIME_MISMATCH,
            )
        if not job.tenantId:
            return None
        pair = _pair(job)
        if self._pinned is None:
            self._pinned = pair
            return None
        if pair.casefold() != self._pinned.casefold():
            return PythonServerRunJobResult(
                EXIT_CODE_REFUSED,
                f"The job belongs to {pair}, but this server serves {self._pinned}",
                JobEndReason.TENANT_MISMATCH,
            )
        return None
