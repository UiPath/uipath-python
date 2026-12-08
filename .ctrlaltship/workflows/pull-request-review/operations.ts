// Worktree-backed operations for Pull request review:
// 1. `readBaseGuidance` reads `.gitattributes` and governance rules (`AGENTS.md`, `AGENTS.override.md`, `REVIEW.md`,
//    `CLAUDE.md`, `REVIEWER.md`) while the worktree stands at the pinned `base` commit so unmerged PR changes cannot
//    tamper with review standards.
// 2. `verifySuggestions` uses the source anchors in source-anchors.ts while the worktree stands at `head` to snap slightly drifted
//    `currentCode` line numbers to the true lines and validate proposed `suggestion` replacement blocks.
import { z } from "zod";
import { defineOperation, WorkspaceSchema, type OperationContext, type Workspace } from "@ctrlaltship/sdk";
import { normalizeRepositoryPath } from "@ctrlaltship/sdk/source-files";
import { locateCodeSnippet, renderCodeFence, validateCodeReplacement } from "./source-anchors.js";

export const MAX_SUGGESTION_CANDIDATES = 120;
const MAX_GUIDANCE_FILES = 8;
const MAX_GUIDANCE_FILE_CHARS = 12_000;
const MAX_TOTAL_GUIDANCE_CHARS = 32_000;
const MAX_GITATTRIBUTES_CHARS = 16_000;
const MAX_ANCESTOR_DEPTH = 8;

