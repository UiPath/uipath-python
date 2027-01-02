# Tool Call Output Evaluator

The Tool Call Output Evaluator validates that tools return the expected outputs. This is crucial for testing tool integrations, verifying data transformations, and ensuring that agents correctly handle tool responses.

## Overview

**Evaluator ID**: `tool-call-output`

**Use Cases**:

- Validate tool return values
- Test tool integration correctness
- Verify data processing results
- Ensure proper error handling
- Check API response handling

**Returns**: Continuous score from 0.0 to 1.0 based on output accuracy

## Configuration

### ToolCallOutputEvaluatorConfig

| Parameter                     | Type                                       | Default                     | Description                                                                                                                        |
| ----------------------------- | ------------------------------------------ | --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `name`                        | `str`                                      | `"ToolCallOutputEvaluator"` | The evaluator's name                                                                                                               |
| `strict`                      | `bool`                                     | `False`                     | Controls scoring when multiple tools expected: True = all-or-nothing (1.0 or 0.0), False = proportional (ratio of matched outputs) |
| `default_evaluation_criteria` | `ToolCallOutputEvaluationCriteria or None` | `None`                      | Default criteria                                                                                                                   |

### Evaluation Modes

- **Strict mode** (`strict=True`): All-or-nothing - returns 1.0 if ALL outputs match, 0.0 if ANY output doesn't match
- **Non-strict mode** (`strict=False`): Proportional scoring - returns ratio of matched outputs (e.g., 2/3 match = 0.66)

## Evaluation Criteria

### ToolCallOutputEvaluationCriteria

| Parameter      | Type               | Description                   |
| -------------- | ------------------ | ----------------------------- |
| `tool_outputs` | `list[ToolOutput]` | List of expected tool outputs |

### ToolOutput Structure

```
{
    "name": "tool_name",        # Tool name
    "output": "..."             # Expected output as text
}
```

## Scoring Algorithm

For each expected tool output:

1. Find matching tool calls by name in the trace
1. Compare the outputs, which must be equal
1. Score the output 1.0 if one of those calls matches, 0.0 otherwise

**Final score**: The share of expected outputs that match, or 1.0 or 0.0 with `strict`

## Examples

### Basic Output Validation

```
from opentelemetry.sdk.trace import ReadableSpan
from uipath.eval.evaluators import ToolCallOutputEvaluator
from uipath.eval.models import WorkloadExecution

# Sample agent execution with tool calls and outputs
mock_spans = [
    ReadableSpan(
        name="get_user",
        start_time=0,
        end_time=1,
        attributes={
            "tool.name": "get_user",
            "output.value": '{"content": "{\\"user_id\\": 123, \\"name\\": \\"John Doe\\", \\"email\\": \\"john@example.com\\", \\"status\\": \\"active\\"}"}',
        },
    ),
]

workload_execution = WorkloadExecution(
    agent_input={"user_id": 123},
    workload_output={"status": "completed"},
    workload_trace=mock_spans,
)

evaluator = ToolCallOutputEvaluator(
    id="2a6b4b69-ce6b-47bf-bb38-0b61f37a0855",
    evaluatorConfig={
        "name": "ToolCallOutputEvaluator",
        "strict": False
    }
)

result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "tool_outputs": [
            {
                "name": "get_user",
                "output": '{"user_id": 123, "name": "John Doe", "email": "john@example.com", "status": "active"}'
            }
        ]
    }
)

print(f"Score: {result.score}")  # 1.0 (exact match)
print(f"Details: {result.details}")
```

### Strict Mode - Exact Output Matching

```
from opentelemetry.sdk.trace import ReadableSpan

mock_spans = [
    ReadableSpan(
        name="calculate_total",
        start_time=0,
        end_time=1,
        attributes={
            "tool.name": "calculate_total",
            "output.value": '{"content": "{\\"total\\": 99.99, \\"currency\\": \\"USD\\"}"}',
        },
    ),
]

workload_execution = WorkloadExecution(
    agent_input={"items": ["item1", "item2"]},
    workload_output={"status": "calculated"},
    workload_trace=mock_spans,
)

evaluator = ToolCallOutputEvaluator(
    id="6354552e-6384-4d76-b2d5-4730fc9bc414",
    evaluatorConfig={
        "name": "ToolCallOutputEvaluator",
        "strict": True
    }
)

# Outputs must match exactly
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "tool_outputs": [
            {
                "name": "calculate_total",
                "output": '{"total": 99.99, "currency": "USD"}'
            }
        ]
    }
)

# Score is 1.0 only if output matches exactly
print(f"Score: {result.score}")  # 1.0
```

