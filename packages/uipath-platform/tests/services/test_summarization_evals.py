import json
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from uipath.platform import UiPathApiConfig, UiPathExecutionContext
from uipath.platform.constants import HEADER_FOLDER_KEY
from uipath.platform.errors import (
    DocumentsProblem,
    EnrichedException,
    OperationFailedException,
    SummarizationNotEnabledError,
    SummarizationTimeoutError,
)
from uipath.platform.orchestrator import FolderService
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
VERSION = "api-version=1.0"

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

REPORT: dict[str, Any] = {
    "scores": {"passed": False},
    "verdicts": [{"id": "f5", "verdict": "missed"}],
}

JUDGE_RESULT: dict[str, Any] = {
    "Passed": False,
    "Scores": {
        "Coverage": 0.83,
        "Faithfulness": 1,
        "Adherence": 1.0,
        "Structure": 0.5,
        "CitationAccuracy": 1.0,
    },
    "MustHaveMissed": ["f5"],
    "UnsupportedClaims": ["c2"],
    "ContradictedClaims": [],
    "ForbiddenAsserted": ["x1"],
    "MiscitedClaims": [3],
    "PartialCitations": ["c4"],
    "Report": REPORT,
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
def api(base_url: str, org: str, tenant: str) -> str:
    return f"{base_url}{org}{tenant}/documents_"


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
        polling_interval=0,
    )


def _envelope(
    run_id: str, capability: str, status: str, **extra: object
) -> dict[str, Any]:
    return {
        "RunId": run_id,
        "Capability": capability,
        "Status": status,
        "Engine": None,
        "Result": None,
        "Digitization": None,
        "RunUrl": f"https://test.uipath.com/org/tenant/documents_/runs/{run_id}?{VERSION}",
        "Error": None,
        "CreatedAt": "2026-12-14T10:00:00+00:00",
        "CompletedAt": None,
        **extra,
    }


def _judge_run(status: str, **extra: object) -> dict[str, Any]:
    return _envelope(JUDGE_RUN_ID, "JudgeSummary", status, **extra)


def _draft_run(status: str, **extra: object) -> dict[str, Any]:
    return _envelope(DRAFT_RUN_ID, "DraftSummaryChecklist", status, **extra)


def _problem(status: int, code: str, retry: str, **extra: object) -> dict[str, Any]:
    return {
        "Type": f"https://docs.uipath.com/documents/errors/{code}",
        "Title": "Problem",
        "Status": status,
        "Code": code,
        "Retry": retry,
        **extra,
    }


def _add_start(
    httpx_mock: HTTPXMock, api: str, route: str, run: dict[str, Any]
) -> None:
    httpx_mock.add_response(url=f"{api}/{route}?{VERSION}", status_code=202, json=run)


def _add_run(httpx_mock: HTTPXMock, api: str, run: dict[str, Any]) -> None:
    httpx_mock.add_response(url=f"{api}/runs/{run['RunId']}?{VERSION}", json=run)


