"""`uipath eval --score-request-*`: score given outputs without running the agent."""

import json
import tempfile
import uuid
from pathlib import Path

from uipath._cli._evals._resource_overwrites import project_resource_overwrites
from uipath.eval.constants import EVALS_FOLDER, LEGACY_EVAL_FOLDER
from uipath.eval.scoring import ScoringRequest, ScoringResponse, score_request
from uipath.platform.common import ExecutionSourceContext
from uipath.runtime import UiPathRuntimeContext, UiPathRuntimeResult
from uipath.runtime.result import UiPathRuntimeStatus

RESULTS_ATTACHMENT_KEY = "resultsAttachmentId"


def _evaluators_dir() -> Path:
    # Projects made before uipath 2.2 keep their evaluators in the old folder.
    folders = [
        Path.cwd() / f / "evaluators" for f in (EVALS_FOLDER, LEGACY_EVAL_FOLDER)
    ]
    return next((folder for folder in folders if folder.is_dir()), folders[0])


async def _read_request(
    request_file: str | None, request_attachment: str | None
) -> ScoringRequest:
    if request_file:
        return ScoringRequest.model_validate_json(
            Path(request_file).read_text(encoding="utf-8")
        )

    from uipath.platform import UiPath

    with tempfile.TemporaryDirectory() as tmp:
        destination = Path(tmp) / "scoring-request.json"
        await UiPath().attachments.download_async(
            key=uuid.UUID(str(request_attachment)),
            destination_path=str(destination),
        )
        return ScoringRequest.model_validate_json(
            destination.read_text(encoding="utf-8")
        )


async def _write_results(
    response: ScoringResponse,
    output_file: str | None,
    request_attachment: str | None,
) -> dict[str, str]:
    content = response.model_dump_json(by_alias=True)
    if output_file:
        Path(output_file).write_text(content, encoding="utf-8")
    if not request_attachment:
        return {}

    from uipath.platform import UiPath

    attachment_id = await UiPath().attachments.upload_async(
        name=f"eval-score-results-{request_attachment}.json", content=content
    )
    return {RESULTS_ATTACHMENT_KEY: str(attachment_id)}


async def run_score_only(
    request_file: str | None,
    request_attachment: str | None,
    output_file: str | None,
) -> ScoringResponse:
    """Score a request and publish the results.

    With an attachment the results go to a new attachment whose id is the job output, so the caller never
    passes the outputs through job arguments.
    """
    ctx = UiPathRuntimeContext.with_defaults(command="eval")
    with ExecutionSourceContext(ctx.execution_source), ctx:
        request = await _read_request(request_file, request_attachment)
        async with project_resource_overwrites():
            response = await score_request(request, _evaluators_dir())
        output = await _write_results(response, output_file, request_attachment)
        ctx.result = UiPathRuntimeResult(
            output=output, status=UiPathRuntimeStatus.SUCCESSFUL
        )
    print(json.dumps({"scored": len(response.results), **output}))
    return response
