import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { UIPATH_ENV, UIPATH_ENVIRONMENT } from "../../reproduction.js";

const REPOSITORY = "UiPath/uipath-agents-python";
const LLM_CLIENT_FIX = "uipath-llm-client @ git+https://github.com/UiPath/uipath-llm-client-python@5bf6228243b1cd8428ec75eb67162310ef6d3a1d";
const RUN_AGENT =
  "import sys,json,uipath.llm_client as c;print('LLMCLIENT',getattr(c,'__version__','?'),c.__file__);sys.argv=['uipath','run','agent.json',json.dumps({'a':5,'b':3,'operator':'+'})];from uipath._cli import cli;cli()";

export const uipathSmoke = defineWorkflow({
  id: "uipath-smoke",
  display: { title: "UiPath smoke test", detail: "Runs the calculator example with uipath run in the uipath container environment." },
  inputs: z.object({ connection: z.string().default("github"), askFirst: z.boolean().default(false) }),
  needs: { connections: ["github"], environments: [UIPATH_ENVIRONMENT] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const checkout = repository.checkout({ repository: REPOSITORY, revision: { branch: "main" }, access: "write" });
    const { workspace } = await ctx.step("source", checkout);
    const run = (name: string, argv: string[], env: Record<string, string> = {}) =>
      ctx.settle(name, commands.run({ workspace, argv, environment: UIPATH_ENVIRONMENT, env, timeoutSeconds: 900 }));
    if (input.askFirst) {
      await run("open-sandbox", ["true"]);
      await ctx.approval("allow-uipath", {
        title: "Allow the uipath service in the Inbox, then continue",
        output: z.object({ action: z.literal("continue") }).meta({ title: "Continue" }),
      });
    }
    const sync = await run("sync", ["uv", "sync", "--frozen"]);
    const agent = await run(
      "run-agent",
      ["uv", "run", "--directory", "examples/calculator", "--with", LLM_CLIENT_FIX, "python", "-c", RUN_AGENT],
      UIPATH_ENV,
    );
    return { sync: sync.status, agent: agent.status };
  },
});
