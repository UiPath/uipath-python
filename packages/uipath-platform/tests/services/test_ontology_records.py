import json

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.constants import HEADER_FOLDER_KEY
from uipath.platform.errors import EnrichedException
from uipath.platform.ontology import (
    OntologyProblem,
    OntologyService,
    RecordsAggregateQuery,
    RecordsCountQuery,
    RecordsPage,
    RecordsQuery,
    SqlResult,
)

ONTOLOGY_ID = "c0d9f850-ba58-443e-8c54-0bc4bd68f202"
FOLDER_KEY = "f65ca4a9-5c89-49f5-a144-78e510f6ea6c"

GRAPH = {
    "objects": [
        {
            "name": "SalesOrder",
            "key": "orderNumber",
            "properties": [
                {"name": "orderNumber", "filter": ["eq", "in"]},
                {"name": "netAmount", "measures": ["sum", "avg"], "groupBy": False},
                {
                    "name": "status",
                    "codes": {"A": "not yet processed"},
                    "groupBy": True,
                },
            ],
        },
        {"name": "Customer", "key": "customerNumber", "properties": []},
    ],
    "relationships": [
        {
            "name": "placedBy",
            "from": "SalesOrder",
            "to": "Customer",
            "cardinality": "ONE",
        },
        {
            "name": "ships",
            "from": "SalesOrder",
            "to": "Shipment",
            "cardinality": "MANY",
        },
    ],
}


@pytest.fixture
def service(
    config: UiPathApiConfig, execution_context: UiPathExecutionContext
) -> OntologyService:
    return OntologyService(config=config, execution_context=execution_context)


@pytest.fixture
def api(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/ontology_/api/v1/ontology"


class TestRecordsQueries:
    def test_body_is_written_by_alias_without_empty_parts(self) -> None:
        query = RecordsQuery(
            select=["orderNumber", "placedBy.customerName"],
            any_of=[{"currency": {"eq": "EUR"}}],
            page=RecordsPage(limit=5),
        )
        assert query.body() == {
            "select": ["orderNumber", "placedBy.customerName"],
            "anyOf": [{"currency": {"eq": "EUR"}}],
            "page": {"limit": 5},
        }

    def test_aggregate_writes_group_by_as_the_service_reads_it(self) -> None:
        query = RecordsAggregateQuery(
            group_by=["carrier"], measures={"n": {"count": "trackingNumber"}}
        )
        assert query.body() == {
            "groupBy": ["carrier"],
            "measures": {"n": {"count": "trackingNumber"}},
        }


class TestRecordsReads:
    async def test_read_posts_the_query_and_reads_nested_records(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/SalesOrder",
            method="POST",
            json={
                "data": [
                    {
                        "$id": "SalesOrder/4711",
                        "orderNumber": "4711",
                        "placedBy": {
                            "$id": "Customer/1",
                            "customerName": "Miller Plumbing Ltd",
                        },
                    }
                ],
                "page": {"returned": 1, "hasMore": True},
                "traceId": "t-1",
            },
        )

        answer = await service.read_records_async(
            ONTOLOGY_ID,
            "SalesOrder",
            RecordsQuery(select=["orderNumber", "placedBy.customerName"]),
            folder_key=FOLDER_KEY,
        )

        record = answer.data[0]
        assert record.key == "4711"
        assert record.fields()["placedBy"]["customerName"] == "Miller Plumbing Ltd"
        assert answer.page is not None and answer.page.has_more
        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {
            "select": ["orderNumber", "placedBy.customerName"]
        }
        assert request.headers[HEADER_FOLDER_KEY] == FOLDER_KEY

    async def test_read_asks_for_the_trace_and_lists_its_statements(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/SalesOrder?trace=true",
            method="POST",
            json={
                "data": [],
                "trace": {
                    "events": [
                        {"kind": "statement", "detail": {"sql": "SELECT 1"}},
                        {"kind": "stage", "detail": {}},
                    ]
                },
            },
        )

        answer = await service.read_records_async(
            ONTOLOGY_ID, "SalesOrder", RecordsQuery(), trace=True
        )

        assert answer.statements() == ["SELECT 1"]

    def test_sync_count_sends_an_empty_body_when_nothing_is_asked(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/SalesOrder/count",
            method="POST",
            json={"count": 8},
        )

        assert service.count_records(ONTOLOGY_ID, "SalesOrder").count == 8
        request = httpx_mock.get_request()
        assert request is not None and json.loads(request.content) == {}

    async def test_count_keeps_alternatives(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/SalesOrder/count",
            method="POST",
            json={"count": 2},
        )

        await service.count_records_async(
            ONTOLOGY_ID,
            "SalesOrder",
            RecordsCountQuery(
                any_of=[{"status": {"eq": "A"}}, {"status": {"eq": "B"}}]
            ),
        )

        request = httpx_mock.get_request()
        assert request is not None
        assert json.loads(request.content) == {
            "anyOf": [{"status": {"eq": "A"}}, {"status": {"eq": "B"}}]
        }

    async def test_aggregate_answers_rows_like_sql(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/Shipment/aggregate",
            method="POST",
            json={
                "columns": [{"name": "carrier"}, {"name": "n"}],
                "rows": [{"carrier": "UPS", "n": 5}],
                "rowCount": 1,
            },
        )

        answer = await service.aggregate_records_async(
            ONTOLOGY_ID,
            "Shipment",
            RecordsAggregateQuery(
                group_by=["carrier"], measures={"n": {"count": "trackingNumber"}}
            ),
        )

        assert isinstance(answer, SqlResult)
        assert answer.column_names == ["carrier", "n"]
        assert answer.rows == [{"carrier": "UPS", "n": 5}]

    def test_sync_read_and_aggregate(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/SalesOrder",
            method="POST",
            json={"data": []},
        )
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/SalesOrder/aggregate",
            method="POST",
            json={"columns": [], "rows": [], "rowCount": 0},
        )

        assert (
            service.read_records(ONTOLOGY_ID, "SalesOrder", RecordsQuery()).data == []
        )
        total = service.aggregate_records(
            ONTOLOGY_ID,
            "SalesOrder",
            RecordsAggregateQuery(measures={"total": {"sum": "netAmount"}}),
        )
        assert total.row_count == 0

    async def test_object_names_are_path_encoded(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/Sales%2FOrder",
            method="POST",
            json={"data": []},
        )

        await service.read_records_async(ONTOLOGY_ID, "Sales/Order", RecordsQuery())

    async def test_a_refusal_reads_as_a_problem_with_its_faults(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/Shipment",
            method="POST",
            status_code=400,
            json={
                "code": "UNKNOWN_FIELD",
                "detail": "Field 'deliveryDate' is not defined on Shipment.",
                "errors": [
                    {"pointer": "/select/0", "didYouMean": ["eta"], "fix": "eta"}
                ],
            },
        )

        with pytest.raises(EnrichedException) as refused:
            await service.read_records_async(
                ONTOLOGY_ID, "Shipment", RecordsQuery(select=["deliveryDate"])
            )

        problem = OntologyProblem.of(refused.value)
        assert problem.code == "UNKNOWN_FIELD"
        assert problem.status == 400
        assert problem.errors[0].did_you_mean == ["eta"]

    async def test_an_unreadable_refusal_keeps_its_text(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/records/Shipment",
            method="POST",
            status_code=400,
            text="Bad request",
        )

        with pytest.raises(EnrichedException) as refused:
            await service.read_records_async(ONTOLOGY_ID, "Shipment", RecordsQuery())

        problem = OntologyProblem.of(refused.value)
        assert (problem.detail, problem.status) == ("Bad request", 400)


