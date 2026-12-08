import type { CombinedFinding } from "./model.js";
import type { ReproductionState } from "./reproduction-model.js";

export const MAX_POSTED_TEST_CHARS = 1200;
export const MAX_POSTED_TEST_LINES = 40;

export const REPRODUCTION_WORDS: Readonly<Record<ReproductionState, string>> = {
  reproduced: "Reproduced by a test",
  "not-reproduced": "Not reproduced by a test",
  "not-validated": "Not validated",
};

/** The test's code when it is short enough to post, else null. */
export function postableTestCode(code: string, length: number): string | null {
  const text = code.replace(/\s+$/, "");
  return text.length > 0 && length <= MAX_POSTED_TEST_CHARS && text.length <= MAX_POSTED_TEST_CHARS && text.split("\n").length <= MAX_POSTED_TEST_LINES
    ? text
    : null;
}

/** One italic line that says what the reproduction showed, or null when none ran. */
export function reproductionNote(finding: CombinedFinding): string | null {
  const { reproduction } = finding;
  if (!reproduction) return null;
  const file = reproduction.testFile ? ` \`${reproduction.testFile.replaceAll("`", "'")}\`` : "";
  if (reproduction.state === "reproduced") return `_A test reproduced this:${file} fails on head._`;
  if (reproduction.state === "not-validated") return `_Not validated: ${reproduction.why}_`;
  return finding.severity === "nit"
    ? "_No test reproduced this, so it is a nit._"
    : `_No test reproduced this. It stays because ${finding.reviewerIds.length} reviewers raised it._`;
}

/** The reproducing test as a fenced block that no backtick in the code can close early. */
export function reproductionCode(finding: CombinedFinding): string | null {
  const code = finding.reproduction?.state === "reproduced" ? finding.reproduction.testCode : null;
  if (!code) return null;
  const longestRun = Math.max(0, ...(code.match(/`+/g) ?? []).map((run) => run.length));
  const fence = "`".repeat(Math.max(3, longestRun + 1));
  return `Reproducing test:\n${fence}\n${code}\n${fence}`;
}
