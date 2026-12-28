import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from uipath._cli.cli_eval import eval as eval_command
from uipath.eval.scoring import (
    ScoringRequest,
    ScoringResponse,
    ScoringResult,
    score_request,
)

CUSTOM_EVALUATOR = """
from uipath.eval.evaluators import BaseEvaluationCriteria, BaseEvaluator, BaseEvaluatorConfig
from uipath.eval.models import EvaluationResult, NumericEvaluationResult, WorkloadExecution


class OperatorCriteria(BaseEvaluationCriteria):
    operator: str


class OperatorConfig(BaseEvaluatorConfig[OperatorCriteria]):
    name: str = "CorrectOperatorEvaluator"


class CorrectOperatorEvaluator(BaseEvaluator[OperatorCriteria, OperatorConfig, str]):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "CorrectOperatorEvaluator"

    async def evaluate(
        self, agent_execution: WorkloadExecution, evaluation_criteria: OperatorCriteria
    ) -> EvaluationResult:
        used = (agent_execution.agent_input or {}).get("operator")
        spans = len(agent_execution.workload_trace)
        return NumericEvaluationResult(
            score=1.0 if used == evaluation_criteria.operator else 0.0,
            details=f"operator={used} spans={spans}",
        )
"""

BROKEN_EVALUATOR = """
raise RuntimeError("boom at import")
"""

CUSTOM_CONFIG = {
    "version": "1.0",
    "id": "correct-operator",
    "evaluatorTypeId": "file://types/correct-operator-types.json",
    "evaluatorSchema": "file://correct_operator.py:CorrectOperatorEvaluator",
    "evaluatorConfig": {"name": "CorrectOperatorEvaluator"},
}

