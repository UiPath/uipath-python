# uipath-evals

Evaluation of UiPath agents and workflows. It never imports the `uipath` SDK, so a worker can score a result without the platform, a trace or a network call.

## Scoring

`uipath_evals.scoring` takes plain values, returns plain scores and depends only on the standard library.

```python
from uipath_evals.scoring.json_similarity import compare_tokens

matched, total = compare_tokens(
    {"city": "Paris", "zip": 75001}, {"city": "Pariz", "zip": 75001}
)
```

| Module | What it scores |
|---|---|
| `json_similarity`, `edit_distance`, `number_similarity` | How close two values are |
| `number_text` | Whether a text writes the same number |
| `csv_match` | Chosen columns of two CSV texts |
| `tool_match`, `tool_order`, `tool_scores` | Tool calls: which ones, in what order, how often, with which arguments and outputs |
| `output_path`, `lines` | Picking a value out of an output, and splitting it into lines |

## Evaluators

| Module | What it holds |
|---|---|
| `execution` | What an evaluator gets: the input, output and trace of one execution, and its tool calls |
| `results`, `errors` | What an evaluator returns or raises |
| `aggregators` | The settings of the metrics over a whole run |
| `evaluators.base`, `evaluators.models` | The base class of an evaluator, and its settings, criteria and justification |
| `evaluators.tool_call_*` | The evaluators of tool call order, count, arguments and output |
| `tool_calls`, `trace_text` | Reading the tool calls from a trace, and a trace as text for a judge |

A new evaluator needs only this package:

```python
import asyncio

from uipath_evals.evaluators.base import BaseEvaluator
from uipath_evals.evaluators.models import BaseEvaluationCriteria, BaseEvaluatorConfig
from uipath_evals.execution import WorkloadExecution
from uipath_evals.results import BooleanEvaluationResult


class LengthCriteria(BaseEvaluationCriteria):
    longest: int


class LengthConfig(BaseEvaluatorConfig[LengthCriteria]):
    name: str = "Length"


class LengthEvaluator(BaseEvaluator[LengthCriteria, LengthConfig, str]):
    @classmethod
    def get_evaluator_id(cls) -> str:
        return "length"

    async def evaluate(self, workload_execution, evaluation_criteria):
        length = len(str(workload_execution.workload_output))
        return BooleanEvaluationResult(score=length <= evaluation_criteria.longest)


evaluator = LengthEvaluator.model_validate({"id": "1", "evaluatorConfig": {}})
execution = WorkloadExecution(
    agent_input={}, workload_output="Hello", workload_trace=[]
)
result = asyncio.run(
    evaluator.validate_and_evaluate_criteria(execution, {"longest": 10})
)
assert result.score is True
```

A trace is a list of spans. OpenTelemetry spans work as they are, and so does any object with the same fields.

The other built-in evaluators, attachments and judge models are still in `uipath`.
