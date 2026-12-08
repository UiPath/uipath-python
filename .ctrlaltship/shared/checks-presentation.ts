import { type ReportStatus, ui, type WorkflowStepDetails } from "@ctrlaltship/sdk";

/** A command across its runs: passed, flaky (failed, then passed when run again) or failed, with those tests by name. */
export type CommandResult = { id: string; command: string; status: "passed" | "flaky" | "failed"; outcome: string; output: string; tests: readonly string[] };

export const passed: ReportStatus = { label: "Passed", tone: "success" };
const flaky: ReportStatus = { label: "Flaky", tone: "warning" };
/** A command that failed, could not prepare its worktree or did not finish: the line under it says which. */
const notPassed: ReportStatus = { label: "Did not pass", tone: "danger" };
const commandStatus: Record<CommandResult["status"], ReportStatus> = { passed, flaky, failed: notPassed };

/** The Checks tab and the box the commands ran in: each command's result and output. */
export function checksReport(results: readonly CommandResult[]) {
  return ui.report({ title: "Checks", sections: describeChecks(results).sections });
}

export function describeChecks(results: readonly CommandResult[]): WorkflowStepDetails {
  const ids = (status: CommandResult["status"]) => results.filter((result) => result.status === status).map((result) => result.id);
  const [failures, flakes] = [ids("failed"), ids("flaky")];
  const items = results.map((result) => ({
    id: result.id,
    title: result.id,
    description: result.outcome,
    status: commandStatus[result.status],
    details: [printed("Command", result.command, "It did not start."), printed("Output", result.output, "No output."), ...testsText(result)],
  }));
  const outcome = failures.length ? `${failures.join(", ")} did not pass` : allPass(results.length);
  return { outcome: flakes.length ? `${outcome}; flaky: ${flakes.join(", ")}` : outcome, sections: [ui.collection({ title: "Commands", items })] };
}

/** What a command ran or printed, drawn exactly as written, with nothing in it read; `none` when there is nothing. */
function printed(title: string, written: string, none: string) {
  return written ? ui.printed(title, written) : ui.text(title, none);
}

/** One line per command, for a pull request's description: "- `lint`: passed". */
export function checkedLines(results: readonly CommandResult[]): string[] {
  return results.map((result) => `- \`${result.id}\`: ${result.status === "failed" ? "did not pass" : result.status}`);
}

/** The tests a flaky or failed command named in its report, one a line. */
function testsText(result: CommandResult) {
  return result.tests.length ? [ui.text(result.status === "flaky" ? "Flaky tests" : "Failed tests", result.tests.join("\n"))] : [];
}

function allPass(count: number): string {
  return count === 1 ? "The check passes" : `All ${count} checks pass`;
}
