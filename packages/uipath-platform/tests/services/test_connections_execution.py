import base64
import io
import json
from functools import partial
from typing import Any
from unittest.mock import MagicMock

import anyio
import httpx
import pytest
import sniffio
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.common import ExecutionSourceContext, UiPathConfig
from uipath.platform.common._bindings import (
    ConnectionResourceOverwrite,
    _resource_overwrites,
)
from uipath.platform.connections import (
    ConnectionsService,
    ExecuteActivityResult,
    ExecuteFile,
    ExecuteHttpResult,
    ExecutePage,
    ExecuteResult,
)
from uipath.platform.connections import _execution as ex
from uipath.platform.connections._execution import _pagination as pagination
from uipath.platform.constants import HEADER_FOLDER_KEY, HEADER_USER_AGENT
from uipath.platform.orchestrator._folder_service import FolderService

CONNECTION_ID = "conn-123"


@pytest.fixture
def service(
    config: UiPathApiConfig, execution_context: UiPathExecutionContext
) -> ConnectionsService:
    return ConnectionsService(
        config=config,
        execution_context=execution_context,
        folders_service=MagicMock(spec=FolderService),
    )


@pytest.fixture
def instance_url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/elements_/v3/element/instances/{CONNECTION_ID}"


@pytest.fixture
def v4_url(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/elements_/v4/execute"


def page_token(provider_next_page: str = "2") -> str:
    raw = json.dumps({"providerNextPage": provider_next_page}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def paging_headers(has_more: bool = True, token: str | None = None) -> dict[str, str]:
    return {
        "elements-has-more": "true" if has_more else "false",
        "elements-next-page-token": token or page_token(),
    }


def sent(httpx_mock: HTTPXMock, index: int = -1) -> httpx.Request:
    return httpx_mock.get_requests()[index]


class TestBodyPaths:
    def test_body_without_paths_is_untouched(self) -> None:
        body = {"subject": "x", "nested": {"a.b": 1}}
        assert ex.expand_body_paths(body) is body

    def test_dotted_key_becomes_nested(self) -> None:
        assert ex.expand_body_paths(
            {"fields.summary": "x", "fields.project.key": "P", "plain": 1}
        ) == {"fields": {"summary": "x", "project": {"key": "P"}}, "plain": 1}

    def test_indexed_segment(self) -> None:
        assert ex.expand_body_paths({"items[1].name": "b", "tags[0]": "t"}) == {
            "items": [{}, {"name": "b"}],
            "tags": ["t"],
        }

    def test_wildcard_applies_to_every_item(self) -> None:
        assert ex.expand_body_paths(
            {"items[0].id": 1, "items[1].id": 2, "items[*].kind": "k"}
        ) == {"items": [{"id": 1, "kind": "k"}, {"id": 2, "kind": "k"}]}

    def test_wildcard_with_list_value_replaces_list(self) -> None:
        assert ex.expand_body_paths({"items[*]": [1, 2]}) == {"items": [1, 2]}

    def test_wildcard_with_dict_value_merges(self) -> None:
        assert ex.expand_body_paths({"items[0].a": 1, "items[*]": {"b": {"c": 2}}}) == {
            "items": [{"a": 1, "b": {"c": 2}}]
        }

    def test_list_value_on_a_nested_wildcard_path_is_refused(self) -> None:
        with pytest.raises(ValueError, match=r"items\[\*\]\.tags"):
            ex.expand_body_paths({"items[0].id": 1, "items[*].tags": ["a", "b"]})

    def test_caller_body_is_not_changed(self) -> None:
        fields = {"project": "P"}
        tags = [{"name": "a"}]
        body = {
            "fields": fields,
            "fields.summary": "new",
            "tags": tags,
            "tags[*].on": 1,
        }

        expanded = ex.expand_body_paths(body)

        assert expanded == {
            "fields": {"project": "P", "summary": "new"},
            "tags": [{"name": "a", "on": 1}],
        }
        assert fields == {"project": "P"}
        assert tags == [{"name": "a"}]

    def test_value_given_through_a_path_is_not_changed(self) -> None:
        project = {"key": "P"}

        expanded = ex.expand_body_paths(
            {"fields.project": project, "fields.project.id": 7}
        )

        assert expanded == {"fields": {"project": {"key": "P", "id": 7}}}
        assert project == {"key": "P"}


class TestUrlInputs:
    def test_encodes_only_listed_url_values(self) -> None:
        query = {"link": "https://a.com/x?y=1", "other": "https://b.com", "q": "text"}
        encoded = ex.encode_url_inputs(query, ["Link[*]", "q"])
        assert encoded == {
            "link": base64.b64encode(b"https://a.com/x?y=1").decode(),
            "other": "https://b.com",
            "q": "text",
        }
        assert query["link"] == "https://a.com/x?y=1"

    def test_percent_encoded_url_is_recognised(self) -> None:
        assert ex.looks_like_url("https%3A%2F%2Fa.com%2Fx")
        assert not ex.looks_like_url("ftp://a.com")
        assert not ex.looks_like_url("just text")

    def test_paging_parameters_are_never_encoded(self) -> None:
        query = {"nextPage": "https://a.com"}
        assert ex.encode_url_inputs(query, ["nextPage"]) is query

    def test_no_fields_returns_same_query(self) -> None:
        query = {"a": "https://a.com"}
        assert ex.encode_url_inputs(query, None) is query


class TestResponseContent:
    @pytest.mark.parametrize(
        "headers,expected",
        [
            ({"content-type": "application/pdf"}, True),
            ({"content-type": "image/png"}, True),
            ({"Content-Type": "application/octet-stream"}, True),
            ({"content-type": "application/json"}, False),
            (
                {
                    "content-type": "text/csv",
                    "content-disposition": "attachment; filename=a.csv",
                },
                False,
            ),
            ({"content-type": "application/vnd.api+json"}, False),
            ({"content-type": "application/vnd.ms-excel"}, True),
            ({"content-type": "image/svg+xml"}, True),
            (
                {
                    "content-type": "text/html",
                    "content-disposition": "attachment; filename=a.html",
                },
                True,
            ),
            ({}, False),
        ],
    )
    def test_is_file_response(self, headers: dict[str, str], expected: bool) -> None:
        assert ex.is_file_response(headers) is expected

    def test_to_result_parses_json_and_keeps_text(self) -> None:
        assert ex.to_result(httpx.Response(200, json={"a": 1})).body == {"a": 1}
        assert ex.to_result(httpx.Response(200, text="plain")).body == "plain"
        assert ex.to_result(httpx.Response(204)).body == ""

    def test_as_file_applies_to_success_only(self) -> None:
        assert ex.to_result(httpx.Response(200, json={"a": 1}), True).body == b'{"a":1}'
        assert ex.to_result(httpx.Response(404, json={"a": 1}), True).body == {"a": 1}


class TestPagination:
    def test_resolve_max_records(self) -> None:
        assert ex.resolve_max_records(None, "m") is None
        assert ex.resolve_max_records(-1, "m") == float("inf")
        assert ex.resolve_max_records(5, "m") == 5
        for bad in (0, -2, 1.5, True):
            with pytest.raises(ValueError, match="max_records"):
                ex.resolve_max_records(bad, "m")  # type: ignore[arg-type]

    def test_extract_page(self) -> None:
        token = page_token()
        page = ex.extract_page(paging_headers(token=token), [1])
        assert page is not None
        assert page.has_more is True
        assert page.next_page_token == token

    def test_extract_page_none_cases(self) -> None:
        assert ex.extract_page({}, [1]) is None
        assert ex.extract_page(paging_headers(has_more=False), [1]) is None
        assert ex.extract_page(paging_headers(), {"not": "a list"}) is None
        assert ex.extract_page(paging_headers(token=page_token("done")), [1]) is None

    def test_unreadable_token_is_still_a_token(self) -> None:
        page = ex.extract_page(paging_headers(token="!!not-base64!!"), [1])
        assert page is not None and page.next_page_token == "!!not-base64!!"

    def test_unreadable_token_warns_once(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(
            pagination, "_unreadable_token_warning", pagination._WarnOnce()
        )
        with caplog.at_level("WARNING", logger=pagination.logger.name):
            ex.extract_page(paging_headers(token="!!one!!"), [1])
            ex.extract_page(paging_headers(token="!!two!!"), [1])
        assert len(caplog.records) == 1

    def test_page_to_follow(self) -> None:
        page = ExecutePage(has_more=True, next_page_token="t1")
        seen: set[str] = set()

        assert ex.page_to_follow(page, seen, 0) == (True, page)
        assert seen == {"t1"}
        # A token already issued leads back to a page already read
        assert ex.page_to_follow(page, seen, 1) == (False, None)
        # At the cap the page is kept, so the caller can continue from it
        other = ExecutePage(has_more=True, next_page_token="t2")
        assert ex.page_to_follow(other, seen, ex.MAX_FOLLOWED_PAGES) == (False, other)


class TestV4Helpers:
    @pytest.mark.parametrize(
        "version,expected",
        [
            ("4.0.0", True),
            ("v4", True),
            ("12.1", True),
            (" 4.2 ", True),
            ("3.9.9", False),
            ("", False),
            (None, False),
            ("latest", False),
        ],
    )
    def test_uses_v4_engine(self, version: str | None, expected: bool) -> None:
        assert ex.uses_v4_engine(version) is expected

    def test_unwrap_base64_body(self) -> None:
        result = ex.unwrap_v4_response(
            ExecuteResult(
                ok=True,
                status=200,
                body={
                    "status": 200,
                    "headers": {"set-cookie": ["a", "b"], "x": 1, "n": None},
                    "body": base64.b64encode(b"\x00\x01").decode(),
                    "bodyEncoding": "base64",
                },
            )
        )
        assert result.ok and not result.is_vendor_error
        assert result.body == b"\x00\x01"
        assert result.headers == {"set-cookie": "a, b", "x": "1"}

    def test_unwrap_engine_failure_is_not_a_vendor_error(self) -> None:
        result = ex.unwrap_v4_response(
            ExecuteResult(ok=False, status=400, body={"message": "relative url"})
        )
        assert result.status == 400 and not result.ok and not result.is_vendor_error

    def test_unwrap_two_part_answer(self) -> None:
        payload = b"%PDF\r\n--b1\r\nbinary\x00"
        document = (
            b"--b1\r\nContent-Type: application/json\r\n\r\n"
            + json.dumps({"status": 404, "headers": {"a": "b"}}).encode()
            + b"\r\n--b1\r\nContent-Type: application/pdf\r\n\r\n"
            + payload
            + b"\r\n--b1--\r\n"
        )
        result = ex.unwrap_v4_response(
            ExecuteResult(
                ok=True,
                status=200,
                body=document,
                headers={"content-type": 'multipart/mixed; boundary="b1"'},
            )
        )
        assert result.status == 404 and result.is_vendor_error
        assert result.body == payload
        assert result.headers == {"a": "b"}

    def test_truncated_two_part_answer_is_refused(self) -> None:
        document = b'--b1\r\n\r\n{"status": 200}\r\n--b1\r\n\r\npartial'
        with pytest.raises(ValueError, match="incomplete file response"):
            ex.unwrap_v4_response(
                ExecuteResult(
                    ok=True,
                    status=200,
                    body=document,
                    headers={"content-type": "multipart/mixed; boundary=b1"},
                )
            )


class TestProxyResponse:
    def test_vendor_response_is_unwrapped(self) -> None:
        result = ex.unwrap_proxy_response(
            ExecuteResult(
                ok=True,
                status=200,
                body={
                    "code": 404,
                    "statusText": "Not Found",
                    "headers": {"x": "y"},
                    "rawStringBody": "nope",
                },
            )
        )
        assert result.model_dump() == {
            "ok": False,
            "status": 404,
            "status_text": "Not Found",
            "body": "nope",
            "headers": {"x": "y"},
            "is_vendor_error": True,
        }

    def test_parsed_body_wins(self) -> None:
        result = ex.unwrap_proxy_response(
            ExecuteResult(
                ok=True,
                status=200,
                body={"code": 200, "body": {"a": 1}, "rawStringBody": '{"a":1}'},
            )
        )
        assert result.ok and result.body == {"a": 1} and not result.is_vendor_error

    @pytest.mark.parametrize(
        "raw",
        [
            ExecuteResult(ok=False, status=401, body={"code": 200}),
            ExecuteResult(ok=True, status=200, body={"no": "code"}),
            ExecuteResult(ok=True, status=200, body="text"),
        ],
    )
    def test_integration_service_response_is_returned_as_is(
        self, raw: ExecuteResult
    ) -> None:
        result = ex.unwrap_proxy_response(raw)
        assert result.status == raw.status and result.body == raw.body
        assert result.is_vendor_error is False

    def test_header_names_are_lowercase_and_repeats_joined(self) -> None:
        result = ex.unwrap_proxy_response(
            ExecuteResult(
                ok=True,
                status=200,
                body={
                    "code": 200,
                    "headers": {
                        "Content-Type": "text/plain",
                        "Set-Cookie": ["a=1", "b=2"],
                        "X-Count": 3,
                        "X-None": None,
                    },
                },
            )
        )
        assert result.headers == {
            "content-type": "text/plain",
            "set-cookie": "a=1, b=2",
            "x-count": "3",
        }

    @pytest.mark.parametrize("code", [99, 600, 0, -1, 200.5, "200", True, None])
    def test_code_outside_http_range_is_not_a_vendor_response(self, code: Any) -> None:
        raw = ExecuteResult(ok=True, status=200, body={"code": code, "body": "x"})
        result = ex.unwrap_proxy_response(raw)
        assert result.status == 200 and not result.is_vendor_error
        assert result.body == {"code": code, "body": "x"}

    @pytest.mark.parametrize("code,ok", [(100, False), (204, True), (599, False)])
    def test_code_inside_http_range_is_the_vendor_status(
        self, code: int, ok: bool
    ) -> None:
        result = ex.unwrap_proxy_response(
            ExecuteResult(ok=True, status=200, body={"code": code})
        )
        assert result.status == code and result.ok is ok
        assert result.is_vendor_error is (not ok)

    def test_whole_number_float_code_is_accepted(self) -> None:
        result = ex.unwrap_proxy_response(
            ExecuteResult(ok=True, status=200, body={"code": 201.0})
        )
        assert result.status == 201 and isinstance(result.status, int)

    def test_json_null_body_stays_none_without_a_raw_body(self) -> None:
        result = ex.unwrap_proxy_response(
            ExecuteResult(ok=True, status=200, body={"code": 200, "body": None})
        )
        assert result.ok and result.body is None

    def test_serialize_vendor_body(self) -> None:
        assert ex.serialize_vendor_body(None, "m") is None
        assert ex.serialize_vendor_body("a=1&b=2", "m") == "a=1&b=2"
        assert ex.serialize_vendor_body({"a": 1}, "m") == '{"a": 1}'
        assert ex.serialize_vendor_body([1, 2], "m") == "[1, 2]"
        for binary in (b"x", bytearray(b"x"), memoryview(b"x"), io.BytesIO(b"x")):
            with pytest.raises(ValueError, match="m cannot send a binary or file"):
                ex.serialize_vendor_body(binary, "m")


class TestExecuteActivity:
    def test_get(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        version: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?limit=10", json=[{"id": 1}]
        )

        result = service.execute_activity(
            CONNECTION_ID, "tickets", query_params={"limit": "10"}
        )

        assert isinstance(result, ExecuteActivityResult)
        assert result.ok and result.status == 200
        assert result.body == [{"id": 1}]
        assert result.page is None
        request = sent(httpx_mock)
        assert request.method == "GET"
        assert request.content == b""
        assert request.headers["x-uipath-originator"] == "uipath-python"
        assert HEADER_FOLDER_KEY not in request.headers
        assert request.headers[HEADER_USER_AGENT].endswith(
            f"ConnectionsService.execute/{version}"
        )

    def test_non_2xx_is_returned_not_raised(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/tickets", status_code=404, json={"message": "no"}
        )

        result = service.execute_activity(CONNECTION_ID, "tickets")

        assert not result.ok
        assert result.status == 404
        assert result.body == {"message": "no"}
        assert len(httpx_mock.get_requests()) == 1

    def test_server_error_is_not_retried_by_default(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", status_code=503)

        assert service.execute_activity(CONNECTION_ID, "tickets").status == 503
        assert len(httpx_mock.get_requests()) == 1

    def test_post_expands_body_paths(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/issues", json={"id": "1"})

        service.execute_activity(
            CONNECTION_ID,
            "issues",
            "post",
            body={"fields.summary": "x", "key": "K"},
            folder_key="folder-1",
        )

        request = sent(httpx_mock)
        assert request.method == "POST"
        assert json.loads(request.content) == {"fields": {"summary": "x"}, "key": "K"}
        assert request.headers["content-type"] == "application/json"
        assert request.headers[HEADER_FOLDER_KEY] == "folder-1"

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
    def test_write_without_body_sends_empty_object(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        method: str,
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json={})

        service.execute_activity(CONNECTION_ID, "tickets", method)

        assert json.loads(sent(httpx_mock).content) == {}

    def test_delete_carries_no_body(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets/1", status_code=204)

        result = service.execute_activity(
            CONNECTION_ID, "tickets/1", "DELETE", body={"ignored": True}
        )

        assert result.ok and result.body == ""
        assert sent(httpx_mock).content == b""

    def test_object_name_segments_are_encoded(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(json={})

        service.execute_activity(CONNECTION_ID, "curated_get/A B#1")

        assert (
            sent(httpx_mock)
            .url.raw_path.decode()
            .endswith(f"/instances/{CONNECTION_ID}/curated_get/A%20B%231")
        )

    def test_file_upload_is_multipart(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/files", json={"id": "f"})

        service.execute_activity(
            CONNECTION_ID,
            "files",
            "POST",
            body={"title": "Report"},
            files=[
                ExecuteFile(
                    name="file",
                    content=b"%PDF-1",
                    file_name="r.pdf",
                    content_type="application/pdf",
                ),
                ExecuteFile(name="extra", content=b"abc"),
            ],
        )

        request = sent(httpx_mock)
        assert request.headers["content-type"].startswith("multipart/form-data")
        content = request.content
        assert b'name="body"\r\n\r\n{"title": "Report"}' in content
        assert b'name="file"; filename="r.pdf"' in content
        assert b"Content-Type: application/pdf\r\n\r\n%PDF-1" in content
        assert b'name="extra"; filename="file"' in content
        assert b"Content-Type: application/octet-stream\r\n\r\nabc" in content
        assert content.index(b'name="body"') < content.index(b'name="file"')

    def test_file_upload_without_body_has_no_body_part(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/files", json={})

        service.execute_activity(
            CONNECTION_ID,
            "files",
            "POST",
            files=[ExecuteFile(name="file", content=b"abc")],
            body_part_name="meta",
        )

        content = sent(httpx_mock).content
        assert b'name="meta"' not in content and b'name="body"' not in content

    def test_file_download_detected_from_headers(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/files/1/content",
            content=b"\x89PNG",
            headers={"content-type": "image/png"},
        )

        result = service.execute_activity(CONNECTION_ID, "files/1/content")

        assert result.body == b"\x89PNG"

    def test_file_response_forces_bytes(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/export", text="a,b")

        result = service.execute_activity(CONNECTION_ID, "export", file_response=True)

        assert result.body == b"a,b"

    def test_url_input_fields_are_base64_encoded(
        self, httpx_mock: HTTPXMock, service: ConnectionsService
    ) -> None:
        httpx_mock.add_response(json=[])

        service.execute_activity(
            CONNECTION_ID,
            "pages",
            query_params={"url": "https://a.com/x", "q": "t"},
            url_input_fields=["url"],
        )

        params = sent(httpx_mock).url.params
        assert params["url"] == base64.b64encode(b"https://a.com/x").decode()
        assert params["q"] == "t"

    def test_single_page_reports_paging_state(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        token = page_token()
        httpx_mock.add_response(
            url=f"{instance_url}/tickets",
            json=[1, 2],
            headers=paging_headers(token=token),
        )

        result = service.execute_activity(CONNECTION_ID, "tickets")

        assert result.body == [1, 2]
        assert result.page is not None
        assert result.page.has_more and result.page.next_page_token == token

    def test_max_records_follows_pages(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        first, second = page_token("2"), page_token("3")
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?pageSize=2",
            json=[1, 2],
            headers=paging_headers(token=first),
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?pageSize=2&nextPage={first}",
            json=[3, 4],
            headers=paging_headers(token=second),
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?pageSize=2&nextPage={second}",
            json=[5, 6],
            headers=paging_headers(token=page_token("4")),
        )

        result = service.execute_activity(
            CONNECTION_ID, "tickets", query_params={"pageSize": "2"}, max_records=5
        )

        assert result.body == [1, 2, 3, 4, 5]
        # Records remain: the token continues from the page after the last one read
        assert result.page is not None
        assert result.page.next_page_token == page_token("4")
        assert "elements-has-more" not in result.headers
        assert "elements-next-page-token" not in result.headers
        assert len(httpx_mock.get_requests()) == 3

    def test_max_records_all_stops_at_done_token(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        first = page_token("2")
        httpx_mock.add_response(
            url=f"{instance_url}/tickets",
            json=[1],
            headers=paging_headers(token=first),
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?nextPage={first}",
            json=[2],
            headers=paging_headers(token=page_token("DONE")),
        )

        result = service.execute_activity(CONNECTION_ID, "tickets", max_records=-1)

        assert result.body == [1, 2]
        assert result.page is None

    def test_has_more_false_is_not_followed(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/tickets",
            json=[1],
            headers=paging_headers(has_more=False),
        )

        result = service.execute_activity(CONNECTION_ID, "tickets", max_records=-1)

        assert result.body == [1] and result.page is None
        assert len(httpx_mock.get_requests()) == 1

    def test_repeated_page_token_stops_paging(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        token = page_token("2")
        httpx_mock.add_response(
            url=f"{instance_url}/tickets", json=[1], headers=paging_headers(token=token)
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?nextPage={token}",
            json=[2],
            headers=paging_headers(token=token),
        )

        result = service.execute_activity(CONNECTION_ID, "tickets", max_records=-1)

        assert result.body == [1, 2]
        # The token leads back to a page already read: nothing to continue from
        assert result.page is None
        assert len(httpx_mock.get_requests()) == 2

    def test_paging_stops_at_the_page_cap(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(pagination, "MAX_FOLLOWED_PAGES", 2)
        tokens = [page_token(str(index)) for index in range(2, 5)]
        httpx_mock.add_response(
            url=f"{instance_url}/tickets",
            json=[1],
            headers=paging_headers(token=tokens[0]),
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?nextPage={tokens[0]}",
            json=[2],
            headers=paging_headers(token=tokens[1]),
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?nextPage={tokens[1]}",
            json=[3],
            headers=paging_headers(token=tokens[2]),
        )

        result = service.execute_activity(CONNECTION_ID, "tickets", max_records=-1)

        assert result.body == [1, 2, 3]
        assert result.page is not None
        assert result.page.next_page_token == tokens[2]
        assert len(httpx_mock.get_requests()) == 3

    def test_max_records_within_first_page_keeps_page(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/tickets", json=[1, 2], headers=paging_headers()
        )

        result = service.execute_activity(CONNECTION_ID, "tickets", max_records=2)

        assert result.body == [1, 2]
        assert result.page is not None
        assert len(httpx_mock.get_requests()) == 1

    def test_failed_page_is_the_result(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        first = page_token("2")
        httpx_mock.add_response(
            url=f"{instance_url}/tickets",
            json=[1],
            headers=paging_headers(token=first),
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?nextPage={first}",
            status_code=500,
            json={"message": "boom"},
        )

        result = service.execute_activity(CONNECTION_ID, "tickets", max_records=10)

        assert result.status == 500 and result.body == {"message": "boom"}

    def test_opt_in_retry(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _: None)
        httpx_mock.add_response(url=f"{instance_url}/tickets", status_code=503)
        httpx_mock.add_exception(httpx.ConnectError("down"))
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[1])

        result = service.execute_activity(CONNECTION_ID, "tickets", max_retries=2)

        assert result.ok and result.body == [1]
        assert len(httpx_mock.get_requests()) == 3

    @pytest.mark.parametrize("backend", ["asyncio", "trio"])
    def test_async_retry_waits_on_any_backend(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
        backend: str,
    ) -> None:
        # Run with anyio.run: an async test here always runs on asyncio
        waits: list[str] = []
        real_sleep = anyio.sleep

        async def no_wait(delay: float) -> None:
            waits.append(sniffio.current_async_library())
            await real_sleep(0)

        monkeypatch.setattr("anyio.sleep", no_wait)
        httpx_mock.add_response(url=f"{instance_url}/tickets", status_code=503)
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[1])

        result = anyio.run(
            partial(
                service.execute_activity_async,
                CONNECTION_ID,
                "tickets",
                max_retries=1,
            ),
            backend=backend,
        )

        assert result.ok and result.body == [1]
        assert waits == [backend]

    def test_retry_gives_up_with_last_response(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _: None)
        httpx_mock.add_response(
            url=f"{instance_url}/tickets", status_code=503, is_reusable=True
        )

        result = service.execute_activity(CONNECTION_ID, "tickets", max_retries=1)

        assert result.status == 503
        assert len(httpx_mock.get_requests()) == 2

    def test_post_is_not_retried_unless_listed(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _: None)
        httpx_mock.add_response(
            url=f"{instance_url}/tickets", status_code=503, is_reusable=True
        )

        service.execute_activity(CONNECTION_ID, "tickets", "POST", max_retries=2)
        assert len(httpx_mock.get_requests()) == 1

        service.execute_activity(
            CONNECTION_ID, "tickets", "POST", max_retries=2, retry_methods=["post"]
        )
        assert len(httpx_mock.get_requests()) == 4

    def test_client_error_is_not_retried(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", status_code=400)

        service.execute_activity(CONNECTION_ID, "tickets", max_retries=3)

        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.parametrize(
        "kwargs,message",
        [
            ({"connection_id": "", "object_name": "t"}, "connection_id is required"),
            ({"connection_id": "c", "object_name": ""}, "object_name is required"),
            ({"connection_id": "c", "object_name": "t", "method": "HEAD"}, "method"),
            ({"connection_id": "c", "object_name": "../other/tickets"}, "path segment"),
            ({"connection_id": "c", "object_name": "a/./b"}, "path segment"),
            ({"connection_id": "..", "object_name": "tickets"}, "connection_id"),
            (
                {"connection_id": "c", "object_name": "t", "max_records": 0},
                "max_records",
            ),
            (
                {
                    "connection_id": "c",
                    "object_name": "t",
                    "files": [ExecuteFile(name="", content=b"x")],
                },
                "needs a name",
            ),
            (
                {
                    "connection_id": "c",
                    "object_name": "t",
                    "folder_key": "k",
                    "folder_path": "p",
                },
                "Only one of folder_key or folder_path",
            ),
        ],
    )
    def test_validation(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        kwargs: dict[str, Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.execute_activity(**kwargs)
        assert httpx_mock.get_requests() == []

    def test_connection_overwrite_is_applied(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        base_url: str,
        org: str,
        tenant: str,
    ) -> None:
        httpx_mock.add_response(
            url=f"{base_url}{org}{tenant}/elements_/v3/element/instances/mapped/tickets",
            json=[],
        )
        token = _resource_overwrites.set(
            {
                f"connection.{CONNECTION_ID}": ConnectionResourceOverwrite(
                    resource_type="connection",
                    connection_id="mapped",
                    folder_key="mapped-folder",
                )
            }
        )
        try:
            service.execute_activity(CONNECTION_ID, "tickets", folder_path="Shared")
        finally:
            _resource_overwrites.reset(token)

        assert sent(httpx_mock).headers[HEADER_FOLDER_KEY] == "mapped-folder"

    async def test_async_get_and_paging(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        first = page_token("2")
        httpx_mock.add_response(
            url=f"{instance_url}/tickets",
            json=[1],
            headers=paging_headers(token=first),
        )
        httpx_mock.add_response(
            url=f"{instance_url}/tickets?nextPage={first}",
            json=[2],
            headers=paging_headers(has_more=False),
        )

        result = await service.execute_activity_async(
            CONNECTION_ID, "tickets", max_records=-1
        )

        assert result.body == [1, 2]

    async def test_async_non_2xx_is_returned(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/tickets", status_code=401, text="denied"
        )

        result = await service.execute_activity_async(
            CONNECTION_ID, "tickets", "POST", body={"a.b": 1}
        )

        assert result.status == 401 and result.body == "denied"
        assert json.loads(sent(httpx_mock).content) == {"a": {"b": 1}}


class TestExecuteActivityV4:
    def test_runs_on_the_v4_engine(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, v4_url: str
    ) -> None:
        httpx_mock.add_response(
            url=v4_url,
            json={"status": 200, "headers": {"x-v": ["a", "b"]}, "body": {"ts": "1"}},
            headers=paging_headers(),
        )

        result = service.execute_activity(
            CONNECTION_ID,
            "SendMessageToChannel",
            "POST",
            connector_version="4.0.0",
            connector_key="uipath-salesforce-slack",
            query_params={"send_as": "bot"},
            headers={"X-Trace": "t"},
            body={"channel": "C1", "blocks[0].type": "section"},
            folder_key="f1",
        )

        assert isinstance(result, ExecuteActivityResult)
        assert result.model_dump() == {
            "ok": True,
            "status": 200,
            "status_text": "",
            "body": {"ts": "1"},
            "headers": {"x-v": "a, b"},
            "page": None,
        }
        request = sent(httpx_mock)
        assert request.method == "POST"
        assert request.url.query == b""
        assert request.headers[HEADER_FOLDER_KEY] == "f1"
        assert "x-trace" not in request.headers
        assert json.loads(request.content) == {
            "context": {
                "connectionId": CONNECTION_ID,
                "connectorKey": "uipath-salesforce-slack",
                "script": {"reference": "SendMessageToChannel"},
            },
            "request": {
                "body": {"channel": "C1", "blocks": [{"type": "section"}]},
                "query": {"send_as": "bot"},
                "headers": {"X-Trace": "t"},
            },
        }
        assert len(httpx_mock.get_requests()) == 1

    def test_script_ref_overrides_object_name_and_empty_request(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, v4_url: str
    ) -> None:
        httpx_mock.add_response(url=v4_url, json={"status": 200, "body": []})

        service.execute_activity(
            CONNECTION_ID,
            "ListChannels",
            "POST",
            connector_version="v5",
            connector_key="uipath-x",
            script_ref="scripts/list-channels",
        )

        assert json.loads(sent(httpx_mock).content) == {
            "context": {
                "connectionId": CONNECTION_ID,
                "connectorKey": "uipath-x",
                "script": {"reference": "scripts/list-channels"},
            },
            # A write without a body is not given `{}` on the version 4 engine
            "request": {},
        }

    def test_vendor_error_is_returned(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, v4_url: str
    ) -> None:
        httpx_mock.add_response(
            url=v4_url, json={"status": 404, "body": {"error": "channel_not_found"}}
        )

        result = service.execute_activity(
            CONNECTION_ID, "GetChannel", connector_version="4.0.0", connector_key="k"
        )

        assert not result.ok and result.status == 404
        assert result.body == {"error": "channel_not_found"}
        assert not hasattr(result, "is_vendor_error")

    def test_engine_failure_is_returned_as_is(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, v4_url: str
    ) -> None:
        httpx_mock.add_response(
            url=v4_url, status_code=400, json={"error": "unknown script"}
        )

        result = service.execute_activity(
            CONNECTION_ID, "Nope", connector_version="4.0.0", connector_key="k"
        )

        assert result.status == 400 and result.body == {"error": "unknown script"}

    def test_older_version_stays_on_v3(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        assert service.execute_activity(
            CONNECTION_ID, "tickets", connector_version="3.9.0"
        ).ok

    @pytest.mark.parametrize(
        "kwargs,message",
        [
            ({"headers": {"X": "1"}}, "headers is not supported"),
            ({"script_ref": "s"}, "script_ref is not supported"),
            (
                {"script_ref": "s", "headers": {"X": "1"}},
                "script_ref, headers are not supported by execute_activity "
                "without a version 4 connector",
            ),
        ],
    )
    def test_v4_only_options_are_refused_on_v3(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        kwargs: dict[str, Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.execute_activity(CONNECTION_ID, "tickets", **kwargs)
        assert httpx_mock.get_requests() == []

    def test_retry_follows_the_activity_method(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        v4_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _: None)
        httpx_mock.add_response(url=v4_url, status_code=503, is_reusable=True)
        v4 = {"connector_version": "4.0.0", "connector_key": "k"}

        service.execute_activity(CONNECTION_ID, "Send", "POST", max_retries=2, **v4)
        assert len(httpx_mock.get_requests()) == 1

        service.execute_activity(CONNECTION_ID, "List", "GET", max_retries=2, **v4)
        assert len(httpx_mock.get_requests()) == 4

    @pytest.mark.parametrize(
        "kwargs,message",
        [
            ({}, "connector_key is required"),
            (
                {
                    "connector_key": "k",
                    "files": [ExecuteFile(name="file", content=b"x")],
                },
                "files is not supported by execute_activity on a version 4 connector",
            ),
            ({"connector_key": "k", "body_part_name": "p"}, "body_part_name is not"),
            ({"connector_key": "k", "url_input_fields": ["u"]}, "url_input_fields is"),
            ({"connector_key": "k", "file_response": True}, "file_response is not"),
            (
                {"connector_key": "k", "file_response": True, "max_records": 5},
                "file_response, max_records are not supported",
            ),
            ({"connector_key": "k", "max_records": 0}, "max_records"),
        ],
    )
    def test_validation(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        kwargs: dict[str, Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.execute_activity(
                CONNECTION_ID, "Send", "POST", connector_version="4.0.0", **kwargs
            )
        assert httpx_mock.get_requests() == []

    def test_unset_v3_options_are_accepted(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, v4_url: str
    ) -> None:
        httpx_mock.add_response(url=v4_url, json={"status": 200})

        assert service.execute_activity(
            CONNECTION_ID,
            "Send",
            "POST",
            connector_version="4.0.0",
            connector_key="k",
            files=[],
            url_input_fields=[],
            file_response=False,
        ).ok

    async def test_async(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, v4_url: str
    ) -> None:
        httpx_mock.add_response(url=v4_url, json={"status": 201, "body": {"id": 1}})

        result = await service.execute_activity_async(
            CONNECTION_ID,
            "Create",
            "POST",
            connector_version="4.0.0",
            connector_key="k",
            body={"a.b": 1},
        )

        assert result.ok and result.status == 201 and result.body == {"id": 1}
        assert json.loads(sent(httpx_mock).content)["request"] == {
            "body": {"a": {"b": 1}}
        }


class TestExecuteHttp:
    def test_v3_passthrough(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/http-request",
            json={
                "code": 201,
                "statusText": "Created",
                "headers": {"x-v": "1"},
                "body": {"id": 7},
            },
        )

        result = service.execute_http(
            CONNECTION_ID,
            "/v2/tickets",
            "POST",
            headers={"X-Src": "app"},
            query_params={"notify": "true"},
            body={"subject": "s"},
            folder_key="f1",
        )

        assert isinstance(result, ExecuteHttpResult)
        assert result.model_dump() == {
            "ok": True,
            "status": 201,
            "status_text": "Created",
            "body": {"id": 7},
            "headers": {"x-v": "1"},
            "is_vendor_error": False,
        }
        request = sent(httpx_mock)
        assert request.method == "POST"
        assert request.headers[HEADER_FOLDER_KEY] == "f1"
        assert json.loads(request.content) == {
            "method": "POST",
            "url": "/v2/tickets",
            "headers": {"X-Src": "app"},
            "query": {"notify": "true"},
            "body": '{"subject": "s"}',
        }

    def test_v3_minimal_request_and_string_body(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/http-request", json={"code": 200}, is_reusable=True
        )

        service.execute_http(CONNECTION_ID, "/v2/tickets")
        assert json.loads(sent(httpx_mock).content) == {
            "method": "GET",
            "url": "/v2/tickets",
        }

        service.execute_http(CONNECTION_ID, "/v2/tickets", "PUT", body="raw")
        assert json.loads(sent(httpx_mock).content)["body"] == "raw"

    def test_v3_vendor_error(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/http-request",
            json={"code": 404, "rawStringBody": "missing"},
        )

        result = service.execute_http(CONNECTION_ID, "/v2/none")

        assert not result.ok and result.status == 404
        assert result.is_vendor_error and result.body == "missing"

    def test_integration_service_failure_is_not_a_vendor_error(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/http-request",
            status_code=403,
            json={"message": "forbidden"},
        )

        result = service.execute_http(CONNECTION_ID, "/v2/tickets")

        assert result.status == 403 and not result.is_vendor_error
        assert result.body == {"message": "forbidden"}

    def test_retry_follows_vendor_method(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _: None)
        httpx_mock.add_response(
            url=f"{instance_url}/http-request", status_code=502, is_reusable=True
        )

        service.execute_http(CONNECTION_ID, "/x", "POST", max_retries=2)
        assert len(httpx_mock.get_requests()) == 1

        service.execute_http(CONNECTION_ID, "/x", "GET", max_retries=2)
        assert len(httpx_mock.get_requests()) == 4

    @pytest.mark.parametrize(
        "kwargs,message",
        [
            ({"connection_id": "c", "url": ""}, "url is required"),
            ({"connection_id": "", "url": "/x"}, "connection_id is required"),
            ({"connection_id": "..", "url": "/x"}, "connection_id"),
            (
                {"connection_id": "c", "url": "/x", "method": "POST", "body": b"x"},
                "cannot send a binary or file body",
            ),
            (
                {
                    "connection_id": "c",
                    "url": "/x",
                    "method": "POST",
                    "body": bytearray(b"x"),
                },
                "cannot send a binary or file body",
            ),
            (
                {
                    "connection_id": "c",
                    "url": "/x",
                    "method": "POST",
                    "body": io.BytesIO(b"x"),
                },
                "cannot send a binary or file body",
            ),
        ],
    )
    def test_validation(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        kwargs: dict[str, Any],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.execute_http(**kwargs)
        assert httpx_mock.get_requests() == []

    def test_execute_http_has_no_version_4_arguments(
        self, service: ConnectionsService
    ) -> None:
        for name in ("connector_version", "connector_key", "file"):
            with pytest.raises(TypeError, match=name):
                service.execute_http(CONNECTION_ID, "/x", **{name: "4.0.0"})

    async def test_async(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/http-request", json={"code": 500, "body": {"e": 1}}
        )

        result = await service.execute_http_async(CONNECTION_ID, "/x")

        assert result.status == 500 and result.is_vendor_error
        assert result.body == {"e": 1}


class TestRenewedToken:
    """A token renewed during a job replaces the one the client was built with."""

    @pytest.fixture
    def renewed(
        self, service: ConnectionsService, monkeypatch: pytest.MonkeyPatch
    ) -> list[str]:
        tokens = ["first", "second", "third"]
        service._config.secret_from_environment = True
        monkeypatch.setattr(service, "_current_secret", lambda: tokens.pop(0))
        return tokens

    def test_each_call_sends_the_current_token(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        renewed: list[str],
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])
        httpx_mock.add_response(url=f"{instance_url}/http-request", json={"code": 200})

        service.execute_activity(CONNECTION_ID, "tickets")
        service.execute_http(CONNECTION_ID, "/x")

        assert [r.headers["authorization"] for r in httpx_mock.get_requests()] == [
            "Bearer first",
            "Bearer second",
        ]

    def test_a_retry_sends_the_current_token(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        renewed: list[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _: None)
        httpx_mock.add_response(url=f"{instance_url}/tickets", status_code=503)
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        assert service.execute_activity(CONNECTION_ID, "tickets", max_retries=1).ok

        assert [r.headers["authorization"] for r in httpx_mock.get_requests()] == [
            "Bearer first",
            "Bearer second",
        ]

    async def test_async_call_sends_the_current_token(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        renewed: list[str],
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        await service.execute_activity_async(CONNECTION_ID, "tickets")

        assert sent(httpx_mock).headers["authorization"] == "Bearer first"

    def test_an_explicit_secret_is_sent_as_is(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])
        expected = service._client.headers["authorization"]

        service.execute_activity(CONNECTION_ID, "tickets")

        assert sent(httpx_mock).headers["authorization"] == expected


def test_sdk_exposes_the_execute_methods_on_connections() -> None:
    from uipath.platform import UiPath

    sdk = UiPath(base_url="https://test.uipath.com/org/tenant", secret="secret")

    assert isinstance(sdk.connections, ConnectionsService)
    for name in (
        "execute_activity",
        "execute_activity_async",
        "execute_http",
        "execute_http_async",
    ):
        assert callable(getattr(sdk.connections, name))
    assert not hasattr(sdk, "integration_service")


class TestTracedInputs:
    def test_only_non_sensitive_arguments_are_kept(self) -> None:
        from uipath.platform.connections._execution_service import (
            _traced_inputs,
        )

        assert _traced_inputs(
            {
                "self": object(),
                "connection_id": "c",
                "object_name": "tickets",
                "method": "POST",
                "body": {"password": "p"},
                "headers": {"X-Api-Key": "k"},
                "query_params": {"token": "t"},
                "files": [ExecuteFile(name="f", content=b"x")],
                "file": ExecuteFile(name="f", content=b"x"),
                "connector_key": "uipath-x",
                "folder_key": "f1",
                "max_records": 5,
            }
        ) == {
            "connection_id": "c",
            "object_name": "tickets",
            "method": "POST",
            "connector_key": "uipath-x",
            "folder_key": "f1",
            "max_records": 5,
        }

    @pytest.mark.parametrize(
        "url,expected",
        [
            ("/v2/tickets?api_key=secret", "/v2/tickets"),
            (
                "https://user:pass@api.example.com/v2/t?token=s#frag",
                "https://api.example.com/v2/t",
            ),
        ],
    )
    def test_url_keeps_no_query_or_credentials(self, url: str, expected: str) -> None:
        from uipath.platform.connections._execution_service import (
            _traced_inputs,
        )

        assert _traced_inputs({"connection_id": "c", "url": url}) == {
            "connection_id": "c",
            "url": expected,
        }

    def test_object_name_dots_inside_a_segment_are_allowed(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/files/report..v1.pdf", json={})

        assert service.execute_activity(CONNECTION_ID, "files/report..v1.pdf").ok


class TestExecutableHeaders:
    """The access policy headers on an execute call: the automation that makes the call."""

    PROCESS_KEY = "6f1c2a3b-4d5e-4f60-8a7b-9c0d1e2f3a4b"

    @pytest.fixture(autouse=True)
    def _deployed_job(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> Any:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("UIPATH_JOB_KEY", "job-key-abc")
        monkeypatch.setenv("UIPATH_PROCESS_UUID", self.PROCESS_KEY)
        monkeypatch.delenv("UIPATH_IS_DEBUG", raising=False)
        UiPathConfig.reset()
        yield
        UiPathConfig.reset()

    def test_execute_activity_in_a_job(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        service.execute_activity(CONNECTION_ID, "tickets")

        request = sent(httpx_mock)
        assert request.headers["x-uipath-is-executable-type"] == "Agent"
        assert request.headers["x-uipath-is-executable-id"] == self.PROCESS_KEY

    def test_execute_http_in_a_job_keeps_vendor_headers_in_the_body(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{instance_url}/http-request",
            json={"code": 200, "statusText": "OK", "headers": {}, "body": {}},
        )

        service.execute_http(
            CONNECTION_ID,
            "/v2/tickets",
            "GET",
            headers={"x-uipath-is-executable-type": "AgenticProcess"},
        )

        request = sent(httpx_mock)
        assert request.headers["x-uipath-is-executable-type"] == "Agent"
        assert request.headers["x-uipath-is-executable-id"] == self.PROCESS_KEY
        # A vendor header goes to the vendor in the proxy body, not to Integration Service.
        assert json.loads(request.content)["headers"] == {
            "x-uipath-is-executable-type": "AgenticProcess"
        }

    async def test_execute_activity_async_in_a_job(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        await service.execute_activity_async(CONNECTION_ID, "tickets")

        request = sent(httpx_mock)
        assert request.headers["x-uipath-is-executable-id"] == self.PROCESS_KEY

    def test_debug_run_sends_no_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_IS_DEBUG", "true")
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        service.execute_activity(CONNECTION_ID, "tickets")

        request = sent(httpx_mock)
        assert "x-uipath-is-executable-type" not in request.headers
        assert "x-uipath-is-executable-id" not in request.headers

    def test_local_run_sends_no_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("UIPATH_JOB_KEY", raising=False)
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        service.execute_activity(CONNECTION_ID, "tickets")

        request = sent(httpx_mock)
        assert "x-uipath-is-executable-type" not in request.headers
        assert "x-uipath-is-executable-id" not in request.headers

    @pytest.mark.parametrize("source", ["playground", "eval"])
    def test_playground_or_eval_run_sends_no_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        source: str,
    ) -> None:
        # `uipath dev` and `uipath eval` run a job's code as a debug run.
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        with ExecutionSourceContext(source):
            service.execute_activity(CONNECTION_ID, "tickets")

        request = sent(httpx_mock)
        assert "x-uipath-is-executable-type" not in request.headers
        assert "x-uipath-is-executable-id" not in request.headers

    def test_runtime_source_sends_the_headers(
        self, httpx_mock: HTTPXMock, service: ConnectionsService, instance_url: str
    ) -> None:
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        with ExecutionSourceContext("runtime"):
            service.execute_activity(CONNECTION_ID, "tickets")

        request = sent(httpx_mock)
        assert request.headers["x-uipath-is-executable-type"] == "Agent"
        assert request.headers["x-uipath-is-executable-id"] == self.PROCESS_KEY

    def test_each_retry_sends_the_headers_once(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Integration Service answers 400 to an executable header that comes two times.
        monkeypatch.setattr("time.sleep", lambda _: None)
        httpx_mock.add_response(url=f"{instance_url}/tickets", status_code=503)
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[1])

        result = service.execute_activity(CONNECTION_ID, "tickets", max_retries=1)

        assert result.ok
        requests = httpx_mock.get_requests()
        assert len(requests) == 2
        for request in requests:
            assert request.headers.get_list("x-uipath-is-executable-type") == ["Agent"]
            assert request.headers.get_list("x-uipath-is-executable-id") == [
                self.PROCESS_KEY
            ]

    @pytest.mark.parametrize(
        "raw",
        [
            "6F1C2A3B4D5E4F608A7B9C0D1E2F3A4B",
            "urn:uuid:6f1c2a3b-4d5e-4f60-8a7b-9c0d1e2f3a4b",
            "  {6F1C2A3B-4D5E-4F60-8A7B-9C0D1E2F3A4B}  ",
        ],
        ids=["no-hyphens", "urn", "braces-and-spaces"],
    )
    def test_process_key_in_another_guid_form_is_sent_canonical(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        instance_url: str,
        monkeypatch: pytest.MonkeyPatch,
        raw: str,
    ) -> None:
        # The AuthZ engine reads only the "D" form: lower case, with hyphens.
        monkeypatch.setenv("UIPATH_PROCESS_UUID", raw)
        UiPathConfig.reset()
        httpx_mock.add_response(url=f"{instance_url}/tickets", json=[])

        service.execute_activity(CONNECTION_ID, "tickets")

        assert sent(httpx_mock).headers["x-uipath-is-executable-id"] == self.PROCESS_KEY

    def test_service_url_override_keeps_the_headers(
        self,
        httpx_mock: HTTPXMock,
        service: ConnectionsService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UIPATH_SERVICE_URL_ELEMENTS", "http://localhost:8123")
        httpx_mock.add_response(json=[])

        service.execute_activity(CONNECTION_ID, "tickets")

        request = sent(httpx_mock)
        assert request.url.host == "localhost"
        assert request.headers["x-uipath-is-executable-type"] == "Agent"
        assert request.headers["x-uipath-is-executable-id"] == self.PROCESS_KEY
