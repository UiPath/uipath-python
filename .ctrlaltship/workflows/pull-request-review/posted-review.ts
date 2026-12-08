// Builds the GitHub review payload from the independent specialist passes: partitions deduplicated findings into
// inline diff comments (with verified `suggestion` blocks, skipping duplicate inline threads already open from an
// earlier Ctrl Alt Ship pass) versus outside-the-diff findings in the summary, and chooses the review verdict.
import { canCommentOnDiffRange, type GitHubPullRequestFiles, type GitHubReviewCommentInput, type GitHubReviewEvent } from "@ctrlaltship/sdk/github";
import { deduplicateFindings, jaccardSimilarity, significantTokens } from "./deduplicate.js";
import { capitalizeWord, formatFindingLocation } from "./formatting.js";
import type { CombinedFinding, PriorInlineComment, ResolvableReviewThread, TitledReview, VerdictPolicy } from "./model.js";
import { formatFencedSuggestion } from "./operations.js";
import { reproductionCode, reproductionNote } from "./reproduction-words.js";

const MAX_INLINE_COMMENTS = 25;
const THREAD_LINE_GAP = 3;
const THREAD_SIMILARITY_FLOOR = 0.4;
const LIMITS = { review: 16_000, summary: 600, indexDetail: 260, outsideDetail: 1200, inlineBody: 7500 } as const;
const LAST_LINE_BUDGET = 80;

interface BodyFormatContext {
  readonly commit: string;
  readonly baseCommit: string | null;
  readonly repositorySlug: string | null;
  readonly removedPaths: ReadonlySet<string>;
  readonly previousPaths: ReadonlyMap<string, string>;
}

export interface BuildPostedReviewOptions {
  readonly baseCommit?: string | null;
  readonly deduplicated?: readonly CombinedFinding[];
  readonly openInlineComments?: readonly PriorInlineComment[];
  readonly diffFiles?: GitHubPullRequestFiles;
  readonly repositorySlug?: string | null;
  readonly verdictPolicy?: VerdictPolicy;
  readonly completeCoverage?: boolean;
}

export interface BuiltPostedReview {
  readonly body: string;
  readonly findings: number;
  readonly event: GitHubReviewEvent;
  readonly comments: GitHubReviewCommentInput[];
  readonly placedFindings: CombinedFinding[];
}

/** Build the combined top-level review body, inline diff comments, and verdict for `github.publishReview`. */
export function postedReview(commit: string, reviews: readonly TitledReview[], options: BuildPostedReviewOptions = {}): BuiltPostedReview {
  const baseFindings = options.deduplicated ? [...options.deduplicated] : deduplicateFindings(reviews);
  const openInline = options.openInlineComments ?? [];
  const diff = options.diffFiles ?? { files: [], truncated: false };
  const removedPaths = new Set(diff.files.filter((file) => file.status === "removed").map((file) => file.filename));
  const previousPaths = new Map(diff.files.flatMap((file) => (file.previousFilename ? [[file.filename, file.previousFilename] as const] : [])));
  const comments: GitHubReviewCommentInput[] = [];

  const placedFindings = baseFindings.map((finding): CombinedFinding => {
    const side = finding.side ?? "RIGHT";
    const suggestionVerified = side === "RIGHT" && finding.suggestion !== null && finding.suggestionVerified;
    const normalizedFinding = { ...finding, suggestionVerified };
    if (finding.line !== null && isAlreadyPostedInline(normalizedFinding, openInline)) {
      return { ...normalizedFinding, placement: "already-inline" };
    }
    const canInline =
      comments.length < MAX_INLINE_COMMENTS &&
      finding.line !== null &&
      canCommentOnDiffRange(diff, {
        path: finding.file,
        ...(finding.startLine !== null ? { startLine: finding.startLine } : {}),
        line: finding.line,
        side,
      });
    if (!canInline || finding.line === null) {
      return { ...normalizedFinding, placement: "summary" };
    }
    comments.push(toInlineComment(normalizedFinding, finding.line));
    return {
      ...normalizedFinding,
      placement: suggestionVerified ? "inline-suggestion" : "inline",
    };
  });

  const completeCoverage =
    options.completeCoverage ?? (reviews.length > 0 && reviews.every((review) => review.outcome.status === "succeeded") && !diff.truncated);
  const event = chooseReviewEvent(options.verdictPolicy ?? "comment", completeCoverage, placedFindings);
  const bodyContext: BodyFormatContext = {
    commit,
    baseCommit: options.baseCommit ?? null,
    repositorySlug: options.repositorySlug ?? null,
    removedPaths,
    previousPaths,
  };
  const body = formatTopLevelBody(reviews, placedFindings, bodyContext);
  return { body, findings: placedFindings.length, event, comments, placedFindings };
}