### Non-Strict Mode - Proportional Scoring

```
from opentelemetry.sdk.trace import ReadableSpan
from uipath.eval.evaluators import ToolCallOutputEvaluator
from uipath.eval.models import WorkloadExecution

# Agent produced 3 outputs, but only 2 match expected
mock_spans = [
    ReadableSpan(
        name="fetch_data",
        start_time=0,
        end_time=1,
        attributes={
            "tool.name": "fetch_data",
            "output.value": '{"content": "{\\"records\\": 150, \\"status\\": \\"success\\"}"}',  # ✓ Matches
        },
    ),
    ReadableSpan(
        name="process_data",
        start_time=1,
        end_time=2,
        attributes={
            "tool.name": "process_data",
            "output.value": '{"content": "{\\"processed\\": 100, \\"errors\\": 5}"}',  # ✗ Wrong values
        },
    ),
    ReadableSpan(
        name="save_results",
        start_time=2,
        end_time=3,
        attributes={
            "tool.name": "save_results",
            "output.value": '{"content": "{\\"saved\\": 150, \\"location\\": \\"/data/results.csv\\"}"}',  # ✓ Matches
        },
    ),
]

workload_execution = WorkloadExecution(
    agent_input={"task": "Process data pipeline"},
    workload_output={"status": "completed"},
    workload_trace=mock_spans,
)

evaluator = ToolCallOutputEvaluator(
    id="bc69a403-2e60-4827-aba1-5bab9a1ff9b9",
    evaluatorConfig={
        "name": "ToolCallOutputEvaluator",
        "strict": False  # Proportional scoring
    }
)

result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "tool_outputs": [
            {
                "name": "fetch_data",
                "output": '{"records": 150, "status": "success"}'  # ✓ Matches
            },
            {
                "name": "process_data",
                "output": '{"processed": 150, "errors": 0}'  # ✗ Actual had errors: 5
            },
            {
                "name": "save_results",
                "output": '{"saved": 150, "location": "/data/results.csv"}'  # ✓ Matches
            }
        ]
    }
)

# Score is 2/3 = 0.66 (2 out of 3 outputs matched)
print(f"Score: {result.score}")  # 0.66 (proportional!)
```

### Multiple Tool Outputs

```
from opentelemetry.sdk.trace import ReadableSpan

# Multiple tools called in sequence
mock_spans = [
    ReadableSpan(
        name="fetch_data",
        start_time=0,
        end_time=1,
        attributes={
            "tool.name": "fetch_data",
            "output.value": '{"content": "{\\"records\\": 150, \\"status\\": \\"success\\"}"}',
        },
    ),
    ReadableSpan(
        name="process_data",
        start_time=1,
        end_time=2,
        attributes={
            "tool.name": "process_data",
            "output.value": '{"content": "{\\"processed\\": 150, \\"errors\\": 0}"}',
        },
    ),
    ReadableSpan(
        name="save_results",
        start_time=2,
        end_time=3,
        attributes={
            "tool.name": "save_results",
            "output.value": '{"content": "{\\"saved\\": 150, \\"location\\": \\"/data/results.csv\\"}"}',
        },
    ),
]

workload_execution = WorkloadExecution(
    agent_input={"task": "Process data pipeline"},
    workload_output={"status": "completed"},
    workload_trace=mock_spans,
)

evaluator = ToolCallOutputEvaluator(
    id="fdbb349c-41e8-40bc-93e2-0e56e8786e4f",
    evaluatorConfig={
        "name": "ToolCallOutputEvaluator",
        "strict": False
    }
)

result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "tool_outputs": [
            {
                "name": "fetch_data",
                "output": '{"records": 150, "status": "success"}'
            },
            {
                "name": "process_data",
                "output": '{"processed": 150, "errors": 0}'
            },
            {
                "name": "save_results",
                "output": '{"saved": 150, "location": "/data/results.csv"}'
            }
        ]
    }
)

print(f"Score: {result.score}")  # 1.0 (all outputs match)
```

### Complex Nested Outputs

