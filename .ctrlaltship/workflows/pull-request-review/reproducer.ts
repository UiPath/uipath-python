// Reproduces the most important findings with a new test: an agent writes it in its own copy of the snapshot, then the
// workflow runs the test itself. The copy is evidence only and is never taken into the review's worktree.
import { commands, repository, type RepositorySnapshot, type Workspace, type WorkflowContext } from "@ctrlaltship/sdk";
import { questionInvestigator, reproducer } from "../../agents.js";
import { NO_UIPATH_INSTRUCTIONS, UIPATH_ENVIRONMENT, UIPATH_ENV, UIPATH_REPRODUCTION_INSTRUCTIONS, uipathUnavailableInstructions } from "../../reproduction.js";
import { PULL_REQUEST_REPRODUCER_INSTRUCTIONS } from "../../shared/review-instructions.js";
import { uipathReady } from "../../shared/uipath-ready.js";
import type { CombinedFinding, TrustedGuidanceFile } from "./model.js";
import { ReproducerOutputSchema, type FindingReproduction } from "./reproduction-model.js";
import { applyReproductions, judgeReproduction, readTestRun, selectForReproduction } from "./reproduction-judge.js";
import { readReproducerTest } from "./reproduction-operations.js";
import { describeReproductions } from "./reproduction-presentation.js";
import { postableTestCode } from "./reproduction-words.js";

const AT_ONCE = 3;
const TEST_RUN_SECONDS = 600;
const AGENT_BUDGET = { wallTimeSeconds: 900, idleSeconds: 300, toolCalls: 150, corrections: 1 } as const;

export async function reproduceFindings(
  ctx: WorkflowContext,
  snapshot: RepositorySnapshot,
  trustedGuidance: readonly TrustedGuidanceFile[],
  findings: readonly CombinedFinding[],
  uipath: boolean,
): Promise<CombinedFinding[]> {
  const chosen = selectForReproduction(findings);
  if (chosen.length === 0) return [...findings];
  const access = await uipathAccess(ctx, snapshot, uipath);
  const attempts = await ctx.each(
    "reproduce",
    chosen,
    {
      key: (finding) => finding.id,
      concurrency: AT_ONCE,
      maxItems: chosen.length,
      display: { title: "Reproduce findings", detail: "Show each important finding with a failing test." },
    },
    (ctx, finding) => reproduceOne(ctx, snapshot, trustedGuidance, finding, access),
  );
  const reproductions = new Map(chosen.map((finding, index) => [finding.id, attempts[index] as FindingReproduction]));
  const applied = applyReproductions(findings, reproductions);
  ctx.explain("reproduce", describeReproductions(chosen, reproductions));
  return applied;
}

interface UipathAccess {
  readonly uipath: boolean;
  readonly instructions: string;
}

/** A trusted pull request gets real UiPath runs only once UiPath accepts the runner's login. */
async function uipathAccess(ctx: WorkflowContext, snapshot: RepositorySnapshot, trusted: boolean): Promise<UipathAccess> {
  if (!trusted) return { uipath: false, instructions: NO_UIPATH_INSTRUCTIONS };
  const copy = await ctx.settle("uipath-copy", repository.copy({ snapshot, worktree: "uipath-ready" }), { hidden: true });
  const ready = copy.status === "failed" ? { ready: false as const, reason: copy.message } : await uipathReady(ctx, copy.value.workspace);
  return ready.ready
    ? { uipath: true, instructions: UIPATH_REPRODUCTION_INSTRUCTIONS }
    : { uipath: false, instructions: uipathUnavailableInstructions(ready.reason) };
}

async function reproduceOne(
  ctx: WorkflowContext,
  snapshot: RepositorySnapshot,
  trustedGuidance: readonly TrustedGuidanceFile[],
  finding: CombinedFinding,
  { uipath, instructions }: UipathAccess,
): Promise<FindingReproduction> {
  const copy = await ctx.settle("copy", repository.copy({ snapshot, worktree: `repro-${finding.id}`.slice(0, 40) }), { hidden: true });
  if (copy.status === "failed") return judgeReproduction(copy, null);
  const { workspace } = copy.value;
  const agent = await ctx.agent("reproducer", { profile: uipath ? reproducer : questionInvestigator, title: "Reproducer", asks: "deny" });
  const turn = await ctx.settle(
    "reproduce-finding",
    agent.run({
      workspace,
      instructions: { text: `${PULL_REQUEST_REPRODUCER_INSTRUCTIONS} ${instructions}` },
      evidence: {
        trustedGuidance,
        finding: {
          title: finding.title,
          file: finding.file,
          startLine: finding.startLine,
          line: finding.line,
          severity: finding.severity,
          category: finding.category,
          detail: finding.detail,
        },
      },
      output: ReproducerOutputSchema,
      budget: AGENT_BUDGET,
    }),
    { display: { title: "Reproducer", detail: finding.title.slice(0, 120) } },
  );
  if (turn.status === "failed" || turn.value.verdict === "could-not-run") return judgeReproduction(turn, null);
  const run = await ctx.settle("run-test", commands.run({ workspace, argv: turn.value.argv, timeoutSeconds: TEST_RUN_SECONDS, ...(uipath ? { environment: UIPATH_ENVIRONMENT, env: UIPATH_ENV } : {}) }), { hidden: true });
  const judged = judgeReproduction(turn, readTestRun(run));
  return judged.state === "reproduced" ? { ...judged, testCode: await readTestCode(ctx, workspace, judged.testFile) } : judged;
}

async function readTestCode(ctx: WorkflowContext, workspace: Workspace, testFile: string | null): Promise<string | null> {
  if (testFile === null) return null;
  const read = await ctx.settle("read-test", readReproducerTest({ workspace, path: testFile }), { hidden: true });
  if (read.status === "failed" || read.value.code === null) return null;
  return postableTestCode(read.value.code, read.value.length);
}
