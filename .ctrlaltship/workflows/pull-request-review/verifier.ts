// Dedicated read-only finding verifier: inspects the checked-out repository snapshot to filter out hallucinated or
// refuted claims before any GitHub review is posted, while protecting findings corroborated by multiple independent
// specialists and re-sorting findings after any severity demotions.
import type { RepositorySnapshot, WorkflowContext } from "@ctrlaltship/sdk";
import { investigator } from "../../agents.js";
import { PULL_REQUEST_VERIFIER_INSTRUCTIONS } from "../../shared/review-instructions.js";
import { SEVERITY_RANK, VerificationOutputSchema, type CombinedFinding, type TrustedGuidanceFile, type VerificationGrade } from "./model.js";

const MAX_VERIFIED_FINDINGS = 40;

export async function verifyCombinedFindings(
  ctx: WorkflowContext,
  snapshot: RepositorySnapshot,
  trustedGuidance: readonly TrustedGuidanceFile[],
  findings: readonly CombinedFinding[],
): Promise<CombinedFinding[]> {
  if (findings.length === 0) return [];
  const verifier = await ctx.agent("verifier", { profile: investigator, title: "Finding verifier", asks: "deny" });
  const turn = verifier.run({
    snapshot,
    instructions: { text: PULL_REQUEST_VERIFIER_INSTRUCTIONS },
    evidence: {
      trustedGuidance,
      findings: findings.slice(0, MAX_VERIFIED_FINDINGS).map((finding) => ({
        id: finding.id,
        title: finding.title,
        file: finding.file,
        startLine: finding.startLine,
        line: finding.line,
        side: finding.side,
        severity: finding.severity,
        category: finding.category,
        detail: finding.detail,
        independentSpecialists: finding.reviewerIds.length,
      })),
    },
    output: VerificationOutputSchema,
    budget: { wallTimeSeconds: 420 },
  });
  const settled = await ctx.settle("verify-findings", turn, {
    display: { title: "Finding verifier", detail: "Verify reported defects against the checked-out repository." },
  });
  if (settled.status !== "succeeded") return [...findings];
  return applyVerificationGrades(findings, settled.value.grades);
}

/** Pure grading rules: drop non-protected `refuted` claims, demote `uncertain` or overflow items, and restore severity ordering. */
export function applyVerificationGrades(findings: readonly CombinedFinding[], grades: readonly VerificationGrade[]): CombinedFinding[] {
  const byId = new Map(grades.map((grade) => [grade.id, grade]));
  const kept = findings.flatMap((finding, index) => gradeSingleFinding(finding, index, byId.get(finding.id)));

  return orderFindings(kept);
}

/** Severity first, then file and line, then renumber the ids to match. */
export function orderFindings(findings: readonly CombinedFinding[]): CombinedFinding[] {
  return [...findings]
    .sort(
      (left, right) =>
        SEVERITY_RANK[left.severity] - SEVERITY_RANK[right.severity] ||
        left.file.localeCompare(right.file) ||
        (left.line ?? Number.MAX_SAFE_INTEGER) - (right.line ?? Number.MAX_SAFE_INTEGER),
    )
    .map((entry, index) => ({ ...entry, id: `finding-${index + 1}` }));
}

function gradeSingleFinding(finding: CombinedFinding, index: number, grade: VerificationGrade | undefined): CombinedFinding[] {
  if (index >= MAX_VERIFIED_FINDINGS) {
    return [
      {
        ...finding,
        severity: finding.severity === "blocking" ? "important" : finding.severity,
        suggestion: null,
        suggestionVerified: false,
      },
    ];
  }
  if (!grade || grade.verdict === "confirmed") return [finding];
  const corroboratedHighRisk = (finding.severity === "blocking" || finding.category === "security") && finding.reviewerIds.length >= 2;
  if (grade.verdict === "refuted") return corroboratedHighRisk ? [finding] : [];
  return [
    {
      ...finding,
      severity: corroboratedHighRisk && finding.severity !== "nit" ? "important" : "nit",
      suggestion: null,
      suggestionVerified: false,
    },
  ];
}
