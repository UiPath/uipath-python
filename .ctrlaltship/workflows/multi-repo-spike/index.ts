import { z } from "zod";
import { CommandResultSchema, commands, defineWorkflow, repository, TASK_REPOSITORY, type Settled } from "@ctrlaltship/sdk";
import { reproducer } from "../../agents.js";
import { LLM_CLIENT_FIX, UIPATH_ENVIRONMENT, UIPATH_REPRODUCTION_INSTRUCTIONS } from "../../reproduction.js";
import { UIPATH_ACCOUNT_CONNECTION } from "../../shared/uipath-account.js";
import { uipathSignIn } from "../../shared/uipath-sign-in.js";

const AGENTS_REPOSITORY = "UiPath/uipath-agents-python";
const LANGCHAIN_REPOSITORY = "UiPath/uipath-langchain-python";

const PROBE = "ls -la /ctrlaltship/products; for d in /ctrlaltship/products/*; do touch \"$d/.probe\" 2>&1 && echo \"writable $d\"; done; true";

const SpikeOutputSchema = z.object({
  argv: z.array(z.string().max(2000)).min(1).max(40),
  langchainPath: z.string().max(500),
  copied: z.boolean(),
  notes: z.string().max(2000).default(""),
});

export const multiRepoSpike = defineWorkflow({
  id: "multi-repo-spike",
  display: { title: "Multi-repository spike", detail: "Runs the calculator example with a checked-out uipath-langchain instead of the released package." },
  inputs: z.object({ langchainBranch: z.string().default("main") }),
  needs: { connections: ["github", UIPATH_ACCOUNT_CONNECTION], connectionValues: [UIPATH_ACCOUNT_CONNECTION], environments: [UIPATH_ENVIRONMENT] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const langchain = await ctx.step("langchain", repository.checkout({ repository: LANGCHAIN_REPOSITORY, revision: { branch: input.langchainBranch }, access: "read-only" }));
    const { workspace } = await ctx.step("agents", repository.checkout({ repository: AGENTS_REPOSITORY, revision: { branch: "main" }, access: "write" }));
    const signIn = await uipathSignIn(ctx, workspace);
    if (!signIn.signedIn) throw new Error(signIn.reason);
    const agent = await ctx.agent("reproducer", { profile: reproducer, title: "Reproducer", asks: "deny" });
    const turn = await ctx.step(
      "run-with-checkouts",
      agent.run({
        workspace,
        instructions: { text: spikeInstructions(workspace.path, langchain.workspace.path) },
        output: SpikeOutputSchema,
        budget: { wallTimeSeconds: 1200, idleSeconds: 300, toolCalls: 150, corrections: 1 },
      }),
      { display: { title: "Run with checkouts", detail: "The agent chooses how to run the calculator with the checked-out uipath-langchain." } },
    );
    const run = await ctx.settle("rerun", commands.run({ workspace, argv: turn.argv, environment: UIPATH_ENVIRONMENT, timeoutSeconds: 900 }));
    const probe = await ctx.settle("probe", commands.run({ workspace, argv: ["sh", "-c", PROBE], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 120 }));
    return { agent: turn, rerun: summary(run), probe: summary(probe) };
  },
});

function summary(run: Settled<z.output<typeof CommandResultSchema>>) {
  if (run.status === "failed") return { status: run.status, message: run.message };
  return { status: run.status, ok: run.value.ok, exit: run.value.execution.exit.code ?? null, output: run.value.output.slice(-4000) };
}

function spikeInstructions(agentsPath: string, langchainPath: string): string {
  return [
    `Your working copy is ${agentsPath}: UiPath/uipath-agents-python at main.`,
    `The task also checked out UiPath/uipath-langchain-python at ${langchainPath}. It may be read-only. Other checkouts of this task may also be under /ctrlaltship/products.`,
    "Goal: run examples/calculator with uipath run, with the checked-out uipath-langchain in place of the released package, and show that the run used it.",
    "Decide by yourself how to do it, for example uv run --with <path>, or a copy of the checkout in your working copy if uv cannot build from a read-only folder.",
    `Keep the --with "${LLM_CLIENT_FIX}" pin.`,
    "The final command must print uipath_langchain.__file__ before the run, run the calculator with input a=5, b=3, operator +, and print uipath_langchain.__file__ again as the last line of its output, for example with atexit. A python -c that imports uipath_langchain, prints __file__, sets sys.argv and calls uipath._cli.cli() is one way.",
    "Run it yourself until it works. Then return argv: the argument array of that final command. The workflow runs it again in a new sandbox in your working copy, with no shell, so put any file it needs in your working copy.",
    "Return langchainPath: the folder of uipath_langchain that the run printed. Return copied: true if you copied the checkout.",
    "In notes, say briefly: whether the checkout was at the path given above, whether it was writable, whether uv could build from it, and anything that failed.",
    UIPATH_REPRODUCTION_INSTRUCTIONS,
  ].join(" ");
}
