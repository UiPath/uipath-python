"""Recovering from LLM judge answers that miss an argument or contradict themselves."""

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
# The strict JSON prompt asks for "Final score: 100 - [penalty] = [score]".
_FINAL_SCORE = re.compile(
    r"final score[\s*_:=]*100\s*[-\u2212\u2013]\s*(\d+(?:\.\d+)?)"
    r"[\s*_]*=[\s*_]*(\d+(?:\.\d+)?)(?!.*final score)",
    re.IGNORECASE | re.DOTALL,
)


def score_unless_penalty(score: float, justification: str) -> float:
    """The final score the judge worked out, when it sent the penalty instead."""
    match = _FINAL_SCORE.search(justification)
    if match is None:
        return score
    penalty, final = map(float, match.groups())
    # Half a point, because the judge may round what it sends.
    sent_the_penalty = abs(score - penalty) <= 0.5 < abs(score - final)
    adds_up = abs(100 - penalty - final) <= 0.5
    return final if sent_the_penalty and adds_up else score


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
