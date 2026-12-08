// Cross-reviewer deduplication: merges overlapping findings raised by independent specialists (and across shards on
// large PRs) on the same file and code region into a single prioritized finding that credits every reviewer who caught
// it, snapping line numbers via relocated `currentCode` spans and keeping only verified suggestions.
import { normalizeDiffPath, type GitHubDiffSide } from "@ctrlaltship/sdk/github";
import { SEVERITY_RANK, type CombinedFinding, type Finding, type TitledReview } from "./model.js";
import { MAX_SUGGESTION_CANDIDATES, type RelocatedSpan, type SuggestionCandidate } from "./operations.js";
import { codeFenceLength } from "./source-anchors.js";

const NEARBY_LINE_GAP = 3;
const LINE_SIMILARITY_FLOOR = 0.35;
const FILE_SIMILARITY_FLOOR = 0.5;
const MAX_SUGGESTION_SPAN = 25;
const MAX_FENCE_BACKTICKS = 6;

interface RankedCandidate {
  readonly priority: number;
  readonly severityRank: number;
  readonly candidate: SuggestionCandidate;
}

interface WorkingFinding {
  title: string;
  file: string;
  startLine: number | null;
  line: number | null;
  side: GitHubDiffSide;
  severity: Finding["severity"];
  category: Finding["category"];
  detail: string;
  currentCode: string | null;
  suggestion: string | null;
  suggestionVerified: boolean;
  relocated: boolean;
  reviewerIds: string[];
  reviewers: string[];
  tokens: Set<string>;
}

function rawCandidateId(reviewerIndex: number, findingIndex: number): string {
  return `r${reviewerIndex}-f${findingIndex}`;
}

/** Collect bounded anchor and suggestion candidates across all reviewer passes, prioritizing suggestions and higher severities. */
export function collectRawSuggestionCandidates(reviews: readonly TitledReview[]): SuggestionCandidate[] {
  const ranked: RankedCandidate[] = [];
  for (const [reviewerIndex, review] of reviews.entries()) {
    if (review.outcome.status !== "succeeded") continue;
    for (const [findingIndex, raw] of review.outcome.value.findings.entries()) {
      for (const candidate of toVerificationCandidate(raw, reviewerIndex, findingIndex)) {
        ranked.push({
          priority: candidate.suggestion !== null && candidate.suggestion !== undefined ? 0 : 1,
          severityRank: SEVERITY_RANK[raw.severity],
          candidate,
        });
      }
    }
  }
  return ranked
    .sort((left, right) => left.priority - right.priority || left.severityRank - right.severityRank)
    .slice(0, MAX_SUGGESTION_CANDIDATES)
    .map((entry) => entry.candidate);
}

function toVerificationCandidate(raw: Finding, reviewerIndex: number, findingIndex: number): SuggestionCandidate[] {
  const side = raw.side ?? "RIGHT";
  const suggestionText = raw.suggestion;
  const hasAnchor = raw.currentCode !== null && raw.currentCode.trim().length > 0;
  if (side !== "RIGHT" || raw.line === null || (suggestionText === null && !hasAnchor)) return [];
  const startLine = raw.startLine ?? raw.line;
  const span = raw.line - startLine + 1;
  if (startLine < 1 || span < 1) return [];

  const suggestionFits =
    suggestionText !== null && span <= MAX_SUGGESTION_SPAN && !suggestionText.includes("\0") && codeFenceLength(suggestionText) <= MAX_FENCE_BACKTICKS;

  if (!suggestionFits && !hasAnchor) return [];
  return [
    {
      id: rawCandidateId(reviewerIndex, findingIndex),
      file: raw.file,
      startLine,
      line: raw.line,
      currentCode: raw.currentCode ?? null,
      suggestion: suggestionFits ? suggestionText : null,
    },
  ];
}

/** Combine and prioritize findings across all completed reviewers, applying relocated line spans and verified suggestions. */
export function deduplicateFindings(
  reviews: readonly TitledReview[],
  verifiedRawIds: ReadonlySet<string> = new Set(),
  relocatedSpans: Readonly<Record<string, RelocatedSpan>> = {},
): CombinedFinding[] {
  const merged: WorkingFinding[] = [];
  for (const [reviewerIndex, review] of reviews.entries()) {
    if (review.outcome.status !== "succeeded") continue;
    const reviewerId = review.focus ?? review.title;
    const displayReviewer = baseReviewerTitle(review.title);
    for (const [findingIndex, raw] of review.outcome.value.findings.entries()) {
      const id = rawCandidateId(reviewerIndex, findingIndex);
      const isVerified = verifiedRawIds.has(id);
      const relocated = relocatedSpans[id];
      const normalized = toWorkingFinding(raw, reviewerId, displayReviewer, isVerified, relocated);
      const existing = merged.find((candidate) => isDuplicateFinding(candidate, normalized));
      if (existing) mergeInto(existing, normalized);
      else merged.push(normalized);
    }
  }
  merged.sort(compareFindings);
  return merged.map((entry, index) => ({
    id: `finding-${index + 1}`,
    title: entry.title,
    file: entry.file,
    startLine: entry.startLine,
    line: entry.line,
    side: entry.side,
    severity: entry.severity,
    category: entry.category,
    detail: entry.detail,
    currentCode: entry.currentCode,
    suggestion: entry.suggestion,
    suggestionVerified: entry.suggestionVerified,
    reviewerIds: entry.reviewerIds,
    reviewers: entry.reviewers,
    placement: "summary",
  }));
}

