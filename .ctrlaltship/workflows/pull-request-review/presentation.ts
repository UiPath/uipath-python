import { ui, type WorkflowStepDetails } from "@ctrlaltship/sdk";
import type { GitHubReviewEvent, GitHubReviewResult } from "@ctrlaltship/sdk/github";
import { stripMarkdownCode } from "../../shared/plain-text.js";
import { capitalizeWord, formatFindingLocation } from "./formatting.js";
import type { CombinedFinding, Finding, TitledReview } from "./model.js";
import { REPRODUCTION_WORDS } from "./reproduction-words.js";

const VERDICT_WORDS: Readonly<Record<GitHubReviewEvent, string>> = {
  COMMENT: "Comment",
  APPROVE: "Approve",
  REQUEST_CHANGES: "Request changes",
};

const PLACEMENT_WORDS: Readonly<Record<CombinedFinding["placement"], string>> = {
  inline: "Inline on diff",
  "inline-suggestion": "Inline with suggestion",
  "already-inline": "Open from earlier review",
  summary: "Review summary",
};

export interface ReviewPresentationInput {
  readonly reviews: readonly TitledReview[];
  readonly revision: string;
  readonly combined?: readonly CombinedFinding[];
  readonly publication?: GitHubReviewResult;
  readonly followUpNotes?: readonly string[];
  readonly publishOff?: boolean;
}

export function presentReviews(input: ReviewPresentationInput) {
  const failed = input.reviews.filter((review) => review.outcome.status === "failed").length;
  const published = input.publication?.status === "published" ? input.publication : undefined;
  const effectiveCombined = reconcileInlinePlacements(input.combined, published?.inlineComments);

  const { status } = reportStatus(input, failed);
  const combinedSection = effectiveCombined ? [presentCombinedFindings(effectiveCombined)] : [];
  const allNotes = publicationNotes(input, published?.note);
  const noteSection = allNotes.length > 0 ? [ui.text("Publication note", allNotes.join(" "))] : [];

  return ui.report({
    title: "Pull request review",
    status,
    facts: [
      { label: "Reviewed revision", value: input.revision.slice(0, 12) },
      { label: "Completed reviews", value: input.reviews.length - failed },
      ...(effectiveCombined ? [{ label: "Combined findings", value: effectiveCombined.length }] : []),
      ...(published ? [{ label: "Inline comments", value: published.inlineComments }] : []),
      ...(published ? [{ label: "Verdict", value: VERDICT_WORDS[published.event] }] : []),
    ],
    sections: [
      ...noteSection,
      ...combinedSection,
      ui.collection({
        title: "Individual reviews",
        emptyMessage: "No reviewers were configured.",
        items: input.reviews.map((review, index) => ({
          id: `review-${index}`,
          title: review.title,
          description: review.outcome.status === "succeeded" ? stripMarkdownCode(review.outcome.value.summary) : review.outcome.message,
          status: {
            label: review.outcome.status === "succeeded" ? "Completed" : "Unavailable",
            tone: review.outcome.status === "succeeded" ? "neutral" : "warning",
          },
          details:
            review.outcome.status === "succeeded"
              ? [
                  ui.table({
                    title: "Reported findings",
                    columns: [
                      { id: "severity", label: "Severity" },
                      { id: "title", label: "Finding" },
                      { id: "file", label: "Location" },
                      { id: "detail", label: "Explanation" },
                    ],
                    emptyMessage: "This reviewer reported no findings.",
                    rows: review.outcome.value.findings.map((finding, findingIndex) => ({
                      id: String(findingIndex),
                      cells: individualFindingCells(finding),
                    })),
                  }),
                ]
              : [],
        })),
      }),
    ],
  });
}