/** Select unresolved Ctrl Alt Ship threads with zero human replies whose defects were fixed on a complete review pass. */
export function selectThreadsToAutoResolve(resolvableThreads: readonly ResolvableReviewThread[], placedFindings: readonly CombinedFinding[]): string[] {
  return resolvableThreads
    .filter((thread) => !thread.hasHumanReply && !threadStillMatchesFinding(thread, placedFindings))
    .map((thread) => thread.threadId)
    .slice(0, 20);
}

function threadStillMatchesFinding(thread: ResolvableReviewThread, findings: readonly CombinedFinding[]): boolean {
  const lowerBody = thread.body.toLowerCase();
  const threadTokens = significantTokens(thread.body);
  return findings.some((finding) => {
    if (finding.file !== thread.path) return false;
    const normalizedTitle = oneLine(finding.title, 200).toLowerCase();
    if (lowerBody.includes(normalizedTitle)) return true;
    const similarWords = jaccardSimilarity(threadTokens, significantTokens(`${finding.title} ${finding.detail}`)) >= THREAD_SIMILARITY_FLOOR;
    if (thread.isOutdated || thread.line === null || finding.line === null) return similarWords;
    if (finding.side !== thread.side) return false;
    const start = finding.startLine ?? finding.line;
    const overlapsSpan = thread.line >= start - THREAD_LINE_GAP && thread.line <= finding.line + THREAD_LINE_GAP;
    return overlapsSpan;
  });
}

function isAlreadyPostedInline(finding: CombinedFinding, openInline: readonly PriorInlineComment[]): boolean {
  const endLine = finding.line;
  if (endLine === null) return false;
  const normalizedTitle = oneLine(finding.title, 200).toLowerCase();
  const findingTokens = significantTokens(finding.title);
  const side = finding.side ?? "RIGHT";
  const start = finding.startLine ?? endLine;
  return openInline.some((comment) => {
    if (comment.path !== finding.file || (comment.side ?? "RIGHT") !== side) return false;
    const overlaps = comment.line >= start - THREAD_LINE_GAP && comment.line <= endLine + THREAD_LINE_GAP;
    if (!overlaps) return false;
    return comment.body.toLowerCase().includes(normalizedTitle) || jaccardSimilarity(findingTokens, significantTokens(comment.body)) >= THREAD_SIMILARITY_FLOOR;
  });
}

/** Under `gate`, approve whenever coverage is complete and zero `blocking` issues remain (clearing prior `CHANGES_REQUESTED`). */
function chooseReviewEvent(policy: VerdictPolicy, completeCoverage: boolean, findings: readonly CombinedFinding[]): GitHubReviewEvent {
  if (policy === "comment") return "COMMENT";
  if (findings.some((finding) => finding.severity === "blocking")) return "REQUEST_CHANGES";
  const unvalidated = findings.some((finding) => finding.reproduction?.state === "not-validated");
  return completeCoverage && !unvalidated ? "APPROVE" : "COMMENT";
}

function toInlineComment(finding: CombinedFinding, endLine: number): GitHubReviewCommentInput {
  const side = finding.side ?? "RIGHT";
  const header = `**[${capitalizeWord(finding.severity)} · ${capitalizeWord(finding.category)}]** ${oneLine(finding.title, 200)}`;
  const attribution = `_Raised by ${finding.reviewers.join(", ")}_`;
  const suggestionBlock =
    finding.suggestionVerified && side === "RIGHT" && finding.suggestion !== null ? formatFencedSuggestion("suggestion", finding.suggestion) : null;
  const note = reproductionNote(finding);
  const code = reproductionCode(finding);
  const extras = [...(note ? [note] : []), ...(code ? [code] : [])];
  const overhead =
    header.length + attribution.length + extras.reduce((total, extra) => total + extra.length + 2, 0) + (suggestionBlock ? suggestionBlock.length + 6 : 4) + 24;
  const detailBudget = Math.max(200, LIMITS.inlineBody - overhead);
  const detail = truncateClosingFences(finding.detail.trim(), detailBudget);
  const body = [header, attribution, detail, ...extras, ...(suggestionBlock ? [suggestionBlock] : [])].join("\n\n");
  return {
    path: finding.file,
    ...(finding.startLine !== null && finding.startLine < endLine ? { startLine: finding.startLine } : {}),
    line: endLine,
    side,
    body,
  };
}

