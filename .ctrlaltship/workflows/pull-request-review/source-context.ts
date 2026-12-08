// Stage 1 of Pull request review: resolves the product's GitHub slug, reads pull request metadata, three-dot
// `mergeBaseCommit`, diff hunks, CI checks, and GraphQL review threads, reads trusted governance rules (`AGENTS.md`,
// `REVIEW.md`, `CLAUDE.md`, `REVIEWER.md`, `.gitattributes`) strictly from the pinned `base` commit, and checks out the
// full repository at `head` so every reviewer inspects complete codebase context.
import { repository, TASK_REPOSITORY, type StageDeclaration, type Workspace, type WorkflowContext } from "@ctrlaltship/sdk";
import {
  github,
  normalizeDiffPath,
  type GitHubPullRequest,
  type GitHubPullRequestFiles,
  type GitHubReviewThread,
  type GitHubReviewThreads,
  type PullRequestActivity,
} from "@ctrlaltship/sdk/github";
import { inStage } from "../../shared/declared-stage.js";
import { resolveGitHubRepositorySlug } from "../../shared/github-repository-slug.js";
import { describeSource } from "../../shared/source-presentation.js";
import { isTrustedGitHubAuthor } from "../../shared/trusted-github-author.js";
import type {
  ChangedFileSummary,
  CiCheckSummary,
  PriorInlineComment,
  PriorReviewContext,
  ResolvableReviewThread,
  ReviewShard,
  SkippedFileSummary,
  TrustedGuidanceFile,
} from "./model.js";
import { readBaseGuidance } from "./operations.js";
import { buildReviewShards, triageChangedFiles } from "./sharding.js";

const MAX_RECENT_THREADS = 20;
const MAX_OPEN_INLINE = 50;
const MAX_RESOLVED_THREADS = 20;
const MAX_CHECKS = 30;
const MAX_THREAD_BODY = 400;
const MAX_PRIOR_SUMMARY = 1200;

export interface ReviewSourceInput {
  readonly repository?: string;
  readonly pullRequest: number;
  readonly head?: string;
  readonly base?: string;
  readonly allowForkPullRequests?: boolean;
  readonly connection: string;
}

export type ReviewSourceOutcome =
  | {
      readonly status: "ready";
      readonly workspace: Workspace;
      readonly repositorySlug: string;
      readonly head: string;
      readonly base: string;
      readonly mergeBaseCommit: string;
      readonly pullRequest: GitHubPullRequest;
      readonly diffFiles: GitHubPullRequestFiles;
      readonly changedFiles: readonly ChangedFileSummary[];
      readonly skippedFiles: readonly SkippedFileSummary[];
      readonly filesTruncated: boolean;
      readonly shards: readonly ReviewShard[];
      readonly trustedGuidance: readonly TrustedGuidanceFile[];
      readonly checks: readonly CiCheckSummary[];
      readonly priorReview: PriorReviewContext | null;
    }
  | {
      readonly status: "skipped";
      readonly reason: "stale" | "fork";
      readonly pullRequest: GitHubPullRequest;
      readonly destination: string;
    };

export type ReviewSourceContext = Extract<ReviewSourceOutcome, { status: "ready" }>;

