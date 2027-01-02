import asyncio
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
    ScoringSpan,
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
                    "spans": [],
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


HELPER_IMPORTS = """
import sys
from uipath.eval.evaluators import BaseEvaluationCriteria, BaseEvaluator, BaseEvaluatorConfig
from uipath.eval.models import BooleanEvaluationResult, EvaluationResult, NumericEvaluationResult


class Criteria(BaseEvaluationCriteria):
    expected: str = ""


class Config(BaseEvaluatorConfig[Criteria]):
    name: str = "Check"
    default_evaluation_criteria: Criteria | None = Criteria()


class Check(BaseEvaluator[Criteria, Config, str]):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "Check"

    async def evaluate(self, workload_execution, evaluation_criteria) -> EvaluationResult:
"""


def _check(folder: Path, name: str, body: str) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    lines = "\n".join(f"        {line}" for line in body.splitlines())
    (folder / f"{name}.py").write_text(HELPER_IMPORTS + lines + "\n", encoding="utf-8")
    return {
        "version": "1.0",
        "id": name,
        "evaluatorSchema": f"file://{name}.py:Check",
        "evaluatorConfig": {"name": name},
    }


async def _score(
    project: Path, *evaluators: dict[str, Any], **request: Any
) -> dict[tuple[str, str], ScoringResult]:
    payload = {
        "evaluators": list(evaluators),
        "items": [{"evalItemId": "row", "inputs": {}, "output": {"total": 3}}],
        **request,
    }
    response = await score_request(
        ScoringRequest.model_validate(payload), project / "evaluations" / "evaluators"
    )
    # The caller reads the file, so every result has to survive being written.
    return _by_key(ScoringResponse.model_validate_json(response.model_dump_json()))


@pytest.fixture
def custom(project: Path) -> Path:
    return project / "evaluations" / "evaluators" / "custom"


async def test_a_boolean_is_1_or_0_with_its_own_type(project: Path, custom: Path):
    config = _check(custom, "yes", "return BooleanEvaluationResult(score=True)")

    result = (await _score(project, config))[("row", "yes")]

    assert (result.score, result.score_type) == (1.0, "boolean")


async def test_empty_evaluator_fields_count_as_missing(project: Path, custom: Path):
    config = _check(custom, "check", "return NumericEvaluationResult(score=1)")
    config.update(name=None, description=None, evaluatorTypeId=None)

    result = (await _score(project, config))[("row", "check")]

    assert (result.error, result.evaluator_name) == (None, "check")


async def test_an_evaluator_that_raises_reports_the_exception_and_its_type(
    project: Path, custom: Path
):
    config = _check(custom, "raises", "raise KeyError('price')")

    result = (await _score(project, config))[("row", "raises")]

    assert result.score_type == "error"
    assert result.error is not None
    assert result.error.code == "Python.EVALUATOR_FAILED"
    assert result.error.message == "KeyError: 'price'"


async def test_criteria_that_do_not_fit_say_which_field_is_wrong(project: Path):
    request = _request(CUSTOM_CONFIG)
    request.items[0].evaluation_criterias = {"correct-operator": {"operator": 5}}

    response = await score_request(request, project / "evaluations" / "evaluators")

    error = _by_key(response)[("item-1", "correct-operator")].error
    assert error is not None
    assert error.code == "Python.CANNOT_VALIDATE_EVALUATION_CRITERIA"
    assert "operator" in error.message
    assert "valid string" in error.message


@pytest.mark.parametrize("body", ["sys.exit(0)", "return True"])
async def test_an_evaluator_that_breaks_the_contract_only_fails_its_own_result(
    project: Path, custom: Path, body: str
):
    bad = _check(custom, "bad", body)
    good = _check(custom, "good", "return NumericEvaluationResult(score=0.5)")

    results = await _score(project, bad, good)

    assert results[("row", "bad")].error is not None
    assert results[("row", "good")].score == 0.5


async def test_a_file_that_exits_on_import_only_fails_its_own_result(
    project: Path, custom: Path
):
    bad = _check(custom, "bad", "pass")
    (custom / "bad.py").write_text("import sys\n\nsys.exit(0)\n")
    good = _check(custom, "good", "return NumericEvaluationResult(score=0.5)")

    results = await _score(project, bad, good)

    error = results[("row", "bad")].error
    assert error is not None
    assert error.code == "EvaluatorLoadFailed"
    assert "SystemExit" in error.message
    assert results[("row", "good")].score == 0.5


async def test_a_justification_json_cannot_hold_does_not_lose_the_scores(
    project: Path, custom: Path
):
    config = _check(
        custom,
        "odd",
        "from pydantic import BaseModel, ConfigDict\n"
        "class Details(BaseModel):\n"
        "    model_config = ConfigDict(arbitrary_types_allowed=True)\n"
        "    justification: object\n"
        "return NumericEvaluationResult(score=1, details=Details(justification=object()))",
    )

    result = (await _score(project, config))[("row", "odd")]

    assert result.error is None
    assert result.score == 1.0
    assert "object object" in result.justification


