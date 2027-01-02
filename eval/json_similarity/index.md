# JSON Similarity Evaluator

The JSON Similarity Evaluator performs flexible structural comparison of JSON-like outputs using a tree-based matching algorithm. It recursively traverses the JSON structure as a tree and compares leaf nodes (actual values) with type-specific similarity measures.

## Overview

**Evaluator ID**: `json-similarity`

**Use Cases**:

- Compare complex nested JSON structures
- Validate API responses with tolerance for minor differences
- Test structured outputs where exact matches are too strict
- Measure similarity when numeric values may vary slightly

**Returns**: Continuous score from 0.0 to 1.0 (0-100% similarity)

## Configuration

Agent Output Structure

`workload_output` must always be a dictionary. The evaluator compares dictionary structures recursively, making it ideal for complex nested JSON-like outputs.

### JsonSimilarityEvaluatorConfig

| Parameter                     | Type                               | Default                     | Description                                                      |
| ----------------------------- | ---------------------------------- | --------------------------- | ---------------------------------------------------------------- |
| `name`                        | `str`                              | `"JsonSimilarityEvaluator"` | The evaluator's name                                             |
| `target_output_key`           | `str`                              | `"*"`                       | Specific key to extract from output (use "\*" for entire output) |
| `default_evaluation_criteria` | `OutputEvaluationCriteria or None` | `None`                      | Default criteria if not specified per test                       |

## Evaluation Criteria

### OutputEvaluationCriteria

| Parameter         | Type                    | Description                                    |
| ----------------- | ----------------------- | ---------------------------------------------- |
| `expected_output` | `dict[str, Any] or str` | The expected JSON structure to compare against |

## How It Works

The evaluator uses a **tree-based matching algorithm**:

1. **Tree Structure**: The JSON/dictionary structure is treated as a tree, with nested objects and arrays forming branches
1. **Leaf Comparison**: Only leaf nodes (actual values) are compared, using type-specific similarity measures:

- **Strings**: Levenshtein distance (edit distance) to measure textual similarity
- **Numbers**: Absolute difference with tolerance (within 1% considered similar)
- **Booleans**: Exact match required (binary comparison)

3. **Structural Recursion**:

- **Objects**: Recursively traverses and compares all expected keys
- **Arrays**: Compares elements by position (index-based matching). Extra elements after the expected ones are ignored
- **Empty objects and arrays**: An expected `{}` or `[]` counts as one leaf, which matches only an empty one

**Score Calculation**: `matched_leaves / total_leaves`

The final score represents the percentage of matching leaf nodes in the tree structure.

## Examples

### Basic JSON Comparison

```
from uipath.eval.evaluators import JsonSimilarityEvaluator
from uipath.eval.models import WorkloadExecution

workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"name": "John Doe", "age": 30, "city": "New York"},
    workload_trace=[]
)

evaluator = JsonSimilarityEvaluator(
    id="875918a2-0e62-4a4d-a235-2c53ed595dab",
    evaluatorConfig={
        "name": "JsonSimilarityEvaluator"
        # target_output_key defaults to "*" - compares entire output dict
    }
)

result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "expected_output": {"name": "John Doe", "age": 30, "city": "New York"}
    }
)

print(f"Score: {result.score}")  # Output: 1.0 (perfect match)
print(f"Matched: {result.details.matched_leaves}")  # 3.0
print(f"Total: {result.details.total_leaves}")  # 3.0
```

### Numeric Tolerance

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"temperature": 20.5, "humidity": 65},
    workload_trace=[]
)

evaluator = JsonSimilarityEvaluator(
    id="6c2cc7e2-70d4-4a6d-b469-c1520b11433f",
    evaluatorConfig={"name": "JsonSimilarityEvaluator"}
)

# Slightly different numbers
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "expected_output": {"temperature": 20.3, "humidity": 65}
    }
)

# High similarity despite numeric difference
print(f"Score: {result.score}")  # ~0.99 (very high similarity)
```

Ids

Numbers are scored by how close they are, so a wrong long id scores just under 1 and is shown as 100% in reports that round the score. Use the [Exact Match Evaluator](https://uipath.github.io/uipath-python/eval/exact_match/index.md) for ids.

### String Similarity

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"status": "completed successfully"},
    workload_trace=[]
)

evaluator = JsonSimilarityEvaluator(
    id="23b889a7-611e-4abc-8e74-f5b2595895da",
    evaluatorConfig={"name": "JsonSimilarityEvaluator"}
)

# Similar but not exact string
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "expected_output": {"status": "completed sucessfully"}  # typo
    }
)

# High but not perfect similarity
print(f"Score: {result.score}")  # ~0.95 (high similarity despite typo)
```

