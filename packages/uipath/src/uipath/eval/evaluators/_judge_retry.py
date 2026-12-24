"""Recovering from LLM judge answers that leave out a required argument."""

import re
from typing import Any

# Models don't always fill in the required tool arguments, so an answer can come
# back without a score.
MAX_JUDGE_ATTEMPTS = 3
RETRY_INSTRUCTION = (
    "Call submit_evaluation with both arguments: a justification and a numeric "
    "score between 0 and 100."
)
# Some Claude models write the score as raw tool markup at the end of the
# justification instead of in its own argument.
_SCORE_IN_JUSTIFICATION = re.compile(
    r"</justification>\s*<parameter name=\"score\">\s*(\d+(?:\.\d+)?)\s*"
    r"(?:</parameter>\s*)?$"
)


def recover_score(arguments: dict[str, Any]) -> dict[str, Any]:
    """Move a score written at the end of the justification to its own argument."""
    justification = arguments.get("justification")
    if "score" in arguments or not isinstance(justification, str):
        return arguments
    match = _SCORE_IN_JUSTIFICATION.search(justification)
    if match is None:
        return arguments
    return {
        **arguments,
        "justification": justification[: match.start()].rstrip(),
        "score": match.group(1),
    }