async def test_a_row_is_not_changed_by_the_evaluator_before_it(
    project: Path, custom: Path
):
    first = _check(
        custom,
        "first",
        "workload_execution.workload_output['items'].clear()\n"
        "workload_execution.workload_trace.clear()\n"
        "return NumericEvaluationResult(score=1)",
    )
    second = _check(
        custom,
        "second",
        "seen = workload_execution.workload_output['items'] + workload_execution.workload_trace\n"
        "return NumericEvaluationResult(score=len(seen))",
    )
    row = {
        "evalItemId": "row",
        "inputs": {},
        "output": {"items": [1]},
        "spans": [{"name": "tool", "spanId": "01", "traceId": "02"}],
    }

    results = await _score(project, first, second, items=[row])

    assert results[("row", "second")].score == 2.0


async def test_left_out_evaluators_do_not_run_when_the_request_says_so(
    project: Path, custom: Path
):
    config = _check(
        custom,
        "marks",
        "open('ran.txt', 'a').write(str(workload_execution.workload_output['id']))\n"
        "return NumericEvaluationResult(score=1)",
    )
    rows = [
        {"evalItemId": "a", "output": {"id": 1}, "evaluationCriterias": {"other": {}}},
        {
            "evalItemId": "b",
            "output": {"id": 2},
            "evaluationCriterias": {"marks": None},
        },
        {"evalItemId": "c", "output": {"id": 3}},
    ]

    results = await _score(project, config, items=rows, skipLeftOutEvaluators=True)

    assert list(results) == [("b", "marks")]
    assert Path("ran.txt").read_text() == "2"
    assert len(await _score(project, config, items=rows)) == 3


async def test_a_span_read_back_from_the_trace_service_has_its_original_text(
    project: Path, custom: Path
):
    config = _check(
        custom,
        "args",
        "import json\n"
        "from uipath.eval._helpers.evaluators_helpers import extract_tool_calls\n"
        "span = workload_execution.workload_trace[0]\n"
        "raw = json.loads(span.attributes['input.value'])\n"
        "own = json.loads(span.attributes['order'])\n"
        "call = extract_tool_calls(workload_execution.workload_trace)[0]\n"
        "return NumericEvaluationResult(\n"
        "    score=raw == call.args == {'item': 'pen'} and own == {'id': 7},\n"
        "    details=span.attributes['output.value'],\n"
        ")",
    )
    # The trace exporter parses JSON text, so the service returns objects.
    span = {
        "name": "get_price",
        "spanId": "01",
        "traceId": "02",
        "attributes": {
            "tool.name": "get_price",
            "input.value": {"item": "pen"},
            "output.value": [2.5],
            "order": {"id": 7},
            "arguments": {"item": "pen"},
        },
    }

    results = await _score(
        project, config, items=[{"evalItemId": "row", "output": {}, "spans": [span]}]
    )

    result = results[("row", "args")]
    assert (result.error, result.score, result.details) == (None, 1.0, "[2.5]")


@pytest.mark.parametrize("value, text", [(7, "7"), (True, "true"), (None, "null")])
def test_a_scalar_the_trace_service_parsed_is_text_again(value: Any, text: str):
    span = ScoringSpan(
        name="tool",
        attributes={"input.value": value, "output.value": value, "count": value},
    ).to_readable_span()

    assert span.attributes == {
        "input.value": text,
        "output.value": text,
        "count": value,
    }


async def test_an_evaluator_cannot_change_the_trace_or_criteria_of_the_next_one(
    project: Path, custom: Path
):
    both = (
        "attributes = workload_execution.workload_trace[0].attributes\n"
        "seen = [attributes['arguments']['item'], attributes['tags'][0]]\n"
    )
    first = _check(
        custom,
        "first",
        both + "attributes['arguments']['item'] = 'changed'\n"
        "attributes['tags'][0] = 'changed'\n"
        "return NumericEvaluationResult(score=1)",
    )
    second = _check(
        custom,
        "second",
        both + "return NumericEvaluationResult(score=1, details=str(seen))",
    )
    attributes = {"arguments": {"item": "pen"}, "tags": ["a"]}
    row = {"evalItemId": "row", "spans": [{"name": "t", "attributes": attributes}]}

    results = await _score(project, first, second, items=[row])

    assert results[("row", "second")].details == "['pen', 'a']"


