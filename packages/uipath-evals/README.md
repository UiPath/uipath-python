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

Reading traces, resolving attachments, calling a judge model and the result types stay in `uipath`.