/** Read pull request context, trusted `base` guidance, and check out the full repository at `head` inside `stage`. */
export async function readPullRequestSource(ctx: WorkflowContext, stage: StageDeclaration, input: ReviewSourceInput): Promise<ReviewSourceOutcome> {
  return inStage(ctx, stage, async (ctx) => {
    const repositoryTarget = input.repository ?? TASK_REPOSITORY;
    const repositorySlug = await resolveGitHubRepositorySlug(ctx, input.repository);
    const target = { connection: input.connection, repository: repositorySlug, pullRequest: input.pullRequest };
    const pullRequest = await ctx.step("pull-request", github.readPullRequest(target), { hidden: true });
    const skipReason = skipReviewReason(pullRequest, input);
    if (skipReason) {
      return { status: "skipped", reason: skipReason, pullRequest, destination: `Pull request #${pullRequest.number}` };
    }

    const head = input.head ?? pullRequest.head.commit;
    const base = input.base ?? pullRequest.base.commit;
    const mergeBaseCommit = await resolveMergeBaseCommit(ctx, input.connection, repositorySlug, base, head);

    const diffFiles = await ctx.step("diff-files", github.readPullRequestFiles(target), { hidden: true });
    const activity = await ctx.step("activity", github.readPullRequestActivity(target), { hidden: true });
    const reviewThreadsOutcome = await ctx.settle("review-threads", github.readReviewThreads(target), { hidden: true });
    const reviewThreads = reviewThreadsOutcome.status === "succeeded" ? reviewThreadsOutcome.value : undefined;

    const changedPaths = diffFiles.files.map((file) => file.filename);
    const baseGuidance = await loadTrustedBaseGuidance(ctx, repositoryTarget, mergeBaseCommit, pullRequest.base.branch, changedPaths);

    const checkout = repository.checkout({
      repository: repositoryTarget,
      revision: input.head ? { commit: head } : { ref: `refs/pull/${pullRequest.number}/head` },
      ...(input.head ? {} : { expectedCommit: head }),
      access: "read-only",
    });
    const { workspace } = await ctx.step("source", checkout, {
      display: stage,
      explain: ({ workspace }) => describeSource(input.repository ?? repositorySlug, head, workspace),
    });

    const triaged = triageChangedFiles(diffFiles, baseGuidance.gitattributesText);
    return {
      status: "ready",
      workspace,
      repositorySlug,
      head,
      base,
      mergeBaseCommit,
      pullRequest,
      diffFiles,
      changedFiles: triaged.reviewableFiles,
      skippedFiles: triaged.skippedFiles,
      filesTruncated: triaged.truncated,
      shards: buildReviewShards(triaged.reviewableFiles),
      trustedGuidance: baseGuidance.files,
      checks: activity.checks.items.slice(0, MAX_CHECKS).map(({ name, status }) => ({ name, status })),
      priorReview: extractPriorReviewContext(activity, reviewThreads),
    };
  });
}

function skipReviewReason(pullRequest: GitHubPullRequest, input: ReviewSourceInput): "fork" | "stale" | null {
  const headRepo = pullRequest.head.repository;
  const isFork = !headRepo || headRepo.toLowerCase() !== pullRequest.base.repository.toLowerCase();
  if (isFork && !input.allowForkPullRequests) return "fork";
  if (input.head && pullRequest.head.commit !== input.head) return "stale";
  return null;
}

async function resolveMergeBaseCommit(ctx: WorkflowContext, connection: string, repositorySlug: string, base: string, head: string): Promise<string> {
  const compared = await ctx.settle("compare", github.compareCommits({ connection, repository: repositorySlug, base, head }), {
    hidden: true,
  });
  return compared.status === "succeeded" ? compared.value.mergeBaseCommit : base;
}

/** Check out the pinned `mergeBaseCommit` (falling back to `baseBranch` only when needed) so `base-guidance` reads exact base rules. */
async function loadTrustedBaseGuidance(
  ctx: WorkflowContext,
  repositoryInput: string,
  baseCommit: string,
  baseBranch: string,
  changedPaths: readonly string[],
): Promise<{ gitattributesText: string; files: readonly TrustedGuidanceFile[] }> {
  const pinnedCheckout = await ctx.settle(
    "base-source",
    repository.checkout({ repository: repositoryInput, revision: { commit: baseCommit }, access: "read-only" }),
    { hidden: true },
  );
  const workspace = pinnedCheckout.status === "succeeded" ? pinnedCheckout.value.workspace : await fallbackBranchWorkspace(ctx, repositoryInput, baseBranch);
  if (!workspace) return { gitattributesText: "", files: [] };
  return ctx.step("base-guidance", readBaseGuidance({ workspace, changedPaths: [...changedPaths] }), { hidden: true });
}

async function fallbackBranchWorkspace(ctx: WorkflowContext, repositoryInput: string, baseBranch: string): Promise<Workspace | null> {
  const branchCheckout = await ctx.settle(
    "base-branch-source",
    repository.checkout({ repository: repositoryInput, revision: { branch: baseBranch }, access: "read-only" }),
    { hidden: true },
  );
  return branchCheckout.status === "succeeded" ? branchCheckout.value.workspace : null;
}

/**
 * Extract bounded prior review provenance and thread resolution state from trusted repository participants (`owner`,
 * `member`, `collaborator`, or an installed GitHub App) so untrusted outsiders cannot spoof marks or suppress findings.
 */
