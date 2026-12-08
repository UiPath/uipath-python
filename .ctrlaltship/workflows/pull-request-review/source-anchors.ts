// Deterministic text-first source anchor resolution and replacement validation: locates verbatim code snippets in
// worktree files so slight line-number drift snaps to the true lines, while ambiguous or mismatched anchors fail closed.

export interface CodeAnchorTarget {
  readonly snippet: string;
  readonly startLine?: number | null;
  readonly endLine?: number | null;
  readonly maxDriftLines?: number;
}

export type CodeAnchorMatch =
  | { readonly status: "matched"; readonly startLine: number; readonly endLine: number; readonly exact: boolean }
  | { readonly status: "not-found" }
  | { readonly status: "ambiguous" };

export interface ReplacementValidationRequest {
  readonly currentCode?: string | null;
  readonly replacement: string;
  readonly startLine: number;
  readonly endLine: number;
  readonly maxSpanLines?: number;
  readonly maxDriftLines?: number;
}

type ReplacementValidationReason = "invalid-bounds" | "anchor-mismatch" | "ambiguous-anchor" | "unchanged" | "indentation-lost" | "unsafe-content";

export type ReplacementValidationResult =
  | { readonly valid: true; readonly startLine: number; readonly endLine: number; readonly fenceLength: number }
  | { readonly valid: false; readonly reason: ReplacementValidationReason };

const DEFAULT_MAX_SPAN = 25;
const DEFAULT_MAX_DRIFT = 15;
const MAX_FENCE_BACKTICKS = 6;

interface SpanHit {
  readonly startLine: number;
  readonly endLine: number;
}

/** Locate `target.snippet` in `fileContent`, disambiguating duplicate hits only when the drift window holds a single match or one unique zero-drift hit. */
export function locateCodeSnippet(fileContent: string, target: CodeAnchorTarget): CodeAnchorMatch {
  if (!fileContent || fileContent.includes("\0") || !target.snippet || target.snippet.includes("\0")) {
    return { status: "not-found" };
  }
  if (!validOptionalLineHints(target)) return { status: "not-found" };
  const fileLines = splitSourceLines(fileContent);
  const snippetLines = splitSnippetLines(target.snippet);
  if (snippetLines.length === 0 || snippetLines.every((line) => line.trim() === "") || snippetLines.length > fileLines.length) {
    return { status: "not-found" };
  }

  const exactHits = findWindowMatches(fileLines, snippetLines, (left, right) => left.trimEnd() === right.trimEnd());
  const exactMatch = exactHits.length > 0 ? selectDisambiguatedHit(exactHits, target, true) : { status: "not-found" as const };
  if (exactMatch.status !== "not-found") return exactMatch;

  const trimmedHits = findWindowMatches(fileLines, snippetLines, (left, right) => left.trim() === right.trim());
  if (trimmedHits.length > 0) {
    return selectDisambiguatedHit(trimmedHits, target, false);
  }
  return { status: "not-found" };
}

/** Validate a proposed replacement block against `fileContent`, snapping `startLine..endLine` when `currentCode` is supplied. */
export function validateCodeReplacement(fileContent: string, request: ReplacementValidationRequest): ReplacementValidationResult {
  if (!fileContent || fileContent.includes("\0") || request.replacement.includes("\0")) {
    return { valid: false, reason: "unsafe-content" };
  }
  const maxSpan = request.maxSpanLines ?? DEFAULT_MAX_SPAN;
  if (!validReplacementBounds(request, maxSpan)) {
    return { valid: false, reason: "invalid-bounds" };
  }
  const fenceLength = codeFenceLength(request.replacement);
  if (fenceLength > MAX_FENCE_BACKTICKS) {
    return { valid: false, reason: "unsafe-content" };
  }

  const fileLines = splitSourceLines(fileContent);
  const resolved = resolveTargetLines(fileContent, fileLines.length, request);
  if (!resolved.ok) return { valid: false, reason: resolved.reason };

  const span = resolved.endLine - resolved.startLine + 1;
  if (span < 1 || span > maxSpan) return { valid: false, reason: "invalid-bounds" };

  const currentLines = fileLines.slice(resolved.startLine - 1, resolved.endLine);
  const proposedLines = splitReplacementLines(request.replacement);
  if (linesIdentical(currentLines, proposedLines)) {
    return { valid: false, reason: "unchanged" };
  }
  if (lostLeadingIndentation(currentLines, proposedLines)) {
    return { valid: false, reason: "indentation-lost" };
  }
  return { valid: true, startLine: resolved.startLine, endLine: resolved.endLine, fenceLength };
}

