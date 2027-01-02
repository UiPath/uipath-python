---
title: Release Notes
---

# Release Notes

A catalog of the releases most relevant to UiPath Python SDK users (breaking changes and notable updates). Full details live in each GitHub release, linked below.

## `uipath` (SDK & CLI)

| Release | Date | What's relevant | Notes |
|---------|------|-----------------|-------|
| [v2.17.86](https://github.com/UiPath/uipath-python/releases/tag/v2.17.86) | 2027-01-01 | Custom evaluators with `type(None)` or `None` as their justification type load, register and score again, as `uipath add evaluator` wrote them until v2.17.24. From v2.8.19 to v2.17.85 one of them stopped the whole eval set with `Invalid justification type` | Fix |
| [v2.17.85](https://github.com/UiPath/uipath-python/releases/tag/v2.17.85) | 2027-01-01 | `uipath eval --score-request-file` and `--score-request-attachment` score outputs you already have with the project's own evaluators, without running the agent. See [the request format](../cli/index.md#score-outputs-you-already-have). In `uipath eval`, an evaluator whose criteria name their expected output `expected_output` now uses it when the evaluation has one too, so **its score can change**. Before, the evaluation's replaced it | Feature |
| [v2.17.82](https://github.com/UiPath/uipath-python/releases/tag/v2.17.82) | 2026-12-31 | Low-code evaluators with line by line on score a null, an object and a number as they do with it off, so **their scores can change**. A null output no longer counts as the text `None`, the order of an object's keys no longer matters, and `10` matches `10.0`. For coded and low-code evaluators, an object that has a key with the name of the target output key is now compared as a whole | Fix |
| [v2.17.81](https://github.com/UiPath/uipath-python/releases/tag/v2.17.81) | 2026-12-31 | Three fixes to evaluators that compare line by line, so **their scores can change**. A Windows line ending separates lines as a normal one does. Before, every line but the last kept an invisible character and scored as wrong. With `line_by_line_evaluator`, a null output no longer counts as the text `None`, and the order of an object's keys no longer matters | Fix |
| [v2.17.80](https://github.com/UiPath/uipath-python/releases/tag/v2.17.80) | 2026-12-31 | With simulated tools, `uipath run` and `uipath debug` tell the simulator which tools were called before and what they returned, as `uipath eval` does, so **simulated answers can change**. Before, each simulated tool was answered as if it were the first call | Fix |
| [v2.17.78](https://github.com/UiPath/uipath-python/releases/tag/v2.17.78) | 2026-12-31 | Two fixes to evaluators, so **their scores can change**. Exact Match with `case_sensitive` on matches the boolean `true` with the text `"true"`, as documented. Before, it matched `"True"` instead, which no longer matches. With `line_by_line_evaluator`, an empty output that is expected to be empty scores as it does without that setting. Before, it scored 0 | Fix |
| [v2.17.77](https://github.com/UiPath/uipath-python/releases/tag/v2.17.77) | 2026-12-31 | Exact Match with `case_sensitive` off, which is the default, ignores case in texts inside an object or a list too, so **a row that failed only on case now passes**. Before, it ignored case only when the compared value was a single text. A null output no longer counts as the text `None`: Contains doesn't find `none` in it, Binary Classification scores 0 for an expected class `None`, and Multiclass Classification shows an error | Fix |
| [v2.17.76](https://github.com/UiPath/uipath-python/releases/tag/v2.17.76) | 2026-12-31 | Five fixes to evaluators, so **their scores can change**. JSON Similarity counts an expected `[]` or `{}` as a value that only an empty one matches, whereas previously any list or object matched. Tool Call Arguments no longer matches `true` with `1` or `false` with `0`. Tool Call Count finds a tool traced as `Get Price` under `Get_Price`, where it counted 0 calls. A byte order mark at the start of an output file, as in Excel's "CSV UTF-8", is not part of its content. The CSV evaluators read cells over 131,072 characters, which were an error | Fix |
| [v2.17.73](https://github.com/UiPath/uipath-python/releases/tag/v2.17.73) | 2026-12-30 | Coded output evaluators with `line_by_line_evaluator` read the lines at a nested key or an array path, such as `a.b` or `items[0].name`, so **their scores can change**. Before, every line failed with `Error: 'a'` and scored 0 | Fix |
| [v2.17.72](https://github.com/UiPath/uipath-python/releases/tag/v2.17.72) | 2026-12-30 | A saved low-code Contains evaluator (type 2) runs. Before, it could not be created. It checks a text with case or the elements of a list, and reads `isNegated` and `value`. Regex (type 3) still can't be created | Feature |
| [v2.17.69](https://github.com/UiPath/uipath-python/releases/tag/v2.17.69) | 2026-12-30 | Low-code Exact Match and JSON Similarity evaluators show an error when the agent's output or the expected output lacks the target output key, so **a row that passed without comparing anything now fails**. The error names the key and the output that lacks it. Line by line with a nested key, such as `a.b`, compares the lines. Before, every line passed | Fix |
| [v2.17.66](https://github.com/UiPath/uipath-python/releases/tag/v2.17.66) | 2026-12-30 | The low-code CSV evaluator reads quoted cells and row delimiters as CSV does, so **its scores can change**. Per row, a quoted cell with a line break is one row, and a `lineDelimiter` other than a line break no longer scores 0. A duplicate header, a missing cell in a compared column and a malformed quote in a compared row are errors, where they could match before. Per row, the first two score 0 | Fix |
| [v2.17.64](https://github.com/UiPath/uipath-python/releases/tag/v2.17.64) | 2026-12-30 | Saved low-code Faithfulness and Context Precision evaluators follow Agent Builder in more cases, so **their scores can change**. Faithfulness gives 100 to an answer without claims even when the run has no evidence, judges each result of a search on its own, and names the tool behind each source. Context Precision keeps fractions (10.5 was 10), and limits the average to 100 where a judge score above 100 was an error | Fix |
| [v2.17.49](https://github.com/UiPath/uipath-python/releases/tag/v2.17.49) | 2026-12-30 | A malformed `target_output_key`, such as `a..b`, `items[0]junk` or `a.`, is an error that names the key, so **an evaluator with such a key fails instead of scoring**. Before, the odd characters were skipped and `a..b` was read as `a.b`. The strict JSON judge records its final score when it sent the penalty by mistake | Fix |
| [v2.17.34](https://github.com/UiPath/uipath-python/releases/tag/v2.17.34) | 2026-12-28 | Tool Call Output keeps the text of a tool result of `0`, `false`, `[]` or `{}`, so **its scores can change**. Before, it could read them as an empty output: a correct row scored 0, and an evaluator that expects an empty output passed. In a stored trace `false` reads as `False`, and `null`, which was empty, as `None`. | Fix |
| [v2.17.32](https://github.com/UiPath/uipath-python/releases/tag/v2.17.32) | 2026-12-28 | Exact Match ignores the citations of an agent reply when the expected reply lists none, so **a cited reply can score 1 instead of 0**. Citations the test lists are still compared | Fix |
| [v2.17.25](https://github.com/UiPath/uipath-python/releases/tag/v2.17.25) | 2026-12-28 | Custom evaluators can read `agent_output` and `agent_trace` again. From v2.12.0 to v2.17.24 an evaluator that read them scored 0 with `'WorkloadExecution' object has no attribute 'agent_output'` or `'agent_trace'`. `model_dump()` still has [only the new names](#migration-v2120-eval-workloadexecution-rename) | Fix |
| [v2.17.24](https://github.com/UiPath/uipath-python/releases/tag/v2.17.24) | 2026-12-28 | The legacy trajectory judge gets the input and the simulation instructions, which its default prompt already asked for, so **its scores can change**. Both kinds of trajectory evaluators get the simulation instructions in `uipath eval`, and the input after `--input-overrides` | Fix |
| [v2.17.23](https://github.com/UiPath/uipath-python/releases/tag/v2.17.23) | 2026-12-28 | Saved low-code Faithfulness and Context Precision evaluators read the trace now, so **their scores change**. Before, a general judge compared the answer with the expected output and never saw what the agent retrieved. A run with no evidence scores 0, and a search with no stored documents is an error | Fix |
| [v2.12.0](https://github.com/UiPath/uipath-python/releases/tag/v2.12.0) | 2026-06-30 | Eval framework: `AgentExecution` → `WorkloadExecution`; fields `agent_trace`/`agent_output` → `workload_trace`/`workload_output`; `evaluate()`/`validate_and_evaluate_criteria()` keyword `agent_execution` → `workload_execution` | 🚨 Breaking — see [migration](#migration-v2120-eval-workloadexecution-rename) |
| [v2.10.0](https://github.com/UiPath/uipath-python/releases/tag/v2.10.0) | 2026-02-27 | Coded function schema `type` changed from `"agent"` to `"function"` | 🚨 Breaking |
| [v2.9.0](https://github.com/UiPath/uipath-python/releases/tag/v2.9.0) | 2026-02-23 | `platform` extracted to `uipath-platform`, context grounding contract changes, `uipath dev` defaults to `web` | 🚨 Breaking |
| [v2.2.0](https://github.com/UiPath/uipath-python/releases/tag/v2.2.0) | 2025-11-26 | Python 3.11+ required, `UiPath` import moved to `uipath.platform`, configuration architecture redesign | 🚨 Breaking |

## `uipath-langchain`

| Release | Date | What's relevant | Notes |
|---------|------|-----------------|-------|
| [v0.10.0](https://github.com/UiPath/uipath-langchain-python/releases/tag/v0.10.0) | 2026-04-23 | Transport/auth split into new `uipath-llm-client` and `uipath-langchain-client` packages (legacy preserved) | Non-breaking |

## `uipath-runtime`

| Release | Date | What's relevant | Notes |
|---------|------|-----------------|-------|
| [v0.3.0](https://github.com/UiPath/uipath-runtime-python/releases/tag/v0.3.0) | 2025-12-18 | `UiPathDebugBridgeProtocol` renamed to `UiPathDebugProtocol` | 🚨 Breaking (protocol implementers only) |

## Migration: v2.12.0 (eval `WorkloadExecution` rename)

The eval framework's central execution type and its keyword parameters were renamed to
unified-evals terminology. The value passed to every evaluator represents *a workload
execution* (agent, process/orchestration, case management, …), not specifically an agent.

These are breaking changes for code that uses the affected public names. Update as follows:

| Before | After |
|--------|-------|
| `from uipath.eval.models import AgentExecution` | `from uipath.eval.models import WorkloadExecution` |
| `WorkloadExecution(agent_trace=...)` | `WorkloadExecution(workload_trace=...)` |
| `WorkloadExecution(agent_output=...)` | `WorkloadExecution(workload_output=...)` |
| `execution.agent_trace` / `execution.agent_output` | `execution.workload_trace` / `execution.workload_output` |
| `evaluator.evaluate(agent_execution=...)` | `evaluator.evaluate(workload_execution=...)` |
| `evaluator.validate_and_evaluate_criteria(agent_execution=...)` | `evaluator.validate_and_evaluate_criteria(workload_execution=...)` |

What still works:

- **`AgentExecution` (the class name)** still resolves to `WorkloadExecution`.
- **`agent_output` and `agent_trace` (the field names)** work again from **v2.17.25**, for reading
  and for constructing. In v2.12.0 to v2.17.24 a custom evaluator that reads them scores 0.
- **`agent_execution=` (the keyword)** works again from **v2.17.25** on `evaluate`,
  `validate_and_evaluate_criteria`, `_create_evaluation_prompt` and `_get_actual_output`, and so does
  `trace_to_str(agent_trace=...)`.
- **Custom evaluators that override `evaluate` / `validate_and_evaluate_criteria` with the old
  `agent_execution` parameter name** keep running, because the runtime dispatches positionally.

The old names print a `FutureWarning` (from v2.17.25, `AgentExecution` printed a `DeprecationWarning`
before) and are removed in **uipath 3.0**.

What still needs the new names: `execution.model_dump()` and the JSON schema have only
`workload_output` and `workload_trace`, so `execution.model_dump().get("agent_output")` is `None`
without an error.

Unchanged (intentionally): the `WorkloadExecution.agent_input` and
`expected_agent_behavior` fields, and the `agent_output` / `agent_execution_time` fields on
`EvalRunUpdatedEvent` and `StudioWebProgressItem` (the latter a Studio Web wire contract).
