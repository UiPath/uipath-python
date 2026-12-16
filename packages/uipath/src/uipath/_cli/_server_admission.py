"""Which typed jobs a server accepts: its own runtime on a resume, one tenant for its life."""

from collections.abc import Iterable

from ._server_contract import (
    EXIT_CODE_REFUSED,
    JobEndReason,
    PythonServerRunJobResult,
    PythonServerRunRequest,
)
from ._server_job_settings import identity_variable_error

__all__ = ["Admission", "WORKER_START_FAILED"]

# Only on the private worker connection. The supervisor returns "failed" to clients.
WORKER_START_FAILED = "worker_start_failed"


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

    @property
    def runtime_version(self) -> str:
        """Return the version the server checks on every resume."""
        return self._runtime_version

    def refusal(
        self,
        request: PythonServerRunRequest,
        *,
        pending: Iterable[PythonServerRunRequest] = (),
    ) -> PythonServerRunJobResult | None:
        """Decide whether to refuse a request; nothing is recorded.

        While a tenant is reserved or bound, a typed job must name that tenant.
        When both the reservation and the job name an organization, they must
        agree. Identity overrides require both typed IDs and cannot contradict
        either one. ID comparisons ignore case.

        Args:
            request: The request to check.
            pending: Jobs reserving their tenant until their worker outcome is known.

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
        error = identity_variable_error(request)
        if error is not None:
            return PythonServerRunJobResult(
                EXIT_CODE_REFUSED, error, JobEndReason.TENANT_MISMATCH
            )
        tenant, organization = self._tenant, self._organization
        if tenant is None or organization is None:
            # A pending job reserves its identity only while it is in the job table.
            for other in pending:
                if other.job is not None and other.job.tenantId:
                    tenant = tenant or other.job.tenantId
                    organization = organization or other.job.organizationId
                    if organization:
                        break
        if tenant is None:
            return None
        if not job.tenantId:
            return PythonServerRunJobResult(
                EXIT_CODE_REFUSED,
                "A typed job must specify tenantId when the server has a tenant",
                JobEndReason.TENANT_MISMATCH,
            )
        tenant_differs = job.tenantId.casefold() != tenant.casefold()
        organization_differs = bool(
            organization
            and job.organizationId
            and organization.casefold() != job.organizationId.casefold()
        )
        if tenant_differs or organization_differs:
            return PythonServerRunJobResult(
                EXIT_CODE_REFUSED,
                f"The job belongs to {_pair(job.organizationId, job.tenantId)}, but "
                f"this server serves {_pair(organization, tenant)}",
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
