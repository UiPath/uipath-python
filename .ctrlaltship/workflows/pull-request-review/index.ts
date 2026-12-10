import { z } from "zod";
import {
  defineWorkflow,
  equals,
  input,
  repository,
  RepositorySnapshotSchema,
  TASK_REPOSITORY,
  when,
  WorkflowResourceNameSchema,
  type RepositorySnapshot,
  type StageDeclaration,
  type WorkflowContext,
  type WorkflowStepDetails,
} from "@ctrlaltship/sdk";
import { github, type GitHubReviewResult } from "@ctrlaltship/sdk/github";
import { investigator, questionInvestigator, reproducer, reviewers, securityReviewer } from "../../agents.js";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";
import { inStage } from "../../shared/declared-stage.js";
import { participantTitle } from "../../shared/participant-title.js";
import { PULL_REQUEST_REVIEW_INSTRUCTIONS } from "../../shared/review-instructions.js";
import { collectRawSuggestionCandidates, deduplicateFindings } from "./deduplicate.js";
import { ReviewSchema, VerdictPolicySchema, type CombinedFinding, type TitledReview } from "./model.js";
import { verifySuggestions } from "./operations.js";
import { reproduceFindings } from "./reproducer.js";
import { readPullRequestAuthorAssociation } from "./reproduction-operations.js";
import { mayUseUipath } from "../../shared/reproduction-trust.js";
import { UIPATH_ACCOUNT_CONNECTION } from "../../shared/uipath-account.js";
import { postedReview, selectThreadsToAutoResolve, type BuiltPostedReview } from "./posted-review.js";
import { describePublishedReview, describeReviewSnapshot, presentReviews } from "./presentation.js";
import { buildReviewAssignments, collapseShardedReviews, type ReviewerSpecialist, type ReviewPassAssignment } from "./sharding.js";
import { readPullRequestSource, type ReviewSourceContext } from "./source-context.js";
import { verifyCombinedFindings } from "./verifier.js";

const CommitSha = RepositorySnapshotSchema.shape.commit;

const Input = z.object({
  repository: z
    .string()
    .trim()
    .min(1)
    .max(2048)
    .optional()
    .meta({ title: "Repository", description: "The product or GitHub repository to review. Defaults to the task's product." }),
  pullRequest: z.number().int().positive().meta({ title: "Pull request", description: "The pull request number to review." }),
  head: CommitSha.optional().meta({ title: "Head commit", description: "Expected head SHA; when unset, read from the pull request." }),
  base: CommitSha.optional().meta({ title: "Base commit", description: "Base SHA; when unset, read from the pull request." }),
  verdictPolicy: VerdictPolicySchema.default("comment"),
  includeSecurityReviewer: z
    .boolean()
    .default(false)
    .meta({ title: "Include security reviewer", description: "Run a dedicated security reviewer alongside architecture and correctness." }),
  reproduce: z.boolean().default(false).meta({
    title: "Reproduce findings with tests",
    description: "Have an agent write a failing test for each of the first five blocking or important findings, and run it.",
  }),
  publish: z
    .boolean()
    .default(true)
    .meta({ title: "Publish the review", description: "Post the review to the pull request. When off, build the review and the report and post nothing." }),
  upsertStickySummary: z
    .boolean()
    .default(false)
    .meta({ title: "Maintain a sticky summary comment", description: "Also keep a single updatable summary comment in the pull request conversation." }),
  allowForkPullRequests: z
    .boolean()
    .default(false)
    .meta({ title: "Allow fork pull requests", description: "Allow reviewing pull requests opened from external repository forks." }),
  connection: WorkflowResourceNameSchema.default("github"),
});

const stages = {
  source: {
    id: "source",
    title: "Read the pull request",
    detail: "Read the pull request context, trusted base guidance, and check out the full repository at head.",
  },
  snapshot: { id: "snapshot", title: "Retain the review revision", detail: "All reviewers inspect the same immutable full-repository snapshot." },
  reviewers: {
    id: "reviewers",
    title: "Reviewers",
    detail: "Run independent specialist reviews concurrently on the retained full-repository snapshot, relocate anchors, and verify findings.",
  },
  publish: {
    id: "publish",
    title: "Post the combined review",
    detail: "Verify the pull-request revision before posting inline comments, verdict, and thread updates.",
  },
} satisfies Record<string, StageDeclaration>;