const ROOT_GUIDANCE_FILES = [
  "AGENTS.md",
  "AGENTS.override.md",
  "REVIEW.md",
  "CLAUDE.md",
  ".claude/CLAUDE.md",
  "REVIEWER.md",
  ".github/copilot-instructions.md",
] as const;
const SCOPED_GUIDANCE_NAMES = ["AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "REVIEWER.md"] as const;

const RelocatedSpanSchema = z.object({
  startLine: z.number().int().positive(),
  line: z.number().int().positive(),
});
export type RelocatedSpan = z.infer<typeof RelocatedSpanSchema>;

const SuggestionCandidateSchema = z.object({
  id: z.string().min(1).max(80),
  file: z.string().min(1).max(300),
  startLine: z.number().int().positive(),
  line: z.number().int().positive(),
  currentCode: z.string().max(4000).nullable().default(null),
  suggestion: z.string().max(4000).nullable().default(null),
});
export type SuggestionCandidate = z.input<typeof SuggestionCandidateSchema>;

const GuidanceFileSchema = z.object({
  path: z.string().min(1).max(400),
  content: z.string().max(MAX_GUIDANCE_FILE_CHARS),
});

export const readBaseGuidance = defineOperation({
  id: "pull-request-review.readBaseGuidance",
  input: z.object({
    workspace: WorkspaceSchema,
    changedPaths: z.array(z.string().max(4096)).max(300),
  }),
  output: z.object({
    gitattributesText: z.string().max(MAX_GITATTRIBUTES_CHARS),
    files: z.array(GuidanceFileSchema).max(MAX_GUIDANCE_FILES),
  }),
  recovery: "repeatable",
  async execute(context, input) {
    const rawAttributes = await readOptionalWorktreeFile(context, input.workspace, ".gitattributes");
    const gitattributesText = (rawAttributes ?? "").slice(0, MAX_GITATTRIBUTES_CHARS);
    const candidatePaths = collectGuidanceCandidatePaths(input.changedPaths);
    const files: z.infer<typeof GuidanceFileSchema>[] = [];
    let totalChars = 0;

    for (const candidatePath of candidatePaths) {
      if (files.length >= MAX_GUIDANCE_FILES || totalChars >= MAX_TOTAL_GUIDANCE_CHARS) break;
      const content = await readOptionalWorktreeFile(context, input.workspace, candidatePath);
      if (!content?.trim() || content.includes("\0")) continue;
      const remaining = Math.min(MAX_GUIDANCE_FILE_CHARS, MAX_TOTAL_GUIDANCE_CHARS - totalChars);
      if (remaining <= 0) break;
      const sliced = content.slice(0, remaining);
      files.push({ path: candidatePath, content: sliced });
      totalChars += sliced.length;
    }
    return { gitattributesText, files };
  },
});

export const verifySuggestions = defineOperation({
  id: "pull-request-review.verifySuggestions",
  input: z.object({
    workspace: WorkspaceSchema,
    candidates: z.array(SuggestionCandidateSchema).max(MAX_SUGGESTION_CANDIDATES),
  }),
  output: z.object({
    verifiedIds: z.array(z.string().min(1).max(80)).max(MAX_SUGGESTION_CANDIDATES),
    relocatedSpans: z.record(z.string(), RelocatedSpanSchema),
  }),
  recovery: "repeatable",
  async execute(context, input) {
    const fileCache = new Map<string, string | null>();
    const readCached = async (rawPath: string): Promise<string | null> => {
      const normalized = normalizeRepositoryPath(rawPath);
      if (!normalized) return null;
      if (fileCache.has(normalized)) return fileCache.get(normalized) ?? null;
      const text = await readOptionalWorktreeFile(context, input.workspace, normalized);
      fileCache.set(normalized, text);
      return text;
    };

    const verifiedIds: string[] = [];
    const relocatedSpans: Record<string, RelocatedSpan> = {};
    for (const candidate of input.candidates) {
      const content = await readCached(candidate.file);
      if (content === null) continue;
      const evaluated = evaluateCandidateAgainstContent(content, candidate);
      if (evaluated.relocated) relocatedSpans[candidate.id] = evaluated.relocated;
      if (evaluated.suggestionVerified) verifiedIds.push(candidate.id);
    }
    return { verifiedIds, relocatedSpans };
  },
});

/** Pure evaluation of a candidate's `currentCode` anchor and optional `suggestion` against `fileContent`. */
export function evaluateCandidateAgainstContent(
  fileContent: string,
  candidate: SuggestionCandidate,
): { suggestionVerified: boolean; relocated: RelocatedSpan | null } {
  const currentCode = candidate.currentCode ?? null;
  const suggestion = candidate.suggestion ?? null;

  if (suggestion !== null) {
    const checked = validateCodeReplacement(fileContent, {
      currentCode,
      replacement: suggestion,
      startLine: candidate.startLine,
      endLine: candidate.line,
    });
    if (checked.valid) {
      return {
        suggestionVerified: true,
        relocated: { startLine: checked.startLine, line: checked.endLine },
      };
    }
  }

  if (currentCode !== null && currentCode.trim().length > 0) {
    const located = locateCodeSnippet(fileContent, {
      snippet: currentCode,
      startLine: candidate.startLine,
      endLine: candidate.line,
    });
    if (located.status === "matched") {
      return {
        suggestionVerified: false,
        relocated: { startLine: located.startLine, line: located.endLine },
      };
    }
  }
  return { suggestionVerified: false, relocated: null };
}

/** Pure check of one suggestion candidate against the exact UTF-8 text of its target file at `head`. */
export function verifySuggestionAgainstContent(fileContent: string, candidate: SuggestionCandidate & { readonly suggestion: string }): boolean {
  return evaluateCandidateAgainstContent(fileContent, candidate).suggestionVerified;
}

/** Render `suggestion` inside a backtick fence with `renderCodeFence`. */
export function formatFencedSuggestion(info: string, suggestion: string): string {
  return renderCodeFence(info, suggestion);
}

function collectGuidanceCandidatePaths(changedPaths: readonly string[]): string[] {
  const seen = new Set<string>(ROOT_GUIDANCE_FILES);
  const ancestorDirs = new Set<string>();
  for (const rawPath of changedPaths) {
    const parts = normalizeRepositoryPath(rawPath).split("/").slice(0, -1);
    for (let depth = 1; depth <= Math.min(MAX_ANCESTOR_DEPTH, parts.length); depth++) {
      ancestorDirs.add(parts.slice(0, depth).join("/"));
    }
  }
  for (const dir of [...ancestorDirs].sort((left, right) => left.length - right.length || left.localeCompare(right))) {
    for (const name of SCOPED_GUIDANCE_NAMES) {
      seen.add(`${dir}/${name}`);
    }
  }
  return [...seen];
}

async function readOptionalWorktreeFile(context: OperationContext, workspace: Workspace, path: string): Promise<string | null> {
  context.signal.throwIfAborted();
  try {
    return await context.readWorktreeFile({ workspace, path });
  } catch (error) {
    context.signal.throwIfAborted();
    if (error instanceof Error && error.name === "AbortError") throw error;
    return null;
  }
}
