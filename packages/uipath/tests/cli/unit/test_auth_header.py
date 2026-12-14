from typing import Any

import pytest

from uipath._cli._utils._auth_header import with_current_access_token


def test_replaces_the_jobs_starting_token_with_the_hosts_token(
    job_token_host: Any,
) -> None:
    headers = {"Authorization": "Bearer start-token", "X-Other": "kept"}

    result = with_current_access_token(headers)

    assert result == {"Authorization": "Bearer host-token", "X-Other": "kept"}
    assert headers["Authorization"] == "Bearer start-token", (
        "the caller's dict is untouched"
    )
    assert job_token_host.requests == [None]


def test_asks_the_host_again_on_every_call(job_token_host: Any) -> None:
    answers = iter(["host-1", "host-2"])
    job_token_host.answer = lambda scopes: next(answers)
    headers = {"Authorization": "Bearer start-token"}

    first = with_current_access_token(headers)
    second = with_current_access_token(headers)

    assert first == {"Authorization": "Bearer host-1"}
    assert second == {"Authorization": "Bearer host-2"}


def test_leaves_another_token_alone_without_asking_the_host(
    job_token_host: Any,
) -> None:
    assert with_current_access_token({"Authorization": "Bearer caller-token"}) == {
        "Authorization": "Bearer caller-token"
    }
    assert job_token_host.requests == []


def test_leaves_the_bearer_alone_when_no_host_is_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UIPATH_JOB_KEY", "3f2504e0-4f89-11d3-9a0c-0305e82c3301")
    monkeypatch.setenv("UIPATH_ACCESS_TOKEN", "start-token")

    assert with_current_access_token({"Authorization": "Bearer start-token"}) == {
        "Authorization": "Bearer start-token"
    }


def test_keeps_the_bearer_when_the_host_fails(job_token_host: Any) -> None:
    def fail(scopes: str | None) -> str:
        raise RuntimeError("host unavailable")

    job_token_host.answer = fail

    assert with_current_access_token({"Authorization": "Bearer start-token"}) == {
        "Authorization": "Bearer start-token"
    }
    assert job_token_host.requests == [None]


@pytest.mark.parametrize(
    "headers",
    [{"X-Other": "kept"}, {"Authorization": "Basic start-token"}],
    ids=["no-authorization", "not-a-bearer"],
)
def test_leaves_headers_without_a_bearer_alone(
    job_token_host: Any, headers: dict[str, str]
) -> None:
    assert with_current_access_token(headers) == headers
    assert job_token_host.requests == []