class TestGraphView:
    async def test_graph_view_is_typed_and_carries_its_version(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/{ONTOLOGY_ID}/graph", json=GRAPH, headers={"ETag": '"v1"'}
        )

        graph = await service.get_graph_view_async(ONTOLOGY_ID)

        assert graph is not None and graph.etag == '"v1"'
        order = graph.object("SalesOrder")
        assert order is not None and order.key == "orderNumber"
        assert order.property("status").codes == {"A": "not yet processed"}
        assert [r.to_one for r in graph.relationships] == [True, False]

    async def test_an_unchanged_graph_is_not_sent_again(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(url=f"{api}/{ONTOLOGY_ID}/graph", status_code=304)

        assert (
            await service.get_graph_view_async(ONTOLOGY_ID, if_none_match='"v1"')
            is None
        )
        request = httpx_mock.get_request()
        assert request is not None and request.headers["if-none-match"] == '"v1"'

    def test_sync_graph_view_and_other_failures_still_raise(
        self, httpx_mock: HTTPXMock, service: OntologyService, api: str
    ) -> None:
        httpx_mock.add_response(url=f"{api}/{ONTOLOGY_ID}/graph", json=GRAPH)
        httpx_mock.add_response(url=f"{api}/{ONTOLOGY_ID}/graph", status_code=304)
        httpx_mock.add_response(url=f"{api}/{ONTOLOGY_ID}/graph", status_code=404)

        graph = service.get_graph_view(ONTOLOGY_ID)
        assert graph is not None and graph.etag is None
        assert service.get_graph_view(ONTOLOGY_ID, if_none_match='"v1"') is None
        with pytest.raises(EnrichedException):
            service.get_graph_view(ONTOLOGY_ID)