function formatTopLevelBody(reviews: readonly TitledReview[], findings: readonly CombinedFinding[], context: BodyFormatContext): string {
  const headline = headlineOf(context.commit, reviews, findings);
  const reviewerParagraphs = reviews.map(reviewerWords);
  const fixedSections = [headline, ...reviewerParagraphs];
  if (findings.length === 0) return fixedSections.join("\n\n");

  const indexLines = findings.map(indexLine);
  const outsideFindings = findings.filter((finding) => finding.placement === "summary");
  const outsideBlocks = outsideFindings.map((finding) => outsideFindingBlock(finding, context));

  const sections = [...fixedSections];
  let budget = LIMITS.review - LAST_LINE_BUDGET - textLength(sections);
  const fittedIndex = fitLines(indexLines, Math.max(0, budget - 20));
  if (fittedIndex.length > 0) {
    const indexSection = ["### Findings", ...fittedIndex].join("\n");
    sections.push(indexSection);
    budget -= indexSection.length + 2;
  }
  const fittedOutside = fitParagraphs(outsideBlocks, Math.max(0, budget - 36));
  if (fittedOutside.length > 0) {
    sections.push(["### Outside-the-diff findings", ...fittedOutside].join("\n\n"));
  }
  const omitted = Math.max(findings.length - fittedIndex.length, outsideBlocks.length - fittedOutside.length);
  if (omitted > 0) sections.push(`The task holds ${counted(omitted, "more finding")}.`);
  return sections.join("\n\n");
}

function headlineOf(commit: string, reviews: readonly TitledReview[], findings: readonly CombinedFinding[]): string {
  const unfinished = reviews.filter(({ outcome }) => outcome.status === "failed").length;
  const inlineCount = findings.filter((finding) => finding.placement === "inline" || finding.placement === "inline-suggestion").length;
  const placementNote = inlineCount > 0 ? ` (${counted(inlineCount, "inline comment")})` : "";
  const missing = unfinished ? ` ${unfinished} of ${reviews.length} reviewers did not finish.` : "";
  return `Reviewed commit ${commit.slice(0, 12)}: ${foundWords(findings.length)}.${placementNote}${missing}`;
}

function reviewerWords({ title, outcome }: TitledReview): string {
  const name = `**${oneLine(title, 100)}**`;
  if (outcome.status === "failed") return `${name} did not finish, so its part of the review is missing.`;
  const { findings, summary } = outcome.value;
  return `${name}: ${foundWords(findings.length)}. ${oneLine(summary, LIMITS.summary)}`;
}

function indexLine(finding: CombinedFinding): string {
  const safeFile = oneLine(finding.file, 300).replaceAll("`", "'");
  const where = formatFindingLocation(safeFile, finding.startLine, finding.line);
  const tag = `[${finding.severity} · ${finding.category}]`;
  const notes: Readonly<Record<CombinedFinding["placement"], string>> = {
    inline: " _(inline)_",
    "inline-suggestion": " _(inline suggestion)_",
    "already-inline": " _(still open)_",
    summary: "",
  };
  const reproduction = reproductionNote(finding);
  return `- ${tag} \`${where}\` ${oneLine(finding.title, 200)}: ${oneLine(finding.detail, LIMITS.indexDetail)}${notes[finding.placement]}${reproduction ? ` ${oneLine(reproduction, 200)}` : ""}`;
}