export const reviewPullRequest = defineWorkflow({
  id: "review-pull-request",
  display: {
    title: "Review a pull request",
    detail: "Independent specialists inspect the full repository at the pull request's head, verify findings, and post deduplicated inline comments.",
  },
  inputs: Input,
  showOnForm: ["verdictPolicy", "includeSecurityReviewer"],
  needs: {
    connections: [input("connection"), when(equals(input("reproduce"), true), UIPATH_ACCOUNT_CONNECTION)],
    connectionValues: [when(equals(input("reproduce"), true), UIPATH_ACCOUNT_CONNECTION)],
    agents: [
      investigator,
      ...reviewers.map((reviewer) => reviewer.profile),
      when(equals(input("includeSecurityReviewer"), true), securityReviewer),
      when(equals(input("reproduce"), true), reproducer),
      when(equals(input("reproduce"), true), questionInvestigator),
    ],
    environments: [when(equals(input("reproduce"), true), UIPATH_ENVIRONMENT)],
  },
  stages: Object.values(stages),
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const sourceOutcome = await readPullRequestSource(ctx, stages.source, input);
    if (sourceOutcome.status === "skipped") {
      const outcome = sourceOutcome.reason === "fork" ? "Not reviewed: pull request comes from an external fork" : "Not posted: the pull request changed";
      const link = sourceOutcome.pullRequest.url.startsWith("https:") ? { link: sourceOutcome.pullRequest.url } : {};
      return { status: "stale" as const, destination: sourceOutcome.destination, outcome, ...link };
    }

    const source = sourceOutcome;
    const { snapshot } = await inStage(ctx, stages.snapshot, (ctx) =>
      ctx.step("snapshot", repository.snapshot({ workspace: source.workspace }), { display: stages.snapshot, explain: describeReviewSnapshot }),
    );
    const team = configuredReviewers(input.includeSecurityReviewer);
    const reviewed = await runReviewersStage(ctx, snapshot, source, team);
    const { titled, completeCoverage } = reviewed;
    const uipath = input.reproduce && (await mayReproduceWithUipath(ctx, input.connection, source));
    const verifiedFindings = input.reproduce
      ? await reproduceFindings(ctx, snapshot, source.trustedGuidance, reviewed.verifiedFindings, uipath)
      : reviewed.verifiedFindings;
    const summary = postedReview(snapshot.commit, titled, {
      baseCommit: source.mergeBaseCommit,
      deduplicated: verifiedFindings,
      openInlineComments: source.priorReview?.openOwnInlineComments,
      diffFiles: source.diffFiles,
      repositorySlug: source.repositorySlug,
      verdictPolicy: input.verdictPolicy,
      completeCoverage,
    });
    ctx.explain("reviewers", describeReviewers(titled, summary.placedFindings, source.head));
    const link = source.pullRequest.url.startsWith("https:") ? { link: source.pullRequest.url } : {};
    if (!input.publish) {
      ctx.report("review-report", presentReviews({ reviews: titled, revision: source.head, combined: summary.placedFindings, publishOff: true }), {
        sources: ["snapshot", "reviewers"],
      });
      return { status: "not-posted" as const, destination: `Pull request #${input.pullRequest}`, outcome: "Not posted: publish is off", ...link };
    }
    const { published, followUpNotes } = await publishCombinedReview(
      ctx,
      { connection: input.connection, pullRequest: input.pullRequest, upsertStickySummary: input.upsertStickySummary, completeCoverage },
      source,
      summary,
    );
    ctx.report(
      "review-report",
      presentReviews({ reviews: titled, revision: source.head, combined: summary.placedFindings, publication: published, followUpNotes }),
      { sources: ["snapshot", "reviewers", "publish"] },
    );
    const outcome = published.status === "published" ? `Review posted on pull request ${input.pullRequest}` : "Not posted: the pull request changed";
    return { ...published, outcome, ...link };
  },
});

