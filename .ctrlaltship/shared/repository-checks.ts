// The repository's own commands on one version, and how each went across its runs: a command that does not pass runs
// once more, and passing then, it is flaky rather than failed.

import type { z } from "zod";
import { type CheckEvidenceSchema, commandOutcome, type RepositorySnapshot, type Settled, type WorkflowContext } from "@ctrlaltship/sdk";
import { type CheckVerdict, checkWithReruns } from "@ctrlaltship/sdk/test-reports";
import type { CheckDefinition } from "../checks.js";
import { type CommandResult, describeChecks } from "./checks-presentation.js";

const outputLimit = 4000;
type CheckEvidence = z.infer<typeof CheckEvidenceSchema>;

/** Each check on `snapshot`, three at once, as one `each` of the scope it runs in. */
export function runChecks(ctx: WorkflowContext, snapshot: RepositorySnapshot, checks: readonly z.infer<typeof CheckDefinition>[]): Promise<CommandResult[]> {
  return ctx.each("commands", checks, { key: (check) => check.id, concurrency: 3 }, async (ctx, { id, report, ...check }) => {
    const request = { snapshot, ...check, ...(report ? { report } : {}) };
    const explain = (outcome: Settled<CheckEvidence>) => describeChecks([runResult(id, outcome)]);
    return commandResult(id, await checkWithReruns(ctx, "command", request, { display: { title: id }, explain }));
  });
}

/** The command's last run, said with how it went across its runs and the tests that were flaky or failed. */
function commandResult(id: string, checked: CheckVerdict): CommandResult {
  const result = runResult(id, checked.runs.at(-1)?.check ?? { status: "failed", kind: "exhausted", message: "" });
  if (checked.status === "passed") return result;
  if (checked.status === "flaky") return { ...result, status: "flaky", outcome: `Failed, then passed when run again. ${result.outcome}`, tests: checked.flaky };
  return { ...result, tests: checked.failed };
}

function runResult(id: string, outcome: Settled<CheckEvidence>): CommandResult {
  if (outcome.status === "failed")
    return { id, command: "", status: "failed", outcome: "It could not run.", output: outcome.message.slice(-outputLimit), tests: [] };
  const { run, preparation } = outcome.value;
  const measured = run ?? preparation.at(-1);
  const result = commandOutcome(measured);
  const words = run ? outcomeWords(result) : `Its preparation did not pass. ${outcomeWords(result)}`;
  return {
    id,
    command: measured?.command ?? "",
    status: run !== null && result.kind === "passed" ? "passed" : "failed",
    outcome: words,
    output: measured?.output.slice(-outputLimit) ?? "",
    tests: [],
  };
}

function outcomeWords(result: ReturnType<typeof commandOutcome>): string {
  if (result.kind === "passed" || result.kind === "failed") return `Exit code ${result.code}.`;
  return `It did not finish: ${result.reason.replaceAll("-", " ")}.`;
}