```
import json

from opentelemetry.sdk.trace import ReadableSpan

mock_spans = [
    ReadableSpan(
        name="generate_report",
        start_time=0,
        end_time=1,
        attributes={
            "tool.name": "generate_report",
            "output.value": '{"content": "{\\"report_id\\": \\"RPT-001\\", \\"summary\\": {\\"total_records\\": 1000, \\"processed\\": 950, \\"errors\\": 50}, \\"details\\": [{\\"category\\": \\"A\\", \\"count\\": 400}, {\\"category\\": \\"B\\", \\"count\\": 350}, {\\"category\\": \\"C\\", \\"count\\": 200}], \\"metadata\\": {\\"generated_at\\": \\"2024-01-01T12:00:00Z\\", \\"version\\": \\"1.0\\"}}"}',
        },
    ),
]

workload_execution = WorkloadExecution(
    agent_input={"task": "Generate report"},
    workload_output={"status": "generated"},
    workload_trace=mock_spans,
)

evaluator = ToolCallOutputEvaluator(
    id="dc3b4120-423c-48b4-8903-a8cc628228c6",
    evaluatorConfig={
        "name": "ToolCallOutputEvaluator",
        "strict": False
    }
)

result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "tool_outputs": [
            {
                "name": "generate_report",
                "output": json.dumps({
                    "report_id": "RPT-001",
                    "summary": {
                        "total_records": 1000,
                        "processed": 950,
                        "errors": 50
                    },
                    "details": [
                        {"category": "A", "count": 400},
                        {"category": "B", "count": 350},
                        {"category": "C", "count": 200}
                    ],
                    "metadata": {
                        "generated_at": "2024-01-01T12:00:00Z",
                        "version": "1.0"
                    }
                })
            }
        ]
    }
)

print(f"Score: {result.score}")  # 1.0 (nested output matches)
```

## Justification Details

The evaluator returns a `ToolCallOutputEvaluatorJustification` with:

```
{
    "explained_tool_calls_outputs": {
        "get_user_0": "Actual: {'user_id': 123, 'name': 'John Doe'}, Expected: {'user_id': 123, 'name': 'John Doe'}, Score: 1.0",
        "calculate_total_0": "Actual: {'total': 99.99}, Expected: {'total': 99.99}, Score: 1.0",
        "api_request_0": "Actual: {'status': 200, 'data': {}}, Expected: {'status': 200, 'data': {}}, Score: 1.0"
    }
}
```

## Best Practices

1. **Use non-strict mode by default** - Allows for minor variations in outputs
1. **Use strict mode for critical outputs** - Boolean flags, status codes, exact values
1. **Validate key fields** - Focus on important output fields
1. **Test error scenarios** - Verify tools return proper error outputs
1. **Consider data types** - Ensure strings, numbers, booleans are correct
1. **Test edge cases** - Empty responses, null values, error conditions
1. **Combine with other evaluators** - Use with [Tool Call Args](https://uipath.github.io/uipath-python/eval/tool_call_args/index.md) for complete validation

## When to Use vs Other Evaluators

**Use Tool Call Output when**:

- Tool return values need validation
- Testing tool integration correctness
- Verifying data processing results
- Ensuring proper error handling

**Use Tool Call Args when**:

- Validating inputs to tools (not outputs)
- Testing parameter passing

**Use Output Evaluator when**:

- Validating final agent output (not tool outputs)
- Testing overall result

**Use JSON Similarity when**:

- Comparing general data structures
- Not specifically tool outputs

## Limitations

1. **Tool name matching** - Must match exact tool names from trace
1. **Order is not checked** - An expected output can match any call of that tool
1. **No temporal validation** - Doesn't verify when outputs occurred
1. **Case-sensitive** - Keys and values are case-sensitive

## Error Handling

The evaluator handles:

- **Missing tools**: Score 0.0 for that tool
- **Extra tool calls not in criteria**: Ignored
- **Null/empty outputs**: Compared based on mode
- **Type mismatches**: Scored based on mode

## Performance Considerations

- **Fast evaluation**: O(n\*m) where n = expected outputs, m = actual tool calls
- **No LLM calls**: Deterministic and quick
- **JSON similarity overhead**: Slightly slower than exact match

## Related Evaluators

- [Tool Call Args Evaluator](https://uipath.github.io/uipath-python/eval/tool_call_args/index.md): Validates tool arguments (inputs)
- [Tool Call Order Evaluator](https://uipath.github.io/uipath-python/eval/tool_call_order/index.md): Validates tool call sequences
- [Tool Call Count Evaluator](https://uipath.github.io/uipath-python/eval/tool_call_count/index.md): Validates tool usage frequencies
- [Output Evaluator](https://uipath.github.io/uipath-python/eval/#output-based-evaluators): For final agent outputs
- [JSON Similarity Evaluator](https://uipath.github.io/uipath-python/eval/json_similarity/index.md): For general JSON comparison
