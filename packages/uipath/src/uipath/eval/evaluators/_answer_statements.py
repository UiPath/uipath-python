"""Turning a bare answer such as "240 USD" into statements that can be checked."""

from typing import Any

from ._judge_reply import inside_tags

# A longer answer has sentences of its own.
SHORT_ANSWER_CHARS = 80

STATEMENTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "statements": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The facts the answer states, one full sentence each",
        }
    },
    "required": ["statements"],
}

_PROMPT = """You are an expert at restating short answers as full sentences.

TASK: Write what the answer states about the question, as full standalone sentences.
A number, amount, date, name, yes or no answers the question, so it always states a fact.

RULES:
- Write one sentence for each separate fact, and only facts the answer itself states.
- Take the subject from the question or the field name, and the value from the answer.
- Keep the value exactly as given. Do not correct it, even if you think it is wrong.
- Return an empty list only when the answer states no fact, such as a greeting, a question,
  an opinion, or saying that it does not know.

EXAMPLES:
- Question "When does the lease end?", answer "3 May 2031": "The lease ends on 3 May 2031."
- Question "Is the door locked?", answer "No": "The door is not locked."

<question>
{question}
</question>

<answer>
{answer}
</answer>

OUTPUT FORMAT: Return a JSON object with a "statements" field containing an array of strings."""


def statements_prompt(question: str, answer: str) -> str:
    """The request that restates the answer as statements about the question."""
    tags = ("question", "answer")
    return _PROMPT.format(
        question=inside_tags(question, *tags), answer=inside_tags(answer, *tags)
    )