async function runReviewersStage(ctx: WorkflowContext, snapshot: RepositorySnapshot, source: ReviewSourceContext, team: readonly ReviewerSpecialist[]) {
  return inStage(ctx, stages.reviewers, async (ctx) => {
    const onlyNonSourceChanged = source.changedFiles.length === 0 && source.skippedFiles.length > 0 && !source.filesTruncated;
    if (onlyNonSourceChanged) {
      const skippedSummary = `Reviewed the requested diff. Only ${source.skippedFiles.length} non-source files (such as lockfiles, snapshots, or generated artefacts) changed; nothing to fix.`;
      const skippedReviews: TitledReview[] = team.map((reviewer) => ({
        focus: reviewer.id,
        shardId: "all",
        title: participantTitle(reviewer.id, "reviewer"),
        outcome: { status: "succeeded", value: { findings: [], summary: skippedSummary } },
      }));
      return { titled: skippedReviews, verifiedFindings: [] as CombinedFinding[], completeCoverage: true };
    }

    const assignments = buildReviewAssignments(team, source.shards);
    const rawPasses = await ctx.each("reviewers", assignments, { key: (item) => item.key, concurrency: 4, maxItems: 16 }, (ctx, assignment) =>
      reviewOnce(ctx, snapshot, source, assignment),
    );
    const passes = collapseShardedReviews(team, rawPasses);
    if (passes.length > 0 && passes.every((pass) => pass.outcome.status === "failed")) {
      throw new Error("None of the configured reviewers completed a review.");
    }
    const completeCoverage = rawPasses.length > 0 && rawPasses.every((pass) => pass.outcome.status === "succeeded") && !source.filesTruncated;
    const candidates = collectRawSuggestionCandidates(rawPasses);
    const anchorCheck =
      candidates.length > 0
        ? await ctx.step("verify-suggestions", verifySuggestions({ workspace: source.workspace, candidates }), { hidden: true })
        : { verifiedIds: [], relocatedSpans: {} };
    const deduplicated = deduplicateFindings(rawPasses, new Set(anchorCheck.verifiedIds), anchorCheck.relocatedSpans);
    const verifiedFindings = await verifyCombinedFindings(ctx, snapshot, source.trustedGuidance, deduplicated);
    return { titled: passes, verifiedFindings, completeCoverage };
  });
}

async function publishCombinedReview(
  ctx: WorkflowContext,
  target: { readonly connection: string; readonly pullRequest: number; readonly upsertStickySummary: boolean; readonly completeCoverage: boolean },
  source: ReviewSourceContext,
  summary: BuiltPostedReview,
): Promise<{ published: GitHubReviewResult; followUpNotes: string[] }> {
  return inStage(ctx, stages.publish, async (ctx) => {
    const publication = github.publishReview({
      connection: target.connection,
      repository: source.repositorySlug,
      pullRequest: target.pullRequest,
      expectedHeadSha: source.head,
      body: summary.body,
      findings: summary.findings,
      event: summary.event,
      comments: summary.comments,
    });
    const published = await ctx.step("publish", publication, { display: stages.publish });
    const followUpNotes = published.status === "published" ? await settleFollowUpMutations(ctx, target, source, summary) : [];
    ctx.explain("publish", describePublishedReview(published, summary.placedFindings.length, followUpNotes));
    return { published, followUpNotes };
  });
}