export function extractPriorReviewContext(activity: PullRequestActivity, reviewThreads?: GitHubReviewThreads): PriorReviewContext | null {
  const trustedReviews = activity.reviews.items.filter((entry) => isTrustedGitHubAuthor(entry.association, entry.app));
  const lastMarkedReview = [...trustedReviews].reverse().find((review) => review.mark !== null);
  const trustedLineComments = activity.reviewComments.items.filter((entry) => isTrustedGitHubAuthor(entry.association, entry.app));
  const trustedConversation = activity.comments.items.filter((entry) => isTrustedGitHubAuthor(entry.association, entry.app));

  const threadState =
    reviewThreads?.supported && (reviewThreads.threads.length > 0 || trustedLineComments.length === 0)
      ? classifyGraphqlThreads(reviewThreads.threads)
      : classifyRestLineComments(trustedLineComments);

  const recentThreads = [...trustedLineComments, ...trustedConversation]
    .sort((left, right) => left.createdAt.localeCompare(right.createdAt))
    .slice(-MAX_RECENT_THREADS)
    .map((comment) => ({
      author: comment.author,
      path: comment.path,
      line: comment.line,
      body: comment.body.slice(0, MAX_THREAD_BODY),
    }));

  const hasGraphqlThreadContext =
    threadState.openOwnInlineComments.length > 0 || threadState.resolvedThreads.length > 0 || threadState.resolvableOwnThreads.length > 0;
  if (!lastMarkedReview && recentThreads.length === 0 && !hasGraphqlThreadContext) return null;
  return {
    previousReviewedCommit: lastMarkedReview?.commit ?? null,
    previousFindings: lastMarkedReview?.mark?.findings ?? null,
    previousSummary: lastMarkedReview ? lastMarkedReview.body.slice(0, MAX_PRIOR_SUMMARY) : null,
    openOwnInlineComments: threadState.openOwnInlineComments,
    resolvedThreads: threadState.resolvedThreads,
    resolvableOwnThreads: threadState.resolvableOwnThreads,
    recentThreads,
  };
}

function classifyGraphqlThreads(threads: readonly GitHubReviewThread[]): {
  openOwnInlineComments: PriorInlineComment[];
  resolvedThreads: { path: string; line: number | null; body: string }[];
  resolvableOwnThreads: ResolvableReviewThread[];
} {
  const openOwnInlineComments: PriorInlineComment[] = [];
  const resolvedThreads: { path: string; line: number | null; body: string }[] = [];
  const resolvableOwnThreads: ResolvableReviewThread[] = [];

  for (const thread of threads) {
    const root = thread.comments[0];
    if (!root || !isTrustedGitHubAuthor(root.association, root.app)) continue;
    const isMarkedThread = root.mark !== null;
    const hasHumanReply = thread.commentsTruncated || thread.comments.slice(1).some((reply) => reply.app === null && reply.mark === null);

    if (thread.isResolved) {
      resolvedThreads.push({ path: thread.path, line: thread.line, body: root.body.slice(0, MAX_THREAD_BODY) });
      continue;
    }
    if (!isMarkedThread) continue;
    if (!thread.isOutdated && thread.line !== null) {
      openOwnInlineComments.push({
        path: thread.path,
        line: thread.line,
        side: thread.side,
        body: root.body.slice(0, MAX_THREAD_BODY),
      });
    }
    resolvableOwnThreads.push({
      threadId: thread.id,
      path: thread.path,
      line: thread.line,
      side: thread.side,
      isOutdated: thread.isOutdated,
      body: root.body.slice(0, MAX_THREAD_BODY),
      hasHumanReply,
    });
  }

  return {
    openOwnInlineComments: openOwnInlineComments.slice(-MAX_OPEN_INLINE),
    resolvedThreads: resolvedThreads.slice(-MAX_RESOLVED_THREADS),
    resolvableOwnThreads: resolvableOwnThreads.slice(-MAX_OPEN_INLINE),
  };
}

function classifyRestLineComments(trustedLineComments: PullRequestActivity["reviewComments"]["items"]) {
  const openOwnInlineComments: PriorInlineComment[] = trustedLineComments
    .filter((comment) => comment.mark !== null && comment.path !== null && comment.line !== null)
    .slice(-MAX_OPEN_INLINE)
    .map((comment) => ({
      path: normalizeDiffPath(comment.path ?? ""),
      line: comment.line ?? 1,
      side: "RIGHT" as const,
      body: comment.body.slice(0, MAX_THREAD_BODY),
    }));
  return { openOwnInlineComments, resolvedThreads: [], resolvableOwnThreads: [] };
}