function outsideFindingBlock(finding: CombinedFinding, context: BodyFormatContext): string {
  const safeFile = oneLine(finding.file, 300).replaceAll("`", "'");
  const where = formatFindingLocation(safeFile, finding.startLine, finding.line);
  const useBase = finding.side === "LEFT" || context.removedPaths.has(finding.file);
  const linkCommit = useBase ? context.baseCommit : context.commit;
  const linkPath = useBase ? (context.previousPaths.get(finding.file) ?? finding.file) : finding.file;
  const link = linkCommit ? blobPermalink(context.repositorySlug, linkCommit, linkPath, finding) : null;
  const locationLabel = link ? `[\`${where}\`](${link})` : `\`${where}\``;
  const heading = `**[${capitalizeWord(finding.severity)} · ${capitalizeWord(finding.category)}]** ${locationLabel} — ${oneLine(finding.title, 200)} _(${finding.reviewers.join(", ")})_`;
  const detail = truncateClosingFences(finding.detail.trim(), LIMITS.outsideDetail);
  const proposed =
    !finding.suggestionVerified || finding.suggestion === null
      ? ""
      : finding.suggestion === ""
        ? `\n\n_Proposed change: remove \`${where}\`._`
        : `\n\nProposed replacement:\n${formatFencedSuggestion("", finding.suggestion)}`;
  const reproduction = [reproductionNote(finding), reproductionCode(finding)].filter((part) => part !== null).map((part) => `\n\n${part}`);
  return `${heading}\n\n${detail}${reproduction.join("")}${proposed}`;
}

function blobPermalink(repositorySlug: string | null, commit: string, targetPath: string, finding: Pick<CombinedFinding, "startLine" | "line">): string | null {
  if (!repositorySlug || targetPath.startsWith("/")) return null;
  const segments = targetPath.split("/");
  if (segments.some((part) => !part || part === "." || part === "..")) return null;
  const encodedPath = segments.map((part) => encodeURIComponent(part).replaceAll("(", "%28").replaceAll(")", "%29")).join("/");
  const anchor =
    finding.line === null
      ? ""
      : finding.startLine !== null && finding.startLine < finding.line
        ? `#L${finding.startLine}-L${finding.line}`
        : `#L${finding.line}`;
  return `https://github.com/${repositorySlug}/blob/${commit}/${encodedPath}${anchor}`;
}

function fitLines(lines: readonly string[], room: number): string[] {
  const kept: string[] = [];
  let used = 0;
  for (const line of lines) {
    if (used + line.length + 1 > room) break;
    kept.push(line);
    used += line.length + 1;
  }
  return kept;
}

function fitParagraphs(paragraphs: readonly string[], room: number): string[] {
  const kept: string[] = [];
  let used = 0;
  for (const paragraph of paragraphs) {
    if (used + paragraph.length + 2 > room) break;
    kept.push(paragraph);
    used += paragraph.length + 2;
  }
  return kept;
}

function oneLine(text: string, limit: number): string {
  const line = text.replace(/\s+/g, " ").trim();
  return line.length > limit ? `${safeSlice(line, limit - 1)}…` : line;
}

/** Cut `text` safely at `limit` while closing any unclosed fenced code block so subsequent Markdown fences cannot break. */
function truncateClosingFences(text: string, limit: number): string {
  if (text.length <= limit) return closeUnmatchedFence(text);
  const truncated = safeSlice(text, limit - 24).trimEnd();
  return `${closeUnmatchedFence(truncated)}\n\n_(Truncated)_`;
}

function closeUnmatchedFence(text: string): string {
  let openFence: string | null = null;
  for (const line of text.split("\n")) {
    const match = /^\s*(`{3,})/.exec(line);
    const ticks = match?.[1];
    if (!ticks) continue;
    if (openFence === null) openFence = ticks;
    else if (ticks.length >= openFence.length && /^\s*`{3,}\s*$/.test(line)) openFence = null;
  }
  return openFence ? `${text}\n${openFence}` : text;
}

function safeSlice(text: string, maxUnits: number): string {
  const sliced = text.slice(0, Math.max(0, maxUnits));
  const lastCode = sliced.charCodeAt(sliced.length - 1);
  return lastCode >= 0xd800 && lastCode <= 0xdbff ? sliced.slice(0, -1) : sliced;
}

function foundWords(findings: number): string {
  return findings ? counted(findings, "finding") : "no findings";
}

function counted(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function textLength(paragraphs: readonly string[]): number {
  return paragraphs.reduce((total, paragraph) => total + paragraph.length + 2, 0);
}
