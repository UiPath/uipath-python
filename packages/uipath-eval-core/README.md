# uipath-eval-core

The scoring that UiPath evaluations share. It takes plain values and returns plain scores, and it depends only on the standard library, so a worker can score a result without the SDK, a trace or a network call.

```python
from uipath_eval_core.json_similarity import compare_tokens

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
