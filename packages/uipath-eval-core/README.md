# UiPath evaluation core

This package owns scoring on resolved workflow inputs. It has no dependency
on the SDK, Temporal, a model provider or an attachment service. Keep
credentials, file resolution, model calls and SDK result envelopes in adapters.

```python
from uipath_eval_core.csv_match import csv_column_match

assert csv_column_match("name,id\nAda,1", "ID\n1", "id")
```

From this directory run `uv run --with pytest pytest tests` and
`uv build --wheel`. The SDK uses this sibling through its uv sources.
Publish the core wheel before releasing the SDK that requires it. For local
worker testing install both wheels together in an isolated environment.

Pass only completed, authorized, caller-resolved CSV for one evaluation item
to `retrieval_attributes`. Supply explicit column names. Consecutive equal
queries form a group, so split independent calls before conversion. Only use
this layout for one document per row. The caller must preserve original trace
metadata and enforce attachment size limits. A job ID is not evidence.
