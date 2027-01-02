# Exact Match Evaluator

The Exact Match Evaluator performs exact string matching between the agent's output and expected output. This is the most strict deterministic evaluator, useful for scenarios where output must match exactly.

## Overview

**Evaluator ID**: `exact-match`

**Use Cases**:

- Validate exact responses (e.g., status codes, IDs)
- Test deterministic outputs
- Ensure precise formatting is maintained
- Verify exact data values

**Returns**: Binary score (1.0 if exact match, 0.0 otherwise) with `BaseEvaluatorJustification` details containing `expected` and `actual`

## Configuration

Agent Output Structure

`workload_output` must always be a dictionary (e.g., `{"result": "value"}`). To evaluate simple values like strings or numbers, wrap them in a dict and use `target_output_key` to extract the specific field.

### ExactMatchEvaluatorConfig

| Parameter                     | Type                               | Default                 | Description                                                                                                           |
| ----------------------------- | ---------------------------------- | ----------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `name`                        | `str`                              | `"ExactMatchEvaluator"` | The evaluator's name                                                                                                  |
| `case_sensitive`              | `bool`                             | `False`                 | Whether comparison is case-sensitive. Applies to every text in an object or a list. Keys always have to match exactly |
| `negated`                     | `bool`                             | `False`                 | If True, passes when outputs do NOT match                                                                             |
| `target_output_key`           | `str`                              | `"*"`                   | Specific key to extract from output (use "\*" for entire output)                                                      |
| `default_evaluation_criteria` | `OutputEvaluationCriteria or None` | `None`                  | Default criteria if not specified per test                                                                            |

## Evaluation Criteria

### OutputEvaluationCriteria

| Parameter         | Type                    | Description                          |
| ----------------- | ----------------------- | ------------------------------------ |
| `expected_output` | `dict[str, Any] or str` | The expected output to match exactly |

## Examples

### Basic Usage

```
from uipath.eval.evaluators import ExactMatchEvaluator
from uipath.eval.models import WorkloadExecution

# workload_output must be a dict
workload_execution = WorkloadExecution(
    agent_input={"query": "What is 2+2?"},
    workload_output={"result": "4"},
    workload_trace=[]
)

# Create evaluator - extracts "result" field for comparison
evaluator = ExactMatchEvaluator(
    id="6053da77-914e-4412-982e-ff3019165bc1",
    evaluatorConfig={
        "name": "ExactMatchEvaluator",
        "case_sensitive": False,
        "target_output_key": "result"  # Extract the "result" field
    }
)

# Evaluate - compares just the "result" field value
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"expected_output": {"result": "4"}}
)

print(f"Score: {result.score}")  # Output: 1.0
```

### Case-Sensitive Matching

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"status": "SUCCESS"},
    workload_trace=[]
)

evaluator = ExactMatchEvaluator(
    id="e04b61cb-5c2d-4a3f-b4df-fced035c6fee",
    evaluatorConfig={
        "name": "ExactMatchEvaluator",
        "case_sensitive": True,
        "target_output_key": "status"  # Extract the "status" field
    }
)

# Fails due to case mismatch
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"expected_output": {"status": "success"}}
)

print(f"Score: {result.score}")  # Output: 0.0

# This would pass
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"expected_output": {"status": "SUCCESS"}}
)

print(f"Score: {result.score}")  # Output: 1.0
```

### Matching Structured Outputs

When `target_output_key` is `"*"` (default), the entire output dict is compared:

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"status": "success", "code": 200},
    workload_trace=[]
)

evaluator = ExactMatchEvaluator(
    id="feb61abc-326a-4cf3-bcf9-d7923c738c56",
    evaluatorConfig={
        "name": "ExactMatchEvaluator",
        "target_output_key": "*"  # Compare entire output (default)
    }
)

# Entire dict structure must match
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"expected_output": {"status": "success", "code": 200}}
)

print(f"Score: {result.score}")  # Output: 1.0
```

A boolean matches only a boolean or its text (`true` matches `"true"`, not `1`; with `case_sensitive` on, not `"True"` either), and `null` matches only `null`.