function reportStatus(input: ReviewPresentationInput, failed: number) {
  const stale = input.publication?.status === "stale";
  if (input.publishOff) return { status: { label: "Not posted (publish is off)", tone: "warning" as const } };
  if (stale) return { status: { label: "Not posted (revision changed)", tone: "warning" as const } };
  return failed ? { status: { label: "Partial coverage", tone: "warning" as const } } : { status: { label: "Reviews completed", tone: "neutral" as const } };
}

function publicationNotes(input: ReviewPresentationInput, publishedNote: string | undefined): string[] {
  const off = input.publishOff ? ["The review was not posted: publish is off."] : [];
  return [...off, ...(publishedNote ? [publishedNote] : []), ...(input.followUpNotes ?? [])];
}

function reconcileInlinePlacements(
  combined: readonly CombinedFinding[] | undefined,
  actualInlineCount: number | undefined,
): readonly CombinedFinding[] | undefined {
  if (!combined || actualInlineCount === undefined) return combined;
  let remainingInline = actualInlineCount;
  return combined.map((finding) => {
    if (finding.placement !== "inline" && finding.placement !== "inline-suggestion") return finding;
    if (remainingInline > 0) {
      remainingInline -= 1;
      return finding;
    }
    return { ...finding, placement: "summary" as const };
  });
}

/** Plain-language step details for the `publish` step (never raw GitHub Markdown or code fences). */
export function describePublishedReview(result: GitHubReviewResult, findingsCount: number, followUpNotes: readonly string[] = []): WorkflowStepDetails {
  if (result.status === "stale") {
    return {
      outcome: "Pull-request revision changed; review was not posted",
      sections: [ui.facts("Publication", [{ label: "Destination", value: result.destination }])],
    };
  }
  const allNotes = [...(result.note ? [result.note] : []), ...followUpNotes];
  return {
    outcome: `Combined review posted (${result.inlineComments} inline)`,
    sections: [
      ui.facts("Published review", [
        { label: "Destination", value: result.destination },
        { label: "Verdict", value: VERDICT_WORDS[result.event] },
        { label: "Findings", value: findingsCount },
        { label: "Inline comments", value: result.inlineComments },
      ]),
      ...(allNotes.length > 0 ? [ui.text("Note", allNotes.join(" "))] : []),
    ],
  };
}

function presentCombinedFindings(findings: readonly CombinedFinding[]) {
  const reproduced = findings.some((finding) => finding.reproduction);
  return ui.table({
    title: "Combined findings",
    columns: [
      { id: "severity", label: "Severity" },
      { id: "category", label: "Category" },
      { id: "location", label: "Location" },
      { id: "title", label: "Finding" },
      { id: "reviewers", label: "Raised by" },
      { id: "placement", label: "Where posted" },
      ...(reproduced ? [{ id: "reproduction", label: "Reproduction" }] : []),
    ],
    emptyMessage: "No findings across the completed reviews.",
    rows: findings.map((finding) => ({
      id: finding.id,
      cells: {
        severity: capitalizeWord(finding.severity),
        category: capitalizeWord(finding.category),
        location: formatFindingLocation(finding.file, finding.startLine, finding.line),
        title: stripMarkdownCode(finding.title),
        reviewers: finding.reviewers.join(", "),
        placement: PLACEMENT_WORDS[finding.placement],
        ...(reproduced ? { reproduction: finding.reproduction ? REPRODUCTION_WORDS[finding.reproduction.state] : "Not tried" } : {}),
      },
    })),
  });
}

function individualFindingCells({ severity, title, file, startLine, line, detail }: Finding) {
  return {
    severity: capitalizeWord(severity),
    title: stripMarkdownCode(title),
    file: formatFindingLocation(file, startLine, line),
    detail: stripMarkdownCode(detail),
  };
}

export function describeReviewSnapshot({ snapshot }: { snapshot: { commit: string } }): WorkflowStepDetails {
  return {
    outcome: "Review source frozen",
    transition: { label: "same revision for every reviewer", tone: "on" },
    sections: [ui.facts("Retained source", [{ label: "Revision", value: snapshot.commit.slice(0, 12) }])],
  };
}
