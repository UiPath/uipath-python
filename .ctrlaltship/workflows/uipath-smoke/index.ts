import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { LLM_CLIENT_FIX, UIPATH_ENVIRONMENT } from "../../reproduction.js";
import { UIPATH_ACCOUNT_CONNECTION } from "../../shared/uipath-account.js";
import { uipathSignIn } from "../../shared/uipath-sign-in.js";

const REPOSITORY = "UiPath/uipath-agents-python";
const EXAMPLE = "examples/calculator";
const RUN_AGENT =
  "import sys,json,uipath.llm_client as c;print('LLMCLIENT',getattr(c,'__version__','?'),c.__file__);sys.argv=['uipath','run','agent.json',json.dumps({'a':5,'b':3,'operator':'+'})];from uipath._cli import cli;cli()";

export const uipathSmoke = defineWorkflow({
  id: "uipath-smoke",
  display: { title: "UiPath smoke test", detail: "Runs the calculator example with uipath run in the uipath container environment." },
  inputs: z.object({ connection: z.string().default("github") }),
  needs: { connections: ["github", UIPATH_ACCOUNT_CONNECTION], connectionValues: [UIPATH_ACCOUNT_CONNECTION], environments: [UIPATH_ENVIRONMENT] },
  async run(ctx) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const checkout = repository.checkout({ repository: REPOSITORY, revision: { branch: "main" }, access: "write" });
    const { workspace } = await ctx.step("source", checkout);
    const signIn = await uipathSignIn(ctx, workspace, EXAMPLE);
    if (!signIn.signedIn) throw new Error(signIn.reason);
    const agent = await ctx.settle(
      "run-agent",
      commands.run({ workspace, argv: ["uv", "run", "--directory", EXAMPLE, "--with", LLM_CLIENT_FIX, "python", "-c", RUN_AGENT], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 900 }),
    );
    return { agent: agent.status };
  },
});