### Target Specific Field

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={
        "result": "approved",
        "timestamp": "2024-01-01T12:00:00Z"
    },
    workload_trace=[]
)

evaluator = ExactMatchEvaluator(
    id="6dd08e73-33fc-40c9-922b-50b02d2ff429",
    evaluatorConfig={
        "name": "ExactMatchEvaluator",
        "target_output_key": "result"
    }
)

# Only checks the "result" field
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"expected_output": {"result": "approved"}}
)

print(f"Score: {result.score}")  # Output: 1.0
```

### Replies With Citations

The reply of a conversational agent is in `uipath__agent_response_messages`, and each part of a message can list the sources it cites in `citations`. When the expected reply lists no citations, they are ignored, so a reply matches on its text and tool calls. When the expected reply lists citations, they are compared too. With `line_by_line_evaluator`, the citations are always compared.

To compare only the sources, name them in the target key:

```
evaluator = ExactMatchEvaluator(
    id="956ddb15-aa4c-482f-b24d-8b103c889aee",
    evaluatorConfig={
        "name": "ExactMatchEvaluator",
        "target_output_key": "uipath__agent_response_messages[0].contentParts[0].citations"
    }
)
```

### Negated Mode

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"result": "error"},
    workload_trace=[]
)

evaluator = ExactMatchEvaluator(
    id="7840c79a-ebd9-4295-8880-a13ec943f020",
    evaluatorConfig={
        "name": "ExactMatchEvaluator",
        "negated": True,
        "target_output_key": "result"  # Extract the "result" field
    }
)

# Passes because outputs do NOT match
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"expected_output": {"result": "success"}}
)

print(f"Score: {result.score}")  # Output: 1.0
```

### Using Default Criteria

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"status": "OK"},
    workload_trace=[]
)

evaluator = ExactMatchEvaluator(
    id="d5a06a2c-3f2f-4f93-8c01-90616c3d9014",
    evaluatorConfig={
        "name": "ExactMatchEvaluator",
        "target_output_key": "status",  # Extract the "status" field
        "default_evaluation_criteria": {"expected_output": {"status": "OK"}}
    }
)

# Use default criteria
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution, evaluation_criteria=None
)

print(f"Score: {result.score}")  # Output: 1.0
```

## Result Details

The evaluator returns a `NumericEvaluationResult` with:

- **score** (`float`): 1.0 for match, 0.0 for mismatch
- **details** (`BaseEvaluatorJustification`): Structured justification containing:
  - `expected` (JSON value): The expected output value as JSON (object, array, string, number, boolean or null), before case normalization
  - `actual` (JSON value): The actual output value as JSON, before case normalization

## Best Practices

1. **Use for deterministic outputs** where exact matches are expected
1. **Consider case sensitivity** based on your use case
1. **Use case-insensitive mode** by default for more robust tests
1. **For structured data**, consider using [JSON Similarity Evaluator](https://uipath.github.io/uipath-python/eval/json_similarity/index.md) instead
1. **Combine with other evaluators** for comprehensive testing
1. **Be careful with whitespace** - exact match includes all whitespace characters

## When NOT to Use

- When output can vary slightly but still be correct
- For natural language outputs (use [LLM Judge](https://uipath.github.io/uipath-python/eval/llm_judge_output/index.md) instead)
- When comparing complex JSON structures (use [JSON Similarity](https://uipath.github.io/uipath-python/eval/json_similarity/index.md))
- When partial matches are acceptable (use [Contains](https://uipath.github.io/uipath-python/eval/contains/index.md))

## Related Evaluators

- [Contains Evaluator](https://uipath.github.io/uipath-python/eval/contains/index.md): For partial string matching
- [JSON Similarity Evaluator](https://uipath.github.io/uipath-python/eval/json_similarity/index.md): For flexible JSON comparison
- [LLM Judge Output Evaluator](https://uipath.github.io/uipath-python/eval/llm_judge_output/index.md): For semantic similarity
