import json
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.errors import (
    OperationFailedException,
    SummarizationNotEnabledError,
    SummarizationTimeoutError,
)
from uipath.platform.orchestrator import AttachmentsService, FolderService
from uipath.platform.summarization import (
    Checklist,
    ChecklistDraft,
    ChecklistItem,
    ChecklistKeyFact,
    Judgement,
    SummarizationService,
    sections_from_prompt,
)

FOLDER_KEY = "61eb0159-86d3-48b7-96ca-3dc76724777f"
SUMMARY_RUN_ID = "983dbbeb-7956-4662-f20a-08df49a82b2a"
SECOND_RUN_ID = "33a4147c-5d21-478b-b9c5-08df4a78eccd"
JUDGE_RUN_ID = "cb1bc115-fb26-4f58-8de5-08df4a7b0a30"
DRAFT_RUN_ID = "a049af88-34b6-43ca-f20b-08df49a82b2a"
BUCKET_ID = "7f3c2a10-9d84-4e1b-b6a5-2c0e8f4d1a93"
SECOND_BUCKET_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
SIGNED_URI = "https://storage.example.net/runs/output.json?sig=read-only"
V20 = "#UiPath.Vdbs.Domain.Api.V20Models"

PROMPT = (
    "# Parties\nWho billed whom.\n## Seller\nThe vendor.\n# Amounts\nThe total due."
)
CHECKLIST: dict[str, Any] = {
    "keyFacts": [
        {"id": "f1", "text": "The total is 1,250.00 EUR.", "importance": "mustHave"}
    ],
    "forbiddenClaims": [{"id": "x1", "text": "The invoice is overdue."}],
    "rubric": [{"id": "r1", "text": "Names both parties.", "kind": "must"}],
}

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"total": {"type": "number", "description": "Invoice total"}},
}

JUDGE_OUTPUT: dict[str, Any] = {
    "scores": {
        "passed": False,
        "coverage": 0.83,
        "faithfulness": 1,
        "adherence": 1.0,
        "structure": 0.5,
        "citationAccuracy": 1.0,
        "mustHaveMissed": ["f5"],
        "unsupportedClaims": ["c2"],
        "contradictedClaims": [],
        "forbiddenAsserted": ["x1"],
        "miscitedClaims": [3],
        "partialCitations": ["c4"],
    },
    "verdicts": [{"id": "f5", "verdict": "missed"}],
}

DRAFT_OUTPUT: dict[str, Any] = {
    "keyFacts": [
        {
            "id": "k9",
            "text": " The invoice total is 1,250.00 EUR. ",
            "importance": "mustHave",
            "detail": "Grand total, VAT included.",
            "pages": [1, 0, "2"],
            "summarySection": ["Amounts"],
        },
        {
            "id": "k10",
            "text": "Billed to Northwind.",
            "importance": "niceToHave",
            "detail": "Billed to Northwind.",
            "page": 2,
        },
        {"text": "", "importance": "mustHave"},
        {"text": "Unknown importance.", "importance": "critical"},
        "not an object",
    ],
    "rubric": [
        {
            "text": "States who issued it.",
            "kind": "must",
            "summarySection": ["Parties"],
        },
        {"text": "No speculation.", "kind": "mustNot"},
        {"text": "Bad kind.", "kind": "should"},
    ],
    "slots": [{"name": "total"}],
    "drafter": {"model": "gemini-3.8-flash"},
    "cut": {"statements": 2, "facts": 0},
}