/** Format `code` inside a backtick fence strictly longer than any inner backtick run; `""` emits an empty deletion fence. */
export function renderCodeFence(info: string, code: string): string {
  const safeInfo = info.replace(/[`\r\n]/g, "").trim();
  const fence = "`".repeat(codeFenceLength(code));
  if (code === "") return `${fence}${safeInfo}\n${fence}`;
  const body = splitReplacementLines(code).join("\n");
  return `${fence}${safeInfo}\n${body}\n${fence}`;
}

export function codeFenceLength(code: string): number {
  let longest = 2;
  for (const match of code.matchAll(/`+/g)) {
    longest = Math.max(longest, match[0].length);
  }
  return Math.max(3, longest + 1);
}

function validOptionalLineHints(target: CodeAnchorTarget): boolean {
  const { startLine, endLine, maxDriftLines } = target;
  if (startLine !== undefined && startLine !== null && (!Number.isInteger(startLine) || startLine < 1)) return false;
  if (endLine !== undefined && endLine !== null && (!Number.isInteger(endLine) || endLine < 1)) return false;
  if (startLine !== undefined && startLine !== null && endLine !== undefined && endLine !== null && endLine < startLine) return false;
  if (maxDriftLines !== undefined && (!Number.isInteger(maxDriftLines) || maxDriftLines < 0)) return false;
  return true;
}

function validReplacementBounds(request: ReplacementValidationRequest, maxSpan: number): boolean {
  return (
    Number.isInteger(request.startLine) &&
    Number.isInteger(request.endLine) &&
    request.startLine >= 1 &&
    request.endLine >= request.startLine &&
    Number.isInteger(maxSpan) &&
    maxSpan >= 1 &&
    (request.maxDriftLines === undefined || (Number.isInteger(request.maxDriftLines) && request.maxDriftLines >= 0))
  );
}

function resolveTargetLines(
  fileContent: string,
  totalLines: number,
  request: ReplacementValidationRequest,
): { ok: true; startLine: number; endLine: number } | { ok: false; reason: ReplacementValidationReason } {
  if (typeof request.currentCode === "string") {
    if (request.currentCode.trim().length === 0) return { ok: false, reason: "anchor-mismatch" };
    const matched = locateCodeSnippet(fileContent, {
      snippet: request.currentCode,
      startLine: request.startLine,
      endLine: request.endLine,
      maxDriftLines: request.maxDriftLines ?? DEFAULT_MAX_DRIFT,
    });
    if (matched.status === "not-found") return { ok: false, reason: "anchor-mismatch" };
    if (matched.status === "ambiguous") return { ok: false, reason: "ambiguous-anchor" };
    return { ok: true, startLine: matched.startLine, endLine: matched.endLine };
  }
  if (request.endLine > totalLines) {
    return { ok: false, reason: "invalid-bounds" };
  }
  return { ok: true, startLine: request.startLine, endLine: request.endLine };
}

function findWindowMatches(fileLines: readonly string[], snippetLines: readonly string[], equal: (left: string, right: string) => boolean): SpanHit[] {
  const hits: SpanHit[] = [];
  const windowSize = snippetLines.length;
  for (let startIndex = 0; startIndex <= fileLines.length - windowSize; startIndex++) {
    let matchesAll = true;
    for (let offset = 0; offset < windowSize; offset++) {
      if (!equal(fileLines[startIndex + offset] ?? "", snippetLines[offset] ?? "")) {
        matchesAll = false;
        break;
      }
    }
    if (matchesAll) hits.push({ startLine: startIndex + 1, endLine: startIndex + windowSize });
  }
  return hits;
}

function hitDistance(hit: SpanHit, target: CodeAnchorTarget): number | null {
  const start = target.startLine ?? null;
  const end = target.endLine ?? null;
  if (start !== null && end !== null) {
    if (start === end && hit.endLine > hit.startLine) {
      return Math.min(Math.abs(hit.startLine - start), Math.abs(hit.endLine - end));
    }
    return Math.max(Math.abs(hit.startLine - start), Math.abs(hit.endLine - end));
  }
  if (start !== null) return Math.abs(hit.startLine - start);
  if (end !== null) return Math.abs(hit.endLine - end);
  return null;
}

function selectDisambiguatedHit(hits: readonly SpanHit[], target: CodeAnchorTarget, exact: boolean): CodeAnchorMatch {
  const hasLineHint = (target.startLine !== undefined && target.startLine !== null) || (target.endLine !== undefined && target.endLine !== null);
  if (!hasLineHint) {
    const [single] = hits;
    return hits.length === 1 && single ? { status: "matched", startLine: single.startLine, endLine: single.endLine, exact } : { status: "ambiguous" };
  }
  const limit = target.maxDriftLines ?? DEFAULT_MAX_DRIFT;
  const ranked = hits
    .map((hit) => ({ hit, distance: hitDistance(hit, target) ?? Infinity }))
    .filter((entry) => entry.distance <= limit)
    .sort((left, right) => left.distance - right.distance);
  const [first, second] = ranked;
  if (!first) return { status: "not-found" };
  if (second && (first.distance > 0 || second.distance === 0)) return { status: "ambiguous" };
  return { status: "matched", startLine: first.hit.startLine, endLine: first.hit.endLine, exact };
}

function lostLeadingIndentation(currentLines: readonly string[], proposedLines: readonly string[]): boolean {
  const nonEmptyCurrent = currentLines.filter((line) => line.trim().length > 0);
  const firstProposed = proposedLines.find((line) => line.trim().length > 0);
  if (nonEmptyCurrent.length === 0 || !firstProposed) return false;
  return nonEmptyCurrent.every((line) => /^(?:[\t ]{2,}|\t)/.test(line)) && !/^[\t ]/.test(firstProposed);
}

function linesIdentical(left: readonly string[], right: readonly string[]): boolean {
  return left.length === right.length && left.every((line, index) => line === right[index]);
}

function splitSourceLines(fileContent: string): string[] {
  const lines = fileContent.replace(/\r\n/g, "\n").split("\n");
  if (lines.length > 1 && lines.at(-1) === "") lines.pop();
  return lines;
}

function splitSnippetLines(snippet: string): string[] {
  const normalized = snippet.replace(/\r\n/g, "\n").replace(/\n$/, "");
  return normalized ? normalized.split("\n") : [];
}

function splitReplacementLines(replacement: string): string[] {
  if (replacement === "") return [];
  const normalized = replacement.replace(/\r\n/g, "\n");
  const trimmed = normalized.length > 1 && normalized.endsWith("\n") ? normalized.slice(0, -1) : normalized === "\n" ? "" : normalized;
  return trimmed.split("\n");
}
