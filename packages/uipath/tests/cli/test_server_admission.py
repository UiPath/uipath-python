from typing import Any

from uipath._cli._server_admission import Admission
from uipath._cli._server_contract import (
    PythonJobSettings,
    PythonServerRunRequest,
)


def typed(resume_version: int | None = None, **settings: Any) -> PythonServerRunRequest:
    return PythonServerRunRequest(
        jobKey="k",
        resumeVersion=resume_version,
        command="run",
        job=PythonJobSettings(**settings),
    )


def test_untyped_requests_are_never_refused() -> None:
    admission = Admission("2.0.0")

    assert admission.refusal(PythonServerRunRequest(jobKey="k")) is None
    assert (
        admission.refusal(PythonServerRunRequest(jobKey="k", resumeVersion=3)) is None
    )


def test_a_resume_from_another_runtime_is_refused() -> None:
    result = Admission("2.0.0").refusal(typed(resume_version=1, runtimeVersion="1.0.0"))

    assert result is not None
    assert (result.exitCode, result.reason) == (78, "runtime_mismatch")
    assert result.error is not None
    assert "1.0.0" in result.error and "2.0.0" in result.error


def test_a_first_start_carries_no_runtime_requirement() -> None:
    assert Admission("2.0.0").refusal(typed(runtimeVersion="1.0.0")) is None


def test_a_resume_on_the_same_runtime_is_admitted() -> None:
    assert (
        Admission("2.0.0").refusal(typed(resume_version=1, runtimeVersion="2.0.0"))
        is None
    )


def test_a_resume_without_a_recorded_runtime_is_admitted() -> None:
    admission = Admission("2.0.0")

    assert admission.refusal(typed(resume_version=1)) is None
    assert admission.refusal(typed(resume_version=1, runtimeVersion="")) is None


def test_a_server_of_unknown_version_refuses_a_resume_that_names_one() -> None:
    result = Admission("unknown").refusal(
        typed(resume_version=1, runtimeVersion="1.0.0")
    )

    assert result is not None
    assert result.reason == "runtime_mismatch"


def test_the_first_tenant_is_pinned_and_another_is_refused() -> None:
    admission = Admission("2.0.0")

    first = typed(organizationId="o", tenantId="T1")
    assert admission.refusal(first) is None
    admission.admit(first)
    result = admission.refusal(typed(organizationId="o", tenantId="t2"))

    assert result is not None
    assert (result.exitCode, result.reason) == (78, "tenant_mismatch")
    assert admission.refusal(typed(organizationId="O", tenantId="t1")) is None


def test_another_organization_with_the_same_tenant_is_refused() -> None:
    admission = Admission("2.0.0")
    admission.admit(typed(organizationId="o1", tenantId="t"))

    result = admission.refusal(typed(organizationId="o2", tenantId="t"))

    assert result is not None
    assert result.reason == "tenant_mismatch"


def test_a_missing_organization_does_not_refuse_the_same_tenant() -> None:
    admission = Admission("2.0.0")
    admission.admit(typed(tenantId="t"))

    assert admission.refusal(typed(organizationId="o", tenantId="t")) is None
    admission.admit(typed(organizationId="o", tenantId="t"))
    result = admission.refusal(typed(organizationId="o2", tenantId="t"))

    assert result is not None
    assert result.reason == "tenant_mismatch"


def test_checking_a_request_pins_nothing() -> None:
    admission = Admission("2.0.0")

    assert admission.refusal(typed(organizationId="o", tenantId="a")) is None
    assert admission.refusal(typed(organizationId="o", tenantId="b")) is None


def test_a_refused_request_does_not_pin() -> None:
    admission = Admission("2.0.0")

    refused = admission.refusal(
        typed(
            resume_version=1, runtimeVersion="1.0.0", organizationId="o", tenantId="a"
        )
    )

    assert refused is not None
    assert admission.refusal(typed(organizationId="o", tenantId="b")) is None
    admission.admit(typed(organizationId="o", tenantId="b"))
    assert admission.refusal(typed(organizationId="o", tenantId="a")) is not None


def test_a_request_refused_for_its_runtime_does_not_pin_its_tenant() -> None:
    admission = Admission("2.0.0")

    admission.refusal(
        typed(
            resume_version=2, runtimeVersion="1.0.0", organizationId="o", tenantId="x"
        )
    )
    result = admission.refusal(typed(organizationId="o", tenantId="y"))

    assert result is None


def test_a_typed_request_without_a_tenant_neither_pins_nor_is_refused() -> None:
    admission = Admission("2.0.0")

    assert admission.refusal(typed(organizationId="o")) is None
    admission.admit(typed(organizationId="o"))
    assert admission.refusal(typed(organizationId="o", tenantId="")) is None
    admission.admit(typed(organizationId="o", tenantId=""))
    assert admission.refusal(typed(organizationId="o", tenantId="t1")) is None
    admission.admit(typed(organizationId="o", tenantId="t1"))
    assert admission.refusal(typed(organizationId="o")) is None
    assert admission.refusal(typed(organizationId="o", tenantId="t2")) is not None


def test_the_refusal_texts_name_both_sides() -> None:
    admission = Admission("2.0.0")
    runtime = admission.refusal(typed(resume_version=1, runtimeVersion="1.5.0"))
    admission.admit(typed(organizationId="orgA", tenantId="tenA"))
    tenant = admission.refusal(typed(organizationId="orgB", tenantId="tenB"))

    assert runtime is not None and runtime.error is not None
    assert "1.5.0" in runtime.error and "2.0.0" in runtime.error
    assert tenant is not None and tenant.error is not None
    assert "orgA/tenA" in tenant.error and "orgB/tenB" in tenant.error