@pytest.fixture
def ecs(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/ecs_/v2"


@pytest.fixture
def service(
    config: UiPathApiConfig,
    execution_context: UiPathExecutionContext,
    monkeypatch: pytest.MonkeyPatch,
) -> SummarizationService:
    monkeypatch.delenv("UIPATH_FOLDER_KEY", raising=False)
    monkeypatch.delenv("UIPATH_FOLDER_PATH", raising=False)
    return SummarizationService(
        config=config,
        execution_context=execution_context,
        folders_service=FolderService(
            config=config, execution_context=execution_context
        ),
        attachments_service=AttachmentsService(
            config=config, execution_context=execution_context
        ),
        polling_interval=0,
    )


def _summary_run(
    run_id: str = SUMMARY_RUN_ID,
    bucket: str | None = BUCKET_ID,
    status: str = "Successful",
    odata_type: str = f"{V20}.SummarizationPipelineRun",
) -> dict[str, Any]:
    run: dict[str, Any] = {"runId": run_id, "status": status, "@odata.type": odata_type}
    if bucket is not None:
        run["digitizerBucketId"] = bucket
    return run


def _add_run(httpx_mock: HTTPXMock, ecs: str, run: dict[str, Any]) -> None:
    httpx_mock.add_response(url=f"{ecs}/pipelineruns/{run['runId']}", json=run)


def _add_output(
    httpx_mock: HTTPXMock, ecs: str, run_id: str, output: dict[str, Any]
) -> None:
    httpx_mock.add_response(
        url=f"{ecs}/pipelineruns/{run_id}/getreaduri",
        json={"uri": SIGNED_URI, "isProxied": False},
    )
    httpx_mock.add_response(url=SIGNED_URI, json=output)


def _run_once_body(httpx_mock: HTTPXMock) -> dict[str, Any]:
    posts = [r for r in httpx_mock.get_requests() if r.method == "POST"]
    assert len(posts) == 1
    body: dict[str, Any] = json.loads(posts[0].content)
    return body


class TestSectionsFromPrompt:
    def test_nests_headings_and_skips_fenced_code(self) -> None:
        prompt = (
            "Intro\n# Parties\n## Seller ##\n### Address\n## Buyer\n"
            "```\n# Not a heading\n```\n# Amounts\n#NoSpace\n"
        )

        assert sections_from_prompt(prompt) == [
            ["Parties"],
            ["Parties", "Seller"],
            ["Parties", "Seller", "Address"],
            ["Parties", "Buyer"],
            ["Amounts"],
        ]

    def test_a_prompt_without_headings_has_no_sections(self) -> None:
        assert sections_from_prompt("Summarize the invoice.") == []


class TestJudge:
    def test_starts_the_judge_on_the_summary_runs_digitization(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": JUDGE_RUN_ID, "status": "Queued"},
        )

        run = service.start_judgement(
            SUMMARY_RUN_ID,
            checklist=CHECKLIST,
            prompt=PROMPT,
            coverage_threshold=0.8,
            model="gpt-4.1",
            folder_key=FOLDER_KEY,
        )

        assert run.run_id == JUDGE_RUN_ID
        body = _run_once_body(httpx_mock)
        assert body["digitizerBucketId"] == BUCKET_ID
        processor = body["processor"]
        assert (
            processor["@odata.type"]
            == f"{V20}.SummarizationScoringRunOnceProcessorRequest"
        )
        assert processor["summaryRunId"] == SUMMARY_RUN_ID
        assert processor["modelOverride"] == "gpt-4.1"
        assert "name" not in processor
        assert json.loads(processor["judgeSettings"]) == {
            "checklist": CHECKLIST,
            "prompt": PROMPT,
            "coverageThreshold": 0.8,
            "summarySections": [
                {"path": ["Parties"]},
                {"path": ["Parties", "Seller"]},
                {"path": ["Amounts"]},
            ],
        }

    @pytest.mark.parametrize(
        "output_schema",
        [SCHEMA, json.dumps(SCHEMA)],
        ids=["object", "json text"],
    )
    def test_sends_the_output_schema_as_an_object(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        ecs: str,
        output_schema: Any,
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": JUDGE_RUN_ID, "status": "Queued"},
        )

        service.start_judgement(
            SUMMARY_RUN_ID,
            checklist=CHECKLIST,
            output_schema=output_schema,
            folder_key=FOLDER_KEY,
        )

        settings = json.loads(_run_once_body(httpx_mock)["processor"]["judgeSettings"])
        assert settings == {"checklist": CHECKLIST, "outputSchema": SCHEMA}

    def test_leaves_out_a_blank_prompt_and_schema(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": JUDGE_RUN_ID, "status": "Queued"},
        )

        service.start_judgement(
            SUMMARY_RUN_ID,
            checklist=CHECKLIST,
            prompt="  ",
            output_schema="",
            folder_key=FOLDER_KEY,
        )

        settings = json.loads(_run_once_body(httpx_mock)["processor"]["judgeSettings"])
        assert settings == {"checklist": CHECKLIST}

    @pytest.mark.parametrize(
        "output_schema, message",
        [("{ type:", "is not JSON"), ("[1]", "is not a JSON object")],
    )
    def test_refuses_an_output_schema_the_judge_cannot_read(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        output_schema: str,
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.start_judgement(
                SUMMARY_RUN_ID,
                checklist=CHECKLIST,
                output_schema=output_schema,
                folder_key=FOLDER_KEY,
            )
        assert httpx_mock.get_requests() == []

    def test_sends_a_checklist_model_in_the_judges_shape(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": JUDGE_RUN_ID, "status": "Queued"},
        )
        checklist = Checklist(
            key_facts=[
                ChecklistKeyFact(
                    id="f1",
                    text="The total is 1,250.00 EUR.",
                    importance="mustHave",
                    summary_section=["Amounts"],
                )
            ]
        )

        service.start_judgement(
            SUMMARY_RUN_ID, checklist=checklist, folder_key=FOLDER_KEY
        )

        settings = json.loads(_run_once_body(httpx_mock)["processor"]["judgeSettings"])
        assert settings == {
            "checklist": {
                "keyFacts": [
                    {
                        "id": "f1",
                        "text": "The total is 1,250.00 EUR.",
                        "importance": "mustHave",
                        "summarySection": ["Amounts"],
                    }
                ],
                "forbiddenClaims": [],
                "rubric": [],
            }
        }

    @pytest.mark.parametrize(
        "checklist, message",
        [
            ([], "is not an object"),
            ({"keyFacts": []}, "has no key facts"),
            ({"keyFacts": "f1"}, "'keyFacts' that is not a list"),
            ({"keyFacts": [{"id": "f1"}]}, "without an id and text"),
            (
                {
                    "keyFacts": [
                        {"id": "f1", "text": "a"},
                        {"id": "f1", "text": "b"},
                    ]
                },
                "repeats the key fact id 'f1'",
            ),
        ],
    )
    def test_refuses_a_checklist_the_judge_cannot_read(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        checklist: Any,
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.start_judgement(
                SUMMARY_RUN_ID, checklist=checklist, folder_key=FOLDER_KEY
            )
        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize(
        "run, message",
        [
            (_summary_run(status="Running"), "is running, not successful"),
            (_summary_run(bucket=None), "recorded no digitization"),
            (
                _summary_run(odata_type=f"{V20}.DigitizePipelineRun"),
                "is not a Summarize run",
            ),
        ],
    )
    def test_refuses_a_run_that_is_not_a_finished_summary(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        ecs: str,
        run: dict[str, Any],
        message: str,
    ) -> None:
        _add_run(httpx_mock, ecs, run)

        with pytest.raises(ValueError, match=message):
            service.start_judgement(
                SUMMARY_RUN_ID, checklist=CHECKLIST, folder_key=FOLDER_KEY
            )
        assert [r.method for r in httpx_mock.get_requests()] == ["GET"]

    def test_judge_waits_and_reads_the_judgement(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": JUDGE_RUN_ID, "status": "Queued"},
        )
        _add_run(httpx_mock, ecs, {"runId": JUDGE_RUN_ID, "status": "Running"})
        _add_run(httpx_mock, ecs, {"runId": JUDGE_RUN_ID, "status": "Successful"})
        _add_output(httpx_mock, ecs, JUDGE_RUN_ID, JUDGE_OUTPUT)

        judgement = service.judge(
            SUMMARY_RUN_ID, checklist=CHECKLIST, prompt=PROMPT, folder_key=FOLDER_KEY
        )

        assert isinstance(judgement, Judgement)
        assert judgement.run_id == JUDGE_RUN_ID
        assert judgement.status == "Successful"
        assert judgement.passed is False
        assert judgement.scores.coverage == 0.83
        assert judgement.scores.faithfulness == 1
        assert judgement.scores.structure == 0.5
        assert judgement.scores.citation_accuracy == 1.0
        assert judgement.must_have_missed == ["f5"]
        assert judgement.unsupported_claims == ["c2"]
        assert judgement.contradicted_claims == []
        assert judgement.forbidden_asserted == ["x1"]
        assert judgement.miscited_claims == []
        assert judgement.partial_citations == ["c4"]
        assert judgement.judgement == JUDGE_OUTPUT

    def test_a_judgement_without_scores_has_not_passed(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, {"runId": JUDGE_RUN_ID, "status": "Successful"})
        _add_output(httpx_mock, ecs, JUDGE_RUN_ID, {"verdicts": []})

        judgement = service.retrieve_judgement(JUDGE_RUN_ID, folder_key=FOLDER_KEY)

        assert judgement.passed is False
        assert judgement.scores.coverage is None
        assert judgement.must_have_missed == []

    def test_a_failed_judge_run_is_named_in_the_error(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(
            httpx_mock,
            ecs,
            {
                "runId": JUDGE_RUN_ID,
                "status": "Failed",
                "failureReason": "Bad checklist.",
            },
        )

        with pytest.raises(
            OperationFailedException, match="Judge run .* Bad checklist"
        ):
            service.retrieve_judgement(JUDGE_RUN_ID, folder_key=FOLDER_KEY)

    def test_wait_judgement_gives_up_with_the_run_id(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, {"runId": JUDGE_RUN_ID, "status": "Running"})

        with pytest.raises(SummarizationTimeoutError, match="Judge run") as raised:
            service.wait_judgement(JUDGE_RUN_ID, timeout=0, folder_key=FOLDER_KEY)
        assert raised.value.run_id == JUDGE_RUN_ID

    def test_reports_summarize_turned_off(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            status_code=400,
            json={"errorCode": "Summarization_NotEnabled"},
        )

        with pytest.raises(SummarizationNotEnabledError):
            service.start_judgement(
                SUMMARY_RUN_ID, checklist=CHECKLIST, folder_key=FOLDER_KEY
            )

    async def test_judge_async(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": JUDGE_RUN_ID, "status": "Queued"},
        )
        _add_run(httpx_mock, ecs, {"runId": JUDGE_RUN_ID, "status": "Successful"})
        _add_output(httpx_mock, ecs, JUDGE_RUN_ID, JUDGE_OUTPUT)

        judgement = await service.judge_async(
            SUMMARY_RUN_ID, checklist=CHECKLIST, folder_key=FOLDER_KEY
        )

        assert judgement.must_have_missed == ["f5"]
        assert "summarySections" not in json.loads(
            _run_once_body(httpx_mock)["processor"]["judgeSettings"]
        )


class TestDraftChecklist:
    def test_starts_drafting_from_distinct_runs_on_the_first_runs_digitization(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        _add_run(httpx_mock, ecs, _summary_run(SECOND_RUN_ID, SECOND_BUCKET_ID))
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": DRAFT_RUN_ID, "status": "Queued"},
        )

        run = service.start_checklist_draft(
            [SUMMARY_RUN_ID, f" {SECOND_RUN_ID} ", SUMMARY_RUN_ID, ""],
            prompt=PROMPT,
            folder_key=FOLDER_KEY,
        )

        assert run.run_id == DRAFT_RUN_ID
        body = _run_once_body(httpx_mock)
        assert body == {
            "processor": {
                "@odata.type": f"{V20}.SummaryChecklistDraftingRunOnceProcessorRequest",
                "model": "gemini-3.8-flash",
                "runIds": [SUMMARY_RUN_ID, SECOND_RUN_ID],
                "prompt": PROMPT,
                "sections": [
                    {"path": ["Parties"]},
                    {"path": ["Parties", "Seller"]},
                    {"path": ["Amounts"]},
                ],
            },
            "digitizerBucketId": BUCKET_ID,
        }

    def test_sends_no_prompt_or_sections_when_none_is_given(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": DRAFT_RUN_ID, "status": "Queued"},
        )

        service.start_checklist_draft(
            [SUMMARY_RUN_ID], model="gpt-4.1", folder_key=FOLDER_KEY
        )

        processor = _run_once_body(httpx_mock)["processor"]
        assert processor["model"] == "gpt-4.1"
        assert "prompt" not in processor
        assert "sections" not in processor
        assert "maxFactsPerSlot" not in processor

    def test_sends_max_facts_per_slot(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": DRAFT_RUN_ID, "status": "Queued"},
        )

        service.start_checklist_draft(
            [SUMMARY_RUN_ID], max_facts_per_slot=5, folder_key=FOLDER_KEY
        )

        assert _run_once_body(httpx_mock)["processor"]["maxFactsPerSlot"] == 5

    @pytest.mark.parametrize("value", [0, 11, 2.5, True])
    def test_refuses_max_facts_per_slot_outside_1_to_10(
        self, httpx_mock: HTTPXMock, service: SummarizationService, value: object
    ) -> None:
        with pytest.raises(ValueError, match="whole number from 1 to 10"):
            service.start_checklist_draft(
                [SUMMARY_RUN_ID],
                max_facts_per_slot=value,  # type: ignore[arg-type]
                folder_key=FOLDER_KEY,
            )
        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize(
        "run_ids, message",
        [
            ([], "at least one"),
            ([" "], "at least one"),
            ([f"run-{n}" for n in range(6)], "at most 5"),
        ],
    )
    def test_refuses_too_few_or_too_many_runs(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        run_ids: list[str],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.start_checklist_draft(run_ids, folder_key=FOLDER_KEY)
        assert httpx_mock.get_requests() == []

    def test_refuses_a_run_that_did_not_succeed(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        _add_run(httpx_mock, ecs, _summary_run(SECOND_RUN_ID, status="Failed"))

        with pytest.raises(ValueError, match="is failed, not successful"):
            service.start_checklist_draft(
                [SUMMARY_RUN_ID, SECOND_RUN_ID], folder_key=FOLDER_KEY
            )
        assert all(r.method == "GET" for r in httpx_mock.get_requests())

    def test_draft_checklist_maps_the_draft_for_the_judge(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": DRAFT_RUN_ID, "status": "Queued"},
        )
        _add_run(httpx_mock, ecs, {"runId": DRAFT_RUN_ID, "status": "Successful"})
        _add_output(httpx_mock, ecs, DRAFT_RUN_ID, DRAFT_OUTPUT)

        draft = service.draft_checklist([SUMMARY_RUN_ID], folder_key=FOLDER_KEY)

        assert isinstance(draft, ChecklistDraft)
        assert draft.run_id == DRAFT_RUN_ID
        assert draft.cut is not None
        assert (draft.cut.statements, draft.cut.facts) == (2, 0)
        assert draft.checklist.model_dump(by_alias=True, exclude_none=True) == {
            "keyFacts": [
                {
                    "id": "f1",
                    "text": "The invoice total is 1,250.00 EUR.",
                    "importance": "mustHave",
                    "detail": "Grand total, VAT included.",
                    "pages": [1],
                    "summarySection": ["Amounts"],
                },
                {
                    "id": "f2",
                    "text": "Billed to Northwind.",
                    "importance": "niceToHave",
                    "pages": [2],
                },
            ],
            "forbiddenClaims": [],
            "rubric": [
                {
                    "id": "r1",
                    "text": "States who issued it.",
                    "kind": "must",
                    "summarySection": ["Parties"],
                },
                {"id": "r2", "text": "No speculation.", "kind": "mustNot"},
            ],
        }

    def test_sends_the_prompt_checklist_items_and_reads_them_back_on_the_slots(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": DRAFT_RUN_ID, "status": "Queued"},
        )
        _add_run(httpx_mock, ecs, {"runId": DRAFT_RUN_ID, "status": "Successful"})
        _add_output(
            httpx_mock,
            ecs,
            DRAFT_RUN_ID,
            {
                "keyFacts": [
                    {
                        "text": "Parties: ACME and FIS",
                        "importance": "mustHave",
                        "slot": "s1",
                    },
                    {
                        "text": "Total: 1,250.00 EUR",
                        "importance": "mustHave",
                        "slot": "s2",
                    },
                ],
                "slots": [
                    {"id": "s1", "text": "The parties", "itemId": "parties"},
                    {
                        "id": "s2",
                        "text": "The total",
                        "summarySection": ["Amounts"],
                        "required": False,
                    },
                ],
            },
        )

        draft = service.draft_checklist(
            [SUMMARY_RUN_ID],
            items=[
                ChecklistItem(
                    id="parties", text=" The parties ", summary_section=["Parties"]
                ),
                {"id": "law", "text": "The governing law"},
            ],
            folder_key=FOLDER_KEY,
        )

        assert _run_once_body(httpx_mock)["processor"]["items"] == [
            {"id": "parties", "text": "The parties", "summarySection": ["Parties"]},
            {"id": "law", "text": "The governing law"},
        ]
        dumped = draft.checklist.model_dump(by_alias=True, exclude_none=True)
        assert [fact["item"] for fact in dumped["keyFacts"]] == ["parties", "item-s2"]
        assert dumped["items"] == [
            {"id": "parties", "text": "The parties"},
            {
                "id": "item-s2",
                "text": "The total",
                "summarySection": ["Amounts"],
                "new": True,
                "required": False,
            },
        ]

    @pytest.mark.parametrize(
        "items, message",
        [
            ([{"id": "a", "text": "A"}, {"id": "a", "text": "B"}], "given twice"),
            ([{"id": " ", "text": "A"}], "needs an id and text"),
            ([{"id": f"i{n}", "text": "A"} for n in range(61)], "at most 60"),
        ],
    )
    def test_refuses_bad_prompt_checklist_items(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        ecs: str,
        items: list[dict[str, str]],
        message: str,
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())

        with pytest.raises(ValueError, match=message):
            service.start_checklist_draft(
                [SUMMARY_RUN_ID], items=items, folder_key=FOLDER_KEY
            )
        assert all(r.method == "GET" for r in httpx_mock.get_requests())

    def test_a_draft_with_nothing_cut_has_no_cut(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, {"runId": DRAFT_RUN_ID, "status": "Successful"})
        _add_output(
            httpx_mock,
            ecs,
            DRAFT_RUN_ID,
            {"keyFacts": [], "cut": {"statements": 0, "facts": 0}},
        )

        draft = service.retrieve_checklist_draft(DRAFT_RUN_ID, folder_key=FOLDER_KEY)

        assert draft.cut is None
        assert draft.checklist.key_facts == []

    def test_wait_checklist_draft_gives_up_with_the_run_id(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, {"runId": DRAFT_RUN_ID, "status": "Queued"})

        with pytest.raises(SummarizationTimeoutError, match="Checklist drafting run"):
            service.wait_checklist_draft(DRAFT_RUN_ID, timeout=0, folder_key=FOLDER_KEY)

    async def test_draft_checklist_async(
        self, httpx_mock: HTTPXMock, service: SummarizationService, ecs: str
    ) -> None:
        _add_run(httpx_mock, ecs, _summary_run())
        _add_run(httpx_mock, ecs, _summary_run(SECOND_RUN_ID, SECOND_BUCKET_ID))
        httpx_mock.add_response(
            url=f"{ecs}/processors/runonce",
            json={"runId": DRAFT_RUN_ID, "status": "Queued"},
        )
        _add_run(httpx_mock, ecs, {"runId": DRAFT_RUN_ID, "status": "Successful"})
        _add_output(httpx_mock, ecs, DRAFT_RUN_ID, DRAFT_OUTPUT)

        draft = await service.draft_checklist_async(
            [SUMMARY_RUN_ID, SECOND_RUN_ID], prompt=PROMPT, folder_key=FOLDER_KEY
        )

        assert [fact.id for fact in draft.checklist.key_facts] == ["f1", "f2"]
        assert _run_once_body(httpx_mock)["digitizerBucketId"] == BUCKET_ID
