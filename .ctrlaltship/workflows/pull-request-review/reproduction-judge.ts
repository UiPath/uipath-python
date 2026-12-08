import type { CommandResultSchema, Settled } from "@ctrlaltship/sdk";
import type { z } from "zod";
import type { CombinedFinding } from "./model.js";
import type { FindingReproduction, ReproducerOutput } from "./reproduction-model.js";
import { orderFindings } from "./verifier.js";

export const MAX_REPRODUCED_FINDINGS = 5;

/** The first findings, in review order, that a failing test can make a case for. */
export function selectForReproduction(findings: readonly CombinedFinding[]): CombinedFinding[] {
  return findings.filter((finding) => finding.severity === "blocking" || finding.severity === "important").slice(0, MAX_REPRODUCED_FINDINGS);
}

type CommandRun = z.output<typeof CommandResultSchema>;
type TestRun = { readonly failed: string } | "passed" | { readonly unknown: string };

/** What the workflow's own run of the agent's test showed; anything but a clean exit is unknown. */
export function readTestRun(run: Settled<CommandRun>): TestRun {
  if (run.status === "failed") return { unknown: "The workflow could not run the test." };
  const { execution } = run.value;
  if (!execution.started) return { unknown: "The test did not start." };
  if (execution.timedOut) return { unknown: "The test run timed out." };
  if (execution.cancelled || execution.exit.status !== "reported" || execution.exit.code === undefined)
    return { unknown: "The test run ended with no exit code." };
  return execution.exit.code === 0 ? "passed" : { failed: run.value.output };
}

/** Settle one finding's state from the agent's report and the workflow's own run; a disagreement is not validated. */
export function judgeReproduction(agent: Settled<ReproducerOutput>, run: TestRun | null): FindingReproduction {
  if (agent.status === "failed") return unvalidated("The reproducer did not finish.", null);
  const { verdict, testFile } = agent.value;
  if (verdict === "could-not-run") return unvalidated("The reproducer could not run a test.", testFile);
  if (run === null) return unvalidated("The test was not run by the workflow.", testFile);
  if (typeof run === "object" && "unknown" in run) return unvalidated(run.unknown, testFile);
  if (verdict === "not-reproduced" && run === "passed") return { state: "not-reproduced", why: "The test passes on head.", testFile, testCode: null };
  if (verdict === "reproduced" && run !== "passed") return judgeFailure(agent.value, run.failed);
  return unvalidated(`The reproducer said ${verdict}, but the workflow's run of the test ${run === "passed" ? "passed" : "failed"}.`, testFile);
}

/** A failing run counts only when it shows the failure the reproducer said the defect causes. */
function judgeFailure({ testFile, expectedFailure }: ReproducerOutput, output: string): FindingReproduction {
  if (!expectedFailure) return unvalidated("The reproducer named no failure to expect.", testFile);
  if (!output.includes(expectedFailure)) return unvalidated("The workflow's run of the test failed, but not with the expected failure.", testFile);
  return { state: "reproduced", why: "The test fails on head.", testFile, testCode: null };
}

function unvalidated(why: string, testFile: string | null): FindingReproduction {
  return { state: "not-validated", why, testFile, testCode: null };
}

/** Attach each state; demote a finding no test reproduced to a nit unless two reviewers raised it; keep review order. */
export function applyReproductions(findings: readonly CombinedFinding[], reproductions: ReadonlyMap<string, FindingReproduction>): CombinedFinding[] {
  return orderFindings(
    findings.map((finding) => {
      const reproduction = reproductions.get(finding.id);
      if (!reproduction) return finding;
      if (reproduction.state !== "not-reproduced" || finding.reviewerIds.length >= 2) return { ...finding, reproduction };
      return { ...finding, severity: "nit" as const, suggestion: null, suggestionVerified: false, reproduction };
    }),
  );
}
