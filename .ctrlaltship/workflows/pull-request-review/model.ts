import { z } from "zod";
import type { Settled } from "@ctrlaltship/sdk";
import type { SourceFileCategory } from "@ctrlaltship/sdk/source-files";
import type { FindingReproduction } from "./reproduction-model.js";
import { GitHubDiffSideSchema, type GitHubDiffSide } from "@ctrlaltship/sdk/github";

export const VerdictPolicySchema = z
  .union([z.literal("comment").meta({ title: "Comment only" }), z.literal("gate").meta({ title: "Approve or request changes" })])
  .meta({
    title: "Review verdict",
    description: "Post a non-blocking comment review, or approve changes with no blocking defects and request changes when blocking issues are found.",
  });
export type VerdictPolicy = z.infer<typeof VerdictPolicySchema>;

const FindingSeveritySchema = z.enum(["blocking", "important", "nit"]);
type FindingSeverity = z.infer<typeof FindingSeveritySchema>;

const FindingCategorySchema = z.enum(["correctness", "security", "architecture", "performance", "tests", "maintainability"]);
type FindingCategory = z.infer<typeof FindingCategorySchema>;

/** One finding a reviewer reports against the checked-out head snapshot (or base diff side for removed code). */
const FindingSchema = z.object({
  title: z.string().min(1).max(200),
  file: z.string().min(1).max(300),
  startLine: z.number().int().positive().nullable().default(null),
  line: z.number().int().positive().nullable(),
  side: GitHubDiffSideSchema.default("RIGHT"),
  severity: FindingSeveritySchema.default("important"),
  category: FindingCategorySchema.default("correctness"),
  detail: z.string().min(1).max(2000),
  currentCode: z.string().max(4000).nullable().default(null),
  suggestion: z.string().max(4000).nullable().default(null),
});
export type Finding = z.infer<typeof FindingSchema>;

export const ReviewSchema = z.object({
  findings: z.array(FindingSchema).max(40),
  summary: z.string().max(2000),
});
type ReviewOutput = z.infer<typeof ReviewSchema>;
type ReviewOutcome = Settled<ReviewOutput>;

const VerificationGradeSchema = z.object({
  id: z.string().min(1).max(80),
  verdict: z.enum(["confirmed", "refuted", "uncertain"]),
  note: z.string().max(300).default(""),
});
export type VerificationGrade = z.infer<typeof VerificationGradeSchema>;

export const VerificationOutputSchema = z.object({
  grades: z.array(VerificationGradeSchema).max(40),
});

/** One reviewer's pass, under the title it goes by in the Flow. */
export interface TitledReview {
  readonly focus?: string;
  readonly shardId?: string;
  readonly title: string;
  readonly outcome: ReviewOutcome;
}

export interface PriorInlineComment {
  readonly path: string;
  readonly line: number;
  readonly side?: GitHubDiffSide;
  readonly body: string;
}

export interface ResolvableReviewThread {
  readonly threadId: string;
  readonly path: string;
  readonly line: number | null;
  readonly side: GitHubDiffSide;
  readonly isOutdated: boolean;
  readonly body: string;
  readonly hasHumanReply: boolean;
}

export interface TrustedGuidanceFile {
  readonly path: string;
  readonly content: string;
}

export interface CiCheckSummary {
  readonly name: string;
  readonly status: string;
}

/** Bounded context from trusted earlier reviews and threads on the pull request, passed only as fenced evidence. */
export interface PriorReviewContext {
  readonly previousReviewedCommit: string | null;
  readonly previousFindings: number | null;
  readonly previousSummary: string | null;
  readonly openOwnInlineComments: readonly PriorInlineComment[];
  readonly resolvedThreads: readonly { readonly path: string; readonly line: number | null; readonly body: string }[];
  readonly resolvableOwnThreads: readonly ResolvableReviewThread[];
  readonly recentThreads: readonly {
    readonly author: string;
    readonly path: string | null;
    readonly line: number | null;
    readonly body: string;
  }[];
}

export interface ChangedFileSummary {
  readonly filename: string;
  readonly previousFilename: string | null;
  readonly status: string;
  readonly additions: number;
  readonly deletions: number;
  readonly hunkRanges: readonly string[];
}

export interface SkippedFileSummary {
  readonly filename: string;
  readonly category: Exclude<SourceFileCategory, "source">;
}

export interface ReviewShard {
  readonly id: string;
  readonly label: string;
  readonly files: readonly ChangedFileSummary[];
}

/** A finding after cross-reviewer deduplication and verification, before and after inline diff placement. */
export interface CombinedFinding {
  readonly id: string;
  readonly title: string;
  readonly file: string;
  readonly startLine: number | null;
  readonly line: number | null;
  readonly side: GitHubDiffSide;
  readonly severity: FindingSeverity;
  readonly category: FindingCategory;
  readonly detail: string;
  readonly currentCode: string | null;
  readonly suggestion: string | null;
  readonly suggestionVerified: boolean;
  readonly reviewerIds: readonly string[];
  readonly reviewers: readonly string[];
  readonly placement: "inline" | "inline-suggestion" | "already-inline" | "summary";
  readonly reproduction?: FindingReproduction;
}

export const SEVERITY_RANK: Readonly<Record<FindingSeverity, number>> = {
  blocking: 0,
  important: 1,
  nit: 2,
};