function baseReviewerTitle(title: string): string {
  const parenIndex = title.indexOf(" (");
  return parenIndex > 0 ? title.slice(0, parenIndex) : title;
}

function toWorkingFinding(raw: Finding, reviewerId: string, reviewerTitle: string, rawVerified: boolean, relocated: RelocatedSpan | undefined): WorkingFinding {
  const file = normalizeDiffPath(raw.file) || raw.file.trim();
  const side = raw.side ?? "RIGHT";
  const invertedRange = raw.startLine !== null && (raw.line === null || raw.startLine > raw.line);
  const baseLine = relocated ? relocated.line : raw.line;
  const baseStart = relocated ? relocated.startLine : !invertedRange && raw.startLine !== null ? raw.startLine : baseLine;
  const suggestion = invertedRange || side !== "RIGHT" ? null : raw.suggestion;
  return {
    title: raw.title.trim(),
    file,
    startLine: baseStart,
    line: baseLine,
    side,
    severity: raw.severity,
    category: raw.category,
    detail: raw.detail.trim(),
    currentCode: raw.currentCode ?? null,
    suggestion,
    suggestionVerified: !invertedRange && suggestion !== null && rawVerified,
    relocated: relocated !== undefined,
    reviewerIds: [reviewerId],
    reviewers: [reviewerTitle],
    tokens: significantTokens(`${raw.title} ${raw.detail}`),
  };
}

function isDuplicateFinding(left: WorkingFinding, right: WorkingFinding): boolean {
  if (left.file !== right.file || left.side !== right.side) return false;
  const sameTitle = normalizeTitle(left.title) === normalizeTitle(right.title);
  const similarity = jaccardSimilarity(left.tokens, right.tokens);
  if (left.line === null || right.line === null) {
    return left.line === right.line && (sameTitle || similarity >= FILE_SIMILARITY_FLOOR);
  }
  const leftStart = left.startLine ?? left.line;
  const rightStart = right.startLine ?? right.line;
  const linesNear = Math.max(leftStart, rightStart) <= Math.min(left.line, right.line) + NEARBY_LINE_GAP;
  return linesNear && (sameTitle || similarity >= LINE_SIMILARITY_FLOOR);
}

function mergeInto(target: WorkingFinding, incoming: WorkingFinding): void {
  for (const reviewerId of incoming.reviewerIds) {
    if (!target.reviewerIds.includes(reviewerId)) target.reviewerIds.push(reviewerId);
  }
  for (const reviewer of incoming.reviewers) {
    if (!target.reviewers.includes(reviewer)) target.reviewers.push(reviewer);
  }
  if (SEVERITY_RANK[incoming.severity] < SEVERITY_RANK[target.severity]) {
    target.severity = incoming.severity;
    target.title = incoming.title;
  }
  if (!target.suggestionVerified && incoming.suggestionVerified) {
    target.suggestion = incoming.suggestion;
    target.suggestionVerified = true;
    target.startLine = incoming.startLine;
    target.line = incoming.line;
    target.relocated = incoming.relocated;
  } else if (!target.suggestionVerified && !target.relocated && incoming.relocated) {
    target.startLine = incoming.startLine;
    target.line = incoming.line;
    target.relocated = true;
  }
  if (!target.suggestionVerified && target.suggestion === null && incoming.suggestion !== null) {
    target.suggestion = incoming.suggestion;
  }
  if (incoming.detail.length > target.detail.length) {
    target.detail = incoming.detail;
  }
  for (const token of incoming.tokens) target.tokens.add(token);
}

function compareFindings(left: WorkingFinding, right: WorkingFinding): number {
  const severityDiff = SEVERITY_RANK[left.severity] - SEVERITY_RANK[right.severity];
  if (severityDiff !== 0) return severityDiff;
  const fileDiff = left.file.localeCompare(right.file);
  if (fileDiff !== 0) return fileDiff;
  return (left.line ?? Number.MAX_SAFE_INTEGER) - (right.line ?? Number.MAX_SAFE_INTEGER);
}

function normalizeTitle(title: string): string {
  return title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

export function significantTokens(text: string): Set<string> {
  return new Set(
    text
      .toLowerCase()
      .split(/[^a-z0-9_]+/)
      .filter((word) => word.length >= 3),
  );
}

export function jaccardSimilarity(left: ReadonlySet<string>, right: ReadonlySet<string>): number {
  if (left.size === 0 || right.size === 0) return 0;
  let intersection = 0;
  for (const token of left) {
    if (right.has(token)) intersection += 1;
  }
  return intersection / (left.size + right.size - intersection);
}