### Nested Structures

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={
        "user": {
            "name": "Alice",
            "profile": {
                "age": 25,
                "location": "Paris"
            }
        },
        "status": "active"
    },
    workload_trace=[]
)

evaluator = JsonSimilarityEvaluator(
    id="4ce9750f-e41b-4e94-86de-2ce18c84ffdb",
    evaluatorConfig={"name": "JsonSimilarityEvaluator"}
)

result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "expected_output": {
            "user": {
                "name": "Alice",
                "profile": {
                    "age": 25,
                    "location": "Paris"
                }
            },
            "status": "active"
        }
    }
)

print(f"Score: {result.score}")  # Output: 1.0
```

### Array Comparison

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={"items": ["apple", "banana", "orange"]},
    workload_trace=[]
)

evaluator = JsonSimilarityEvaluator(
    id="c8ef7eb8-0c56-4c17-96e9-2d8484d1e278",
    evaluatorConfig={"name": "JsonSimilarityEvaluator"}
)

# 2 items match exactly, the third is partly similar ("orange" vs "grape")
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "expected_output": {"items": ["apple", "banana", "grape"]}
    }
)

print(f"Score: {result.score}")  # ~0.83
```

### Handling Extra Keys in Actual Output

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={
        "name": "Bob",
        "age": 30,
        "extra_field": "ignored"  # Extra field in actual output
    },
    workload_trace=[]
)

evaluator = JsonSimilarityEvaluator(
    id="8f5fd1a4-dd49-45c3-9103-441025de0d33",
    evaluatorConfig={"name": "JsonSimilarityEvaluator"}
)

# Only expected keys are evaluated
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "expected_output": {
            "name": "Bob",
            "age": 30
        }
    }
)

print(f"Score: {result.score}")  # Output: 1.0 (extra fields ignored)
```

### Target Specific Field

```
workload_execution = WorkloadExecution(
    agent_input={},
    workload_output={
        "result": {"score": 95, "passed": True},
        "metadata": {"timestamp": "2024-01-01"}
    },
    workload_trace=[]
)

evaluator = JsonSimilarityEvaluator(
    id="25dee2f5-3d1a-41d7-ba88-ebc2efd68184",
    evaluatorConfig={
        "name": "JsonSimilarityEvaluator",
        "target_output_key": "result"
    }
)

# Only compares the "result" field
result = await evaluator.validate_and_evaluate_criteria(
    workload_execution=workload_execution,
    evaluation_criteria={
        "expected_output": {"result": {"score": 95, "passed": True}}
    }
)

print(f"Score: {result.score}")  # Output: 1.0
```

## Scoring Details

The evaluator returns a `NumericEvaluationResult` with:

- **score** (`float`): Value between 0.0 and 1.0
- **details** (`JsonSimilarityJustification`): Structured justification containing:
  - `expected` (`str`): String representation of the expected output
  - `actual` (`str`): String representation of the actual output
  - `matched_leaves` (`float`): Number of matching leaf nodes
  - `total_leaves` (`float`): Total number of leaf nodes compared

### Score Interpretation

| Score Range | Interpretation                                |
| ----------- | --------------------------------------------- |
| 1.0         | Perfect match                                 |
| 0.9 - 0.99  | Very high similarity (minor differences)      |
| 0.7 - 0.89  | Good similarity (some differences)            |
| 0.5 - 0.69  | Moderate similarity (significant differences) |
| 0.0 - 0.49  | Low similarity (major differences)            |

## Best Practices

1. **Use for structured data** like JSON, dictionaries, or objects
1. **Set score thresholds** based on your tolerance for differences (e.g., require score ≥ 0.9)
1. **Combine with exact match** for critical fields that must match exactly
1. **Only expected keys matter** - extra keys in actual output are ignored
1. **Consider array order** - elements are compared by position
1. **Useful for API testing** where responses may have minor variations

## When to Use vs Other Evaluators

**Use JSON Similarity when**:

- Comparing complex nested structures
- Minor numeric differences are acceptable
- String typos shouldn't cause complete failure
- You need a granular similarity score

**Use Exact Match when**:

- Output must match precisely
- No tolerance for any differences
- Simple string comparison needed

**Use LLM Judge when**:

- Semantic meaning matters more than structure
- Natural language comparison needed
- Context and intent should be considered

## Related Evaluators

- [Exact Match Evaluator](https://uipath.github.io/uipath-python/eval/exact_match/index.md): For strict matching
- [Contains Evaluator](https://uipath.github.io/uipath-python/eval/contains/index.md): For substring matching
- [LLM Judge Output Evaluator](https://uipath.github.io/uipath-python/eval/llm_judge_output/index.md): For semantic comparison
