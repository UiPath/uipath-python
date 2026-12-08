import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { UIPATH_ENV, UIPATH_ENVIRONMENT } from "../../reproduction.js";

const REPOSITORY = "UiPath/uipath-agents-python";

export const uipathSmoke = defineWorkflow({
  id: "uipath-smoke",
  display: { title: "UiPath smoke test", detail: "Runs the calculator example with uipath run in the uipath container environment." },
  inputs: z.object({ connection: z.string().default("github") }),
  needs: { connections: ["github"], environments: [UIPATH_ENVIRONMENT] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const checkout = repository.checkout({ repository: REPOSITORY, revision: { branch: "main" }, access: "write" });
    const { workspace } = await ctx.step("source", checkout);
    const run = (name: string, argv: string[], env: Record<string, string> = {}) =>
      ctx.settle(name, commands.run({ workspace, argv, environment: UIPATH_ENVIRONMENT, env, timeoutSeconds: 900 }));
    await run("open-sandbox", ["true"]);
    await ctx.approval("allow-uipath", {
      title: "Allow the uipath service in the Inbox, then continue",
      output: z.object({ action: z.literal("continue") }).meta({ title: "Continue" }),
    });
    const tokenShape = await run("token-shape", [
      "python3",
      "-c",
      "import os;t=os.environ.get('UIPATH_ACCESS_TOKEN','');print('set' if t else 'unset', 'dots', t.count('.'), 'len', len(t))",
    ]);
    const sync = await run("sync", ["uv", "sync", "--frozen"]);
    const agent = await run(
      "run-agent",
      ["uv", "run", "--directory", "examples/calculator", "uipath", "run", "agent.json", '{"a":5,"b":3,"operator":"+"}'],
      UIPATH_ENV,
    );
    return { tokenShape: tokenShape.status, sync: sync.status, agent: agent.status };
  },
});