async function settleFollowUpMutations(
  ctx: WorkflowContext,
  target: { readonly connection: string; readonly pullRequest: number; readonly upsertStickySummary: boolean; readonly completeCoverage: boolean },
  source: ReviewSourceContext,
  summary: BuiltPostedReview,
): Promise<string[]> {
  const notes: string[] = [];
  const toResolve = target.completeCoverage ? selectThreadsToAutoResolve(source.priorReview?.resolvableOwnThreads ?? [], summary.placedFindings) : [];
  if (toResolve.length > 0) {
    const outcomes = await ctx.each("resolve-threads", toResolve, { key: (threadId) => threadId, concurrency: 4, maxItems: 20 }, (ctx, threadId) =>
      ctx.settle("resolve-thread", github.resolveReviewThread({ connection: target.connection, repository: source.repositorySlug, threadId }), {
        hidden: true,
      }),
    );
    const failedCount = outcomes.filter((item) => item.status === "failed").length;
    if (failedCount > 0) notes.push(`Could not auto-resolve ${failedCount} fixed review thread${failedCount === 1 ? "" : "s"}.`);
  }
  if (target.upsertStickySummary) {
    const sticky = await ctx.settle(
      "sticky-summary",
      github.upsertComment({
        connection: target.connection,
        repository: source.repositorySlug,
        pullRequest: target.pullRequest,
        tag: "pr-review",
        body: summary.body,
        findings: summary.findings,
      }),
      { hidden: true },
    );
    if (sticky.status === "failed") notes.push("Could not update the sticky conversation summary comment.");
  }
  return notes;
}

function configuredReviewers(includeSecurityReviewer: boolean): ReviewerSpecialist[] {
  return includeSecurityReviewer ? [...reviewers, { id: "security", profile: securityReviewer }] : [...reviewers];
}

async function reviewOnce(
  ctx: WorkflowContext,
  snapshot: RepositorySnapshot,
  source: ReviewSourceContext,
  assignment: ReviewPassAssignment,
): Promise<TitledReview> {
  const baseTitle = participantTitle(assignment.focus, "reviewer");
  const title = assignment.shardCount > 1 ? `${baseTitle} (${assignment.shard.label})` : baseTitle;
  const reviewer = await ctx.agent("reviewer", { profile: assignment.profile, title, asks: "deny" });
  const review = reviewer.run({
    snapshot,
    instructions: { text: PULL_REQUEST_REVIEW_INSTRUCTIONS },
    evidence: {
      focus: assignment.focus,
      base: source.base,
      mergeBaseCommit: source.mergeBaseCommit,
      head: source.head,
      pullRequest: {
        number: source.pullRequest.number,
        title: source.pullRequest.title.slice(0, 500),
        body: source.pullRequest.body.slice(0, 4000),
        draft: source.pullRequest.draft,
      },
      trustedGuidance: source.trustedGuidance,
      reviewableFiles: assignment.shard.files,
      skippedFiles: source.skippedFiles,
      filesTruncated: source.filesTruncated,
      checks: source.checks,
      ...(source.priorReview ? { priorReview: source.priorReview } : {}),
    },
    output: ReviewSchema,
    budget: { wallTimeSeconds: 900 },
  });
  const outcome = await ctx.settle("review", review, {
    display: { title, detail: "Independently review the retained full-repository snapshot." },
    explain: (settled) => ({
      outcome: settled.status === "succeeded" ? "Review completed" : "Review unavailable",
      sections: presentReviews({ reviews: [{ focus: assignment.focus, shardId: assignment.shard.id, title, outcome: settled }], revision: source.head })
        .sections,
    }),
  });
  return { focus: assignment.focus, shardId: assignment.shard.id, title, outcome };
}

function describeReviewers(reviews: readonly TitledReview[], combined: readonly CombinedFinding[], revision: string): WorkflowStepDetails {
  return {
    outcome: "Independent reviews combined",
    transition: { label: "reviews ready to post", tone: "on" },
    sections: presentReviews({ reviews, revision, combined }).sections,
  };
}

async function mayReproduceWithUipath(ctx: WorkflowContext, connection: string, source: ReviewSourceContext): Promise<boolean> {
  const read = await ctx.settle(
    "author-association",
    readPullRequestAuthorAssociation({ connection, repository: source.repositorySlug, pullRequest: source.pullRequest.number }),
    { hidden: true },
  );
  if (read.status === "failed") return false;
  return mayUseUipath({
    baseRepository: source.pullRequest.base.repository,
    headRepository: source.pullRequest.head.repository,
    authorAssociation: read.value.association,
  });
}