def _start_body(httpx_mock: HTTPXMock) -> dict[str, Any]:
    posts = [r for r in httpx_mock.get_requests() if r.method == "POST"]
    assert len(posts) == 1
    assert posts[0].headers[HEADER_FOLDER_KEY] == FOLDER_KEY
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
    def test_starts_the_judge_on_the_summary_run(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/judge", _judge_run("Queued"))

        run = service.start_judgement(
            SUMMARY_RUN_ID,
            checklist=CHECKLIST,
            prompt=PROMPT,
            coverage_threshold=0.8,
            faithfulness_threshold=0.9,
            folder_key=FOLDER_KEY,
        )

        assert run.run_id == JUDGE_RUN_ID
        assert run.capability == "JudgeSummary"
        assert _start_body(httpx_mock) == {
            "Run": {"RunId": SUMMARY_RUN_ID},
            "Config": {
                "Checklist": CHECKLIST,
                "Prompt": PROMPT,
                "Sections": [
                    {"Path": ["Parties"]},
                    {"Path": ["Parties", "Seller"]},
                    {"Path": ["Amounts"]},
                ],
                "CoverageThreshold": 0.8,
                "FaithfulnessThreshold": 0.9,
            },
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
        api: str,
        output_schema: Any,
    ) -> None:
        _add_start(httpx_mock, api, "summarize/judge", _judge_run("Queued"))

        service.start_judgement(
            SUMMARY_RUN_ID,
            checklist=CHECKLIST,
            output_schema=output_schema,
            folder_key=FOLDER_KEY,
        )

        assert _start_body(httpx_mock)["Config"] == {
            "Checklist": CHECKLIST,
            "OutputSchema": SCHEMA,
        }

    def test_leaves_out_a_blank_prompt_and_schema(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/judge", _judge_run("Queued"))

        service.start_judgement(
            SUMMARY_RUN_ID,
            checklist=CHECKLIST,
            prompt="  ",
            output_schema="",
            folder_key=FOLDER_KEY,
        )

        assert _start_body(httpx_mock)["Config"] == {"Checklist": CHECKLIST}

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
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/judge", _judge_run("Queued"))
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

        assert _start_body(httpx_mock)["Config"] == {
            "Checklist": {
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

    def test_a_summary_run_that_is_not_final_carries_the_problem(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/summarize/judge?{VERSION}",
            status_code=409,
            json=_problem(409, "run-not-final", "Later", Pointer="/Run/RunId"),
        )

        with pytest.raises(EnrichedException) as raised:
            service.start_judgement(
                SUMMARY_RUN_ID, checklist=CHECKLIST, folder_key=FOLDER_KEY
            )

        problem = DocumentsProblem.from_exception(raised.value)
        assert problem is not None
        assert (problem.code, problem.retry, problem.pointer) == (
            "run-not-final",
            "Later",
            "/Run/RunId",
        )

    def test_judge_waits_and_reads_the_judgement(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/judge", _judge_run("Queued"))
        _add_run(httpx_mock, api, _judge_run("Running"))
        _add_run(httpx_mock, api, _judge_run("Succeeded", Result=JUDGE_RESULT))

        judgement = service.judge(
            SUMMARY_RUN_ID, checklist=CHECKLIST, prompt=PROMPT, folder_key=FOLDER_KEY
        )

        assert isinstance(judgement, Judgement)
        assert judgement.run_id == JUDGE_RUN_ID
        assert judgement.status == "Succeeded"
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
        assert judgement.judgement == REPORT

    def test_a_judgement_without_scores_has_not_passed(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(
            httpx_mock,
            api,
            _judge_run("Succeeded", Result={"Scores": {"Coverage": None}}),
        )

        judgement = service.retrieve_judgement(JUDGE_RUN_ID, folder_key=FOLDER_KEY)

        assert judgement.passed is False
        assert judgement.scores.coverage is None
        assert judgement.must_have_missed == []
        assert judgement.judgement is None

    def test_a_failed_judge_run_is_named_in_the_error(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(
            httpx_mock,
            api,
            _judge_run(
                "Failed",
                Error=_problem(
                    400, "settings-invalid", "FixInput", Detail="Bad checklist."
                ),
            ),
        )

        with pytest.raises(
            OperationFailedException,
            match="Judge run .* settings-invalid: Bad checklist",
        ):
            service.retrieve_judgement(JUDGE_RUN_ID, folder_key=FOLDER_KEY)

    def test_refuses_a_run_of_another_capability(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(
            httpx_mock,
            api,
            _envelope(JUDGE_RUN_ID, "Summarize", "Succeeded", Result={}),
        )

        with pytest.raises(ValueError, match="is a Summarize run, not a Judge run"):
            service.retrieve_judgement(JUDGE_RUN_ID, folder_key=FOLDER_KEY)

    @pytest.mark.parametrize("status", ["Running", "Failed"])
    def test_refuses_another_kind_of_run_before_reading_its_status(
        self,
        httpx_mock: HTTPXMock,
        service: SummarizationService,
        api: str,
        status: str,
    ) -> None:
        _add_run(httpx_mock, api, _envelope(JUDGE_RUN_ID, "Summarize", status))

        with pytest.raises(ValueError, match="is a Summarize run, not a Judge run"):
            service.retrieve_judgement(JUDGE_RUN_ID, folder_key=FOLDER_KEY)

    def test_wait_judgement_does_not_wait_for_another_kind_of_run(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _envelope(JUDGE_RUN_ID, "Summarize", "Running"))

        with pytest.raises(ValueError, match="is a Summarize run, not a Judge run"):
            service.wait_judgement(JUDGE_RUN_ID, folder_key=FOLDER_KEY)
        assert len(httpx_mock.get_requests()) == 1

    async def test_wait_judgement_async_does_not_wait_for_another_kind_of_run(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _envelope(JUDGE_RUN_ID, "Summarize", "Running"))

        with pytest.raises(ValueError, match="is a Summarize run, not a Judge run"):
            await service.wait_judgement_async(JUDGE_RUN_ID, folder_key=FOLDER_KEY)
        assert len(httpx_mock.get_requests()) == 1

    def test_wait_does_not_wait_for_a_judge_run(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _judge_run("Running"))

        with pytest.raises(ValueError, match="is a JudgeSummary run, not a Summarize"):
            service.wait(JUDGE_RUN_ID, folder_key=FOLDER_KEY)
        assert len(httpx_mock.get_requests()) == 1

    def test_retrieve_result_refuses_an_unfinished_judge_run_as_such(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _judge_run("Running"))

        with pytest.raises(ValueError, match="is a JudgeSummary run, not a Summarize"):
            service.retrieve_result(JUDGE_RUN_ID, folder_key=FOLDER_KEY)

    def test_takes_a_drafting_runs_raw_result_as_the_checklist(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/judge", _judge_run("Queued"))

        service.start_judgement(
            SUMMARY_RUN_ID, checklist={"Checklist": CHECKLIST}, folder_key=FOLDER_KEY
        )

        assert _start_body(httpx_mock)["Config"]["Checklist"] == CHECKLIST

    def test_wait_judgement_gives_up_with_the_run_id(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _judge_run("Running"))

        with pytest.raises(SummarizationTimeoutError, match="Judge run") as raised:
            service.wait_judgement(JUDGE_RUN_ID, timeout=0, folder_key=FOLDER_KEY)
        assert raised.value.run_id == JUDGE_RUN_ID

    def test_reports_summarize_turned_off(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/summarize/judge?{VERSION}",
            status_code=403,
            json=_problem(403, "capability-disabled-for-tenant", "Never"),
        )

        with pytest.raises(SummarizationNotEnabledError):
            service.start_judgement(
                SUMMARY_RUN_ID, checklist=CHECKLIST, folder_key=FOLDER_KEY
            )

    async def test_judge_async(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/judge", _judge_run("Queued"))
        _add_run(httpx_mock, api, _judge_run("Succeeded", Result=JUDGE_RESULT))

        judgement = await service.judge_async(
            SUMMARY_RUN_ID, checklist=CHECKLIST, folder_key=FOLDER_KEY
        )

        assert judgement.must_have_missed == ["f5"]
        assert "Sections" not in _start_body(httpx_mock)["Config"]


class TestDraftChecklist:
    def test_starts_drafting_from_distinct_runs(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/checklist", _draft_run("Queued"))

        run = service.start_checklist_draft(
            [SUMMARY_RUN_ID, f" {SECOND_RUN_ID} ", SUMMARY_RUN_ID, ""],
            prompt=PROMPT,
            folder_key=FOLDER_KEY,
        )

        assert run.run_id == DRAFT_RUN_ID
        assert _start_body(httpx_mock) == {
            "Runs": [{"RunId": SUMMARY_RUN_ID}, {"RunId": SECOND_RUN_ID}],
            "Config": {
                "Prompt": PROMPT,
                "Sections": [
                    {"Path": ["Parties"]},
                    {"Path": ["Parties", "Seller"]},
                    {"Path": ["Amounts"]},
                ],
            },
        }

    def test_sends_no_prompt_or_sections_when_none_is_given(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/checklist", _draft_run("Queued"))

        service.start_checklist_draft([SUMMARY_RUN_ID], folder_key=FOLDER_KEY)

        assert _start_body(httpx_mock)["Config"] == {}

    def test_sends_max_facts_per_slot(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/checklist", _draft_run("Queued"))

        service.start_checklist_draft(
            [SUMMARY_RUN_ID], max_facts_per_slot=5, folder_key=FOLDER_KEY
        )

        assert _start_body(httpx_mock)["Config"] == {"MaxFactsPerSlot": 5}

    @pytest.mark.parametrize("value", [0, 11, 2.5, True])
    def test_refuses_max_facts_per_slot_outside_1_to_10(
        self, httpx_mock: HTTPXMock, service: SummarizationService, value: object
    ) -> None:
        with pytest.raises(ValueError, match="whole number from 1 to 10"):
            service.start_checklist_draft(
                [SUMMARY_RUN_ID],
                max_facts_per_slot=value,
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

    def test_refuses_a_single_run_id_given_as_a_string(
        self, httpx_mock: HTTPXMock, service: SummarizationService
    ) -> None:
        with pytest.raises(TypeError, match=r"such as \[summary.run_id\]"):
            service.start_checklist_draft(SUMMARY_RUN_ID, folder_key=FOLDER_KEY)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="takes a list of run ids"):
            service.draft_checklist(SUMMARY_RUN_ID, folder_key=FOLDER_KEY)  # type: ignore[arg-type]
        assert httpx_mock.get_requests() == []

    def test_a_run_that_did_not_succeed_carries_the_problem(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        httpx_mock.add_response(
            url=f"{api}/summarize/checklist?{VERSION}",
            status_code=409,
            json=_problem(409, "run-failed", "Never", Pointer="/Runs/1/RunId"),
        )

        with pytest.raises(EnrichedException) as raised:
            service.start_checklist_draft(
                [SUMMARY_RUN_ID, SECOND_RUN_ID], folder_key=FOLDER_KEY
            )

        problem = DocumentsProblem.from_exception(raised.value)
        assert problem is not None
        assert (problem.code, problem.pointer) == ("run-failed", "/Runs/1/RunId")

    def test_draft_checklist_maps_the_draft_for_the_judge(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/checklist", _draft_run("Queued"))
        _add_run(
            httpx_mock, api, _draft_run("Succeeded", Result={"Checklist": DRAFT_OUTPUT})
        )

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
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/checklist", _draft_run("Queued"))
        draft_output = {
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
        }
        _add_run(
            httpx_mock, api, _draft_run("Succeeded", Result={"Checklist": draft_output})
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

        assert _start_body(httpx_mock)["Config"]["Items"] == [
            {"Id": "parties", "Text": "The parties", "SummarySection": ["Parties"]},
            {"Id": "law", "Text": "The governing law"},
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
        items: list[dict[str, str]],
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            service.start_checklist_draft(
                [SUMMARY_RUN_ID], items=items, folder_key=FOLDER_KEY
            )
        assert httpx_mock.get_requests() == []

    def test_a_draft_with_nothing_cut_has_no_cut(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(
            httpx_mock,
            api,
            _draft_run(
                "Succeeded",
                Result={
                    "Checklist": {"keyFacts": [], "cut": {"statements": 0, "facts": 0}}
                },
            ),
        )

        draft = service.retrieve_checklist_draft(DRAFT_RUN_ID, folder_key=FOLDER_KEY)

        assert draft.cut is None
        assert draft.checklist.key_facts == []

    def test_wait_checklist_draft_gives_up_with_the_run_id(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _draft_run("Queued"))

        with pytest.raises(SummarizationTimeoutError, match="Checklist drafting run"):
            service.wait_checklist_draft(DRAFT_RUN_ID, timeout=0, folder_key=FOLDER_KEY)

    def test_wait_checklist_draft_does_not_wait_for_another_kind_of_run(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _envelope(DRAFT_RUN_ID, "Summarize", "Running"))

        with pytest.raises(ValueError, match="is a Summarize run, not a"):
            service.wait_checklist_draft(DRAFT_RUN_ID, folder_key=FOLDER_KEY)
        assert len(httpx_mock.get_requests()) == 1

    def test_retrieve_checklist_draft_refuses_a_failed_run_of_another_kind(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_run(httpx_mock, api, _envelope(DRAFT_RUN_ID, "Summarize", "Failed"))

        with pytest.raises(ValueError, match="is a Summarize run, not a"):
            service.retrieve_checklist_draft(DRAFT_RUN_ID, folder_key=FOLDER_KEY)

    async def test_draft_checklist_async(
        self, httpx_mock: HTTPXMock, service: SummarizationService, api: str
    ) -> None:
        _add_start(httpx_mock, api, "summarize/checklist", _draft_run("Queued"))
        _add_run(
            httpx_mock, api, _draft_run("Succeeded", Result={"Checklist": DRAFT_OUTPUT})
        )

        draft = await service.draft_checklist_async(
            [SUMMARY_RUN_ID, SECOND_RUN_ID], prompt=PROMPT, folder_key=FOLDER_KEY
        )

        assert [fact.id for fact in draft.checklist.key_facts] == ["f1", "f2"]
        assert _start_body(httpx_mock)["Runs"] == [
            {"RunId": SUMMARY_RUN_ID},
            {"RunId": SECOND_RUN_ID},
        ]