@pytest.mark.parametrize("score", ["nan", "inf"])
async def test_a_score_that_is_not_finite_is_an_error(
    project: Path, custom: Path, score: str
):
    config = _check(
        custom, "odd", f"return NumericEvaluationResult(score=float('{score}'))"
    )

    result = (await _score(project, config))[("row", "odd")]

    assert result.score_type == "error"
    assert result.error is not None
    assert f"returned {score}" in result.error.message


async def test_a_cancelled_call_inside_an_evaluator_only_fails_its_own_result(
    project: Path, custom: Path
):
    cancelled = _check(
        custom, "cancelled", "import asyncio\nraise asyncio.CancelledError()"
    )
    fine = _check(custom, "fine", "return NumericEvaluationResult(score=1)")

    results = await _score(project, cancelled, fine)

    error = results[("row", "cancelled")].error
    assert error is not None
    assert "cancelled" in error.message
    assert results[("row", "fine")].score == 1.0


async def test_cancelling_the_command_still_stops_it(project: Path, custom: Path):
    config = _check(custom, "slow", "import asyncio\nawait asyncio.sleep(30)")
    task = asyncio.create_task(_score(project, config))
    await asyncio.sleep(0.1)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


def _run_file_mode(
    project: Path, request: dict[str, Any], *flags: str
) -> tuple[Any, Any]:
    (project / "request.json").write_text(json.dumps(request), encoding="utf-8")
    result = CliRunner().invoke(
        eval_command,
        [
            "--score-request-file",
            "request.json",
            "--output-file",
            "results.json",
            *flags,
        ],
    )
    output = project / "results.json"
    return result, json.loads(output.read_text("utf-8")) if output.exists() else None


def test_cli_finds_evaluators_in_the_folder_used_before_2_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    config = _check(
        tmp_path / "evals" / "evaluators" / "custom",
        "old",
        "return NumericEvaluationResult(score=1, details='żółw')",
    )

    result, payload = _run_file_mode(
        tmp_path, {"evaluators": [config], "items": [{"evalItemId": "row"}]}
    )

    assert result.exit_code == 0, result.output
    assert payload["results"][0]["error"] is None
    assert payload["results"][0]["details"] == "żółw"


def test_cli_exits_0_when_only_an_evaluator_failed(project: Path, custom: Path):
    config = _check(custom, "raises", "raise ValueError('no')")

    result, payload = _run_file_mode(
        project, {"evaluators": [config], "items": [{"evalItemId": "row"}]}
    )

    assert result.exit_code == 0, result.output
    assert payload["results"][0]["error"]["message"] == "ValueError: no"


@pytest.mark.parametrize("body, code", [("raise ValueError('no')", 1), (None, 0)])
def test_cli_can_exit_1_when_an_evaluator_failed(
    project: Path, custom: Path, body: str | None, code: int
):
    config = _check(custom, "one", body or "return NumericEvaluationResult(score=1)")

    result, payload = _run_file_mode(
        project,
        {"evaluators": [config], "items": [{"evalItemId": "row"}]},
        "--fail-on-evaluator-error",
    )

    assert result.exit_code == code, result.output
    assert len(payload["results"]) == 1
    assert ("1 of 1 evaluator scores failed" in result.output) == bool(code)


def test_cli_refuses_a_request_file_without_an_output_file(project: Path, custom: Path):
    config = _check(
        custom,
        "marks",
        "open('ran.txt', 'w').close()\nreturn NumericEvaluationResult(score=1)",
    )
    request = {"evaluators": [config], "items": [{"evalItemId": "row"}]}
    Path("request.json").write_text(json.dumps(request))

    result = CliRunner().invoke(eval_command, ["--score-request-file", "request.json"])

    assert result.exit_code == 2
    assert "--output-file" in result.output
    assert not Path("ran.txt").exists()


def test_cli_refuses_a_newer_request_version(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("UIPATH_JOB_KEY", "3f0c3d1e-0000-4000-8000-000000000003")

    result, payload = _run_file_mode(
        project, {"schemaVersion": 2, "evaluators": [], "items": []}
    )

    assert result.exit_code != 0
    assert payload is None
    envelope = json.loads((project / "__uipath" / "output.json").read_text())
    assert envelope["status"] == "faulted"
    assert "version 2" in envelope["error"]["detail"]
    assert "update the uipath package" in envelope["error"]["detail"]


async def test_model_calls_of_an_evaluator_count_as_evaluation(
    project: Path, custom: Path
):
    config = _check(
        custom,
        "source",
        "from uipath.platform.common import UiPathExecutionContext\n"
        "return NumericEvaluationResult(\n"
        "    score=1, details=str(UiPathExecutionContext().execution_source)\n"
        ")",
    )

    _, payload = await asyncio.to_thread(
        _run_file_mode,
        project,
        {"evaluators": [config], "items": [{"evalItemId": "row"}]},
    )

    assert payload["results"][0]["details"] == "eval"


def test_span_ids_may_be_hex_strings():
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
