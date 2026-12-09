import { commands, type Workspace, type WorkflowContext } from "@ctrlaltship/sdk";
import { UIPATH_ENV, UIPATH_ENVIRONMENT } from "../reproduction.js";
import { notAllowedReason, readUipathCheck, uipathCheckArgv } from "./uipath-check.js";

const CHECK_URL = `${UIPATH_ENV.UIPATH_URL}/agenthub_/llm/api/discovery`;
const WAIT_MS = 30_000;
const DEADLINE_MINUTES = 30;
const MOST_OTHERS = 3;

export const UIPATH_READY_STAGE = {
  id: "uipath-ready",
  title: "UiPath ready",
  detail: "Check that UiPath accepts the runner's login. Allow uipath in the Inbox when it asks.",
};

export type UipathReadiness = { readonly ready: true } | { readonly ready: false; readonly reason: string };

/** Checks UiPath from the uipath environment until it accepts the runner's login, the check stops, or the deadline. */
export function uipathReady(ctx: WorkflowContext, workspace: Workspace): Promise<UipathReadiness> {
  return ctx.stage(UIPATH_READY_STAGE.id, { ...UIPATH_READY_STAGE, group: true }, async (ctx) => {
    const deadline = (await ctx.now()) + DEADLINE_MINUTES * 60_000;
    let others = 0;
    for (let attempt = 1; ; attempt += 1) {
      const run = await ctx.settle(
        `check-${attempt}`,
        commands.run({ workspace, argv: uipathCheckArgv(CHECK_URL), environment: UIPATH_ENVIRONMENT, env: UIPATH_ENV, timeoutSeconds: 120 }),
        { display: { title: "Check UiPath login", detail: `Check ${attempt}` } },
      );
      const check = run.status === "failed" ? { kind: "other" as const, reason: run.message } : readUipathCheck(run.value.output);
      if (check.kind === "ready") return { ready: true as const };
      if (check.kind === "stop") return { ready: false as const, reason: check.reason };
      if (check.kind === "other") {
        others += 1;
        if (others >= MOST_OTHERS) return { ready: false as const, reason: check.reason };
      } else others = 0;
      const next = (await ctx.now()) + WAIT_MS;
      if (next > deadline) return { ready: false as const, reason: check.kind === "other" ? check.reason : notAllowedReason(DEADLINE_MINUTES) };
      await ctx.sleep(`wait-${attempt}`, next);
    }
  });
}