EXACT_MATCH_CONFIG = {
    "version": "1.0",
    "id": "exact-match",
    "evaluatorTypeId": "uipath-exact-match",
    "evaluatorConfig": {"name": "ExactMatch", "targetOutputKey": "*"},
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    custom = tmp_path / "evaluations" / "evaluators" / "custom"
    custom.mkdir(parents=True)
    (custom / "correct_operator.py").write_text(CUSTOM_EVALUATOR)
    (custom / "broken.py").write_text(BROKEN_EVALUATOR)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _request(*evaluators: dict[str, Any]) -> ScoringRequest:
    return ScoringRequest.model_validate(
        {
            "evaluators": list(evaluators),
            "items": [
                {
                    "evalItemId": "item-1",
                    "inputs": {"a": 1, "b": 2, "operator": "+"},
                    "output": {"result": 3},
                    "spans": [
                        {
                            "name": "agent",
                            "span_id": 1,
                            "trace_id": 7,
                            "start_time": 1,
                            "end_time": 2,
                        },
                        {
                            "name": "tool",
                            "spanId": "0000000000000002",
                            "traceId": "00000000-0000-0000-0000-000000000007",
                            "parentSpanId": "0000000000000001",
                            "statusCode": 1,
                        },
                    ],
                    "evaluationCriterias": {"correct-operator": {"operator": "+"}},
                    "expectedOutput": {"result": 3},
                },
                {
                    "evalItemId": "item-2",
                    "inputs": {"a": 1, "b": 2, "operator": "-"},
                    "output": {"result": -1},
                    "evaluationCriterias": {"correct-operator": {"operator": "+"}},
                    "expectedOutput": {"result": 3},
                },
            ],
        }
    )


def _by_key(response: ScoringResponse) -> dict[tuple[str, str], ScoringResult]:
    return {(r.eval_item_id, r.evaluator_id): r for r in response.results}


async def test_scores_custom_and_builtin_evaluators_side_by_side(project: Path):
    response = await score_request(
        _request(CUSTOM_CONFIG, EXACT_MATCH_CONFIG),
        project / "evaluations" / "evaluators",
    )

    results = _by_key(response)
    assert len(results) == 4
    assert results[("item-1", "correct-operator")].score == 1.0
    assert results[("item-1", "correct-operator")].details == "operator=+ spans=2"
    assert results[("item-2", "correct-operator")].score == 0.0
    assert results[("item-1", "exact-match")].score == 1.0
    assert results[("item-2", "exact-match")].score == 0.0
    assert all(r.error is None for r in results.values())


@pytest.mark.parametrize(
    "schema",
    [
        "file://../../outside.py:CorrectOperatorEvaluator",
        "file:///etc/passwd.py:CorrectOperatorEvaluator",
        # Exists relative to the working directory (the project root), which the factory would try first.
        "file://outside.py:CorrectOperatorEvaluator",
        "file://custom/../custom/correct_operator.py:CorrectOperatorEvaluator",
    ],
)
async def test_refuses_evaluator_source_outside_the_evaluators_folder(
    project: Path, schema: str
):
    (project / "outside.py").write_text(CUSTOM_EVALUATOR)
    config = {**CUSTOM_CONFIG, "evaluatorSchema": schema}

    response = await score_request(
        _request(config, EXACT_MATCH_CONFIG), project / "evaluations" / "evaluators"
    )

    results = _by_key(response)
    custom = results[("item-1", "correct-operator")]
    assert custom.error is not None
    assert custom.error.code == "EvaluatorLoadFailed"
    assert "under" in custom.error.message
    assert results[("item-1", "exact-match")].score == 1.0


async def test_a_symlink_out_of_the_evaluators_folder_is_refused(project: Path):
    (project / "outside.py").write_text(CUSTOM_EVALUATOR)
    (project / "evaluations" / "evaluators" / "custom" / "linked.py").symlink_to(
        project / "outside.py"
    )
    config = {
        **CUSTOM_CONFIG,
        "evaluatorSchema": "file://linked.py:CorrectOperatorEvaluator",
    }

    response = await score_request(
        _request(config, EXACT_MATCH_CONFIG), project / "evaluations" / "evaluators"
    )

    custom = _by_key(response)[("item-1", "correct-operator")]
    assert custom.error is not None
    assert "must point to a file under" in custom.error.message


async def test_a_custom_evaluator_that_fails_to_import_only_fails_its_own_results(
    project: Path,
):
    config = {**CUSTOM_CONFIG, "evaluatorSchema": "file://broken.py:Broken"}

    response = await score_request(
        _request(config, EXACT_MATCH_CONFIG), project / "evaluations" / "evaluators"
    )

    results = _by_key(response)
    assert results[("item-2", "correct-operator")].error is not None
    assert "boom at import" in results[("item-2", "correct-operator")].error.message
    assert results[("item-1", "exact-match")].error is None


async def test_missing_criteria_is_an_error_result_not_a_crash(project: Path):
    request = _request(CUSTOM_CONFIG)
    request.items[0].evaluation_criterias = {}

    response = await score_request(request, project / "evaluations" / "evaluators")

    first = _by_key(response)[("item-1", "correct-operator")]
    assert first.score_type == "error"
    assert first.error is not None
    assert _by_key(response)[("item-2", "correct-operator")].error is None


def test_cli_scores_a_request_file_without_running_the_agent(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("UIPATH_JOB_KEY", "3f0c3d1e-0000-4000-8000-000000000001")
    request_file = project / "request.json"
    request_file.write_text(
        _request(CUSTOM_CONFIG, EXACT_MATCH_CONFIG).model_dump_json(by_alias=True)
    )
    output_file = project / "results.json"

    result = CliRunner().invoke(
        eval_command,
        [
            "main.py",
            "--score-request-file",
            str(request_file),
            "--output-file",
            str(output_file),
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(output_file.read_text())
    scores = {
        (r["evalItemId"], r["evaluatorId"]): r["score"] for r in payload["results"]
    }
    assert scores == {
        ("item-1", "correct-operator"): 1.0,
        ("item-1", "exact-match"): 1.0,
        ("item-2", "correct-operator"): 0.0,
        ("item-2", "exact-match"): 0.0,
    }
    envelope = json.loads((project / "__uipath" / "output.json").read_text())
    assert envelope["status"] == "successful"
    assert "results" not in json.dumps(envelope)


def test_cli_attachment_mode_puts_only_the_results_attachment_id_in_the_job_output(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("UIPATH_JOB_KEY", "3f0c3d1e-0000-4000-8000-000000000002")
    request_json = _request(CUSTOM_CONFIG, EXACT_MATCH_CONFIG).model_dump_json(
        by_alias=True
    )
    request_key = "11111111-1111-4111-8111-111111111111"
    results_key = "22222222-2222-4222-8222-222222222222"
    uploads: list[dict[str, Any]] = []

    class FakeAttachments:
        async def download_async(self, *, key, destination_path, **_):
            assert str(key) == request_key
            Path(destination_path).write_text(request_json)
            return "scoring-request.json"

        async def upload_async(self, *, name, content, **_):
            uploads.append({"name": name, "content": json.loads(content)})
            return results_key

    class FakeUiPath:
        attachments = FakeAttachments()

    monkeypatch.setattr("uipath.platform.UiPath", FakeUiPath)

    result = CliRunner().invoke(
        eval_command, ["main.py", "--score-request-attachment", request_key]
    )

    assert result.exit_code == 0, result.output
    assert len(uploads) == 1
    assert uploads[0]["name"] == f"eval-score-results-{request_key}.json"
    assert len(uploads[0]["content"]["results"]) == 4
    envelope = json.loads((project / "__uipath" / "output.json").read_text())
    assert envelope["output"] == {"resultsAttachmentId": results_key}


def test_cli_refuses_both_request_sources(project: Path):
    (project / "request.json").write_text(
        _request(CUSTOM_CONFIG).model_dump_json(by_alias=True)
    )

    result = CliRunner().invoke(
        eval_command,
        [
            "--score-request-file",
            "request.json",
            "--score-request-attachment",
            str(uuid.uuid4()),
        ],
    )

    assert result.exit_code != 0
    assert "not both" in result.output


def test_span_ids_may_be_hex_strings():
    from uipath.eval.scoring import ScoringSpan

    span = ScoringSpan.model_validate(
        {
            "name": "tool",
            "spanId": "00000000000000ff",
            "traceId": "0af7651916cd43dd8448eb211c80319c",
            "parentSpanId": "0000000000000001",
        }
    ).to_readable_span()

    assert span.context.span_id == 255
    assert span.context.trace_id == 0x0AF7651916CD43DD8448EB211C80319C
    assert span.parent is not None and span.parent.span_id == 1
