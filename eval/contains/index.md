# Contains Evaluator

The Contains Evaluator checks whether the agent's output contains a specific search text. This is useful for validating that certain keywords, phrases, or patterns appear in the output without requiring an exact match.

## Overview

**Evaluator ID**: `contains`

**Use Cases**:

- Verify specific keywords or phrases appear in output
- Check for presence of expected content
- Test that error messages or warnings contain specific text
- Validate outputs include required information

**Returns**: Binary score (1.0 if found, 0.0 if not found) with `BaseEvaluatorJustification` details containing `expected` and `actual`

## Configuration

Agent Output Structure

`workload_output` must always be a dictionary. When comparing, the value (or specific field via `target_output_key`) is converted to a string before checking if it contains the search text. An object or a list matches when the search text is in its JSON or Python form, or in one of the texts inside it, so a text with a line break, a backslash or quotes is found too.

### ContainsEvaluatorConfig

| Parameter                     | Type                                 | Default               | Description                                                      |
| ----------------------------- | ------------------------------------ | --------------------- | ---------------------------------------------------------------- |
| `name`                        | `str`                                | `"ContainsEvaluator"` | The evaluator's name                                             |
| `case_sensitive`              | `bool`                               | `False`               | Whether comparison is case-sensitive                             |
| `negated`                     | `bool`                               | `False`               | If True, passes when text is NOT found                           |
| `target_output_key`           | `str`                                | `"*"`                 | Specific key to extract from output (use "\*" for entire output) |
| `default_evaluation_criteria` | `ContainsEvaluationCriteria or None` | `None`                | Default criteria if not specified per test                       |

## Evaluation Criteria

### ContainsEvaluationCriteria

| Parameter     | Type  | Description                          |
| ------------- | ----- | ------------------------------------ |
| `search_text` | `str` | The text to search for in the output |

## Examples

### Basic Usage

```
from uipath.eval.evaluators import ContainsEvaluator
from uipath.eval.models import WorkloadExecution

# Sample agent execution
workload_execution = WorkloadExecution(
    agent_input={"query": "What is the capital of France?"},
    workload_output={"response": "The capital of France is Paris."},
    workload_trace=[],
)

# Create evaluator - extracts "response" field for comparison
evaluator = ContainsEvaluator(
    id="23e4bc84-efc8-4b05-a34e-6c1169c5e505",
    evaluatorConfig={
        "name": "ContainsEvaluator",
        "case_sensitive": False,
        "target_output_key": "response"  # Extract the "response" field
    }
)

# Evaluate - searches in the "response" field value
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"search_text": "Paris"}
)

print(f"Score: {result.score}")  # Output: 1.0
```

### Case-Sensitive Search

```
# Sample agent execution
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"message": "Hello World"},
    workload_trace=[],
)

evaluator = ContainsEvaluator(
    id="f54fde1b-e50f-47fe-a3e2-1d978253defd",
    evaluatorConfig={
        "name": "ContainsEvaluator",
        "case_sensitive": True,
        "target_output_key": "message"  # Extract the "message" field
    }
)

# This will fail because of case mismatch
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"search_text": "hello"}
)

print(f"Score: {result.score}")  # Output: 0.0
```

### Negated Search

Use negation to ensure specific text is NOT present:

```
# Sample agent execution
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"status": "Success: Operation completed"},
    workload_trace=[],
)

evaluator = ContainsEvaluator(
    id="32135474-450e-4ee5-8233-0e830bacc882",
    evaluatorConfig={
        "name": "ContainsEvaluator",
        "negated": True,
        "target_output_key": "status"  # Extract the "status" field
    }
)

# Passes because "error" is NOT found
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"search_text": "error"}
)

print(f"Score: {result.score}")  # Output: 1.0
```

### Target Specific Output Field

```
# Sample agent execution
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={
        "status": "success",
        "message": "User profile updated successfully"
    },
    workload_trace=[],
)

evaluator = ContainsEvaluator(
    id="63ac3305-451f-47dc-a423-08c7ef09eae1",
    evaluatorConfig={
        "name": "ContainsEvaluator",
        "target_output_key": "message"
    }
)

# Only searches within the "message" field
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={"search_text": "updated"}
)

print(f"Score: {result.score}")  # Output: 1.0
```

## Result Details

The evaluator returns a `NumericEvaluationResult` with:

- **score** (`float`): 1.0 if search text is found, 0.0 otherwise (inverted when `negated=True`)
- **details** (`BaseEvaluatorJustification`): Structured justification containing:
  - `expected` (`str`): The search text, as configured
  - `actual` (JSON value): The actual output value as JSON (object, array, string, number, boolean or null), before case normalization

## Best Practices

1. **Use case-insensitive matching** by default to make tests more robust
1. **Combine with other evaluators** for comprehensive validation
1. **Use negated mode** to ensure error messages or sensitive data are NOT present
1. **Target specific fields** when evaluating structured outputs to reduce false positives
1. **Remember substring matching** - this evaluator uses substring search, not full-text search

## Related Evaluators

- [Exact Match Evaluator](https://uipath.github.io/uipath-python/eval/exact_match/index.md): For exact string matching
- [JSON Similarity Evaluator](https://uipath.github.io/uipath-python/eval/json_similarity/index.md): For structural comparison
- [LLM Judge Output Evaluator](https://uipath.github.io/uipath-python/eval/llm_judge_output/index.md): For semantic similarity
