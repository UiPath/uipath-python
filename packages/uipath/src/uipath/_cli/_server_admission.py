"""Which typed jobs a server accepts: its own runtime on a resume, one tenant for its life."""

from ._server_contract import (
    EXIT_CODE_REFUSED,
    JobEndReason,
    PythonServerRunJobResult,
    PythonServerRunRequest,
)
from ._server_job_settings import conflicting_identity_variable

__all__ = ["Admission"]


def _pair(organization: str | None, tenant: str | None) -> str:
    return f"{organization or ''}/{tenant or ''}"


class Admission:
    """Refuses the typed requests that break a server's runtime or tenant rule.

    ``refusal`` only decides. ``admit`` records the tenant of a request that is going to
    run; the first one pins the server to that tenant. A request without a typed job
    description is never refused and never pins.
    """

    def __init__(self, runtime_version: str) -> None:
        """Create the check.

        Args:
            runtime_version: The version this server runs.
        """
        self._runtime_version = runtime_version
        self._tenant: str | None = None
        self._organization: str | None = None

    def refusal(
        self, request: PythonServerRunRequest
    ) -> PythonServerRunJobResult | None:
        """Decide whether to refuse a request; nothing is recorded.

        A typed job with a tenant is refused when a tenant is pinned and the job's tenant
        differs, or when both the pin and the job name an organization and the two
        differ. A user variable that contradicts a declared tenant or organization
        ID is refused even on the first request. ID comparisons ignore case.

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
        conflict = conflicting_identity_variable(request)
        if conflict is not None:
            return PythonServerRunJobResult(
                EXIT_CODE_REFUSED,
                f"The job variable {conflict} conflicts with the declared job identity",
                JobEndReason.TENANT_MISMATCH,
            )
        if not job.tenantId or self._tenant is None:
            return None
        tenant_differs = job.tenantId.casefold() != self._tenant.casefold()
        organization_differs = bool(
            self._organization
            and job.organizationId
            and self._organization.casefold() != job.organizationId.casefold()
        )
        if tenant_differs or organization_differs:
            return PythonServerRunJobResult(
                EXIT_CODE_REFUSED,
                f"The job belongs to {_pair(job.organizationId, job.tenantId)}, but "
                f"this server serves {_pair(self._organization, self._tenant)}",
                JobEndReason.TENANT_MISMATCH,
            )
        return None

    def admit(self, request: PythonServerRunRequest) -> None:
        """Record the tenant of a request that is going to run.

        Does nothing for a request without a typed job or with a job without a tenant.
        The first tenant seen is pinned together with its organization, which may be
        empty; a pin without an organization takes the one a later job of the same tenant
        names.

        Args:
            request: The request that was not refused and will run.
        """
        job = request.job
        if job is None or not job.tenantId:
            return
        if self._tenant is None:
            self._tenant = job.tenantId
            self._organization = job.organizationId or None
        elif not self._organization and job.organizationId:
            self._organization = job.organizationId
