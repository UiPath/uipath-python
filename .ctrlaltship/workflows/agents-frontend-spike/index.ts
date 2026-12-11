import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY, type Settled, type Workspace, type WorkflowContext } from "@ctrlaltship/sdk";
import { studioWebTester } from "../../agents.js";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";
import { UIPATH_ACCOUNT_CONNECTION } from "../../shared/uipath-account.js";
import { UIPATH_ACCOUNT_FILE, writeUipathAccountFile } from "../../shared/uipath-account-file.js";
import { uipathSignIn } from "../../shared/uipath-sign-in.js";

const AGENTS_REPOSITORY = "UiPath/Agents";
const RUNTIME_REPOSITORY = "UiPath/uipath-runtime-python";
const AGENTS_PYTHON_REPOSITORY = "UiPath/uipath-agents-python";
const ROBOT_DIRECTORY = ".uipath/robot";
const LOCAL_REMOTE = '{"agent_builder_remote":{"remoteEntry":"http://127.0.0.1:5101/remoteEntry.js"}}';
const PROJECT = "number adder";

const Input = z.object({
  agentsPullRequest: z.number().int().positive().optional().meta({ title: "Agents pull request", description: "The UiPath/Agents pull request whose frontend runs. Its head is checked out; empty for main." }),
  runtimePullRequest: z.number().int().positive().optional().meta({ title: "uipath-runtime-python pull request", description: "Its head is the robot's uipath-runtime." }),
  agentsPythonPullRequest: z.number().int().positive().optional().meta({ title: "uipath-agents-python pull request", description: "Its head is the robot's uipath-agents." }),
  npmToken: z.string().default("").meta({ title: "GitHub Packages token", description: "Passed to the container as GH_NPM_REGISTRY_TOKEN, for the Agents frontend install." }),
});

const OutputSchema = z.object({
  signedIn: z.boolean(),
  stackReady: z.boolean(),
  overrideLoaded: z.boolean(),
  debugStarted: z.boolean(),
  output: z.string().max(2000),
  screenshot: z.string().max(500).default(""),
  evidence: z.string().max(8000),
  notes: z.string().max(3000).default(""),
});

const headOf = (pullRequest: number | undefined, branch = "main") => ({ revision: pullRequest ? { ref: `refs/pull/${pullRequest}/head` } : { branch } });

export const agentsFrontendSpike = defineWorkflow({
  id: "agents-frontend-spike",
  display: {
    title: "Agents frontend spike",
    detail: "Runs a pull request's Agents frontend and a local robot in a container, debugs an agent from Studio Web on alpha, and checks the job in Orchestrator.",
  },
  inputs: Input,
  needs: { connections: ["github", UIPATH_ACCOUNT_CONNECTION], connectionValues: [UIPATH_ACCOUNT_CONNECTION], environments: [UIPATH_ENVIRONMENT], agents: [studioWebTester] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const { workspace } = await ctx.step("agents", repository.checkout({ repository: AGENTS_REPOSITORY, ...headOf(input.agentsPullRequest), access: "write" }));
    const runtimePath = input.runtimePullRequest ? await checkoutPath(ctx, "runtime", RUNTIME_REPOSITORY, input.runtimePullRequest) : "";
    const agentsPythonPath = input.agentsPythonPullRequest ? await checkoutPath(ctx, "agents-python", AGENTS_PYTHON_REPOSITORY, input.agentsPythonPullRequest) : "";

    const staged = await ctx.settle(
      "stage",
      commands.run({ workspace, argv: ["node", "{definition}/.ctrlaltship/workflows/agents-frontend-spike/stage.mjs"], environment: UIPATH_ENVIRONMENT, env: { GH_NPM_REGISTRY_TOKEN: input.npmToken }, timeoutSeconds: 60 }),
      { display: { title: "Stage files", detail: "Write the stack script and the robot login folder into the working copy." } },
    );
    if (staged.status === "failed" || !staged.value.ok) return failed("Staging the stack files failed.");
    const account = await writeUipathAccountFile(ctx, workspace);
    if (!account.written) return failed(account.reason);
    const robotSignIn = await uipathSignIn(ctx, workspace, ROBOT_DIRECTORY, "robot-");
    if (!robotSignIn.signedIn) return failed(robotSignIn.reason);

    const agent = await ctx.agent("tester", { profile: studioWebTester, title: "Studio Web tester", asks: "deny" });
    const turn = await ctx.step(
      "debug-in-studio-web",
      agent.run({
        workspace,
        instructions: { text: instructions(account.org, workspace.path, runtimePath, agentsPythonPath) },
        output: OutputSchema,
        budget: { wallTimeSeconds: 4200, idleSeconds: 1200 },
      }),
      { display: { title: "Debug with the local stack", detail: "Start the frontend and the robot, sign in the browser, and debug an agent in Studio Web." } },
    );

    const checkSignIn = await uipathSignIn(ctx, workspace, ROBOT_DIRECTORY, "check-");
    const orchestrator = checkSignIn.signedIn
      ? await settled(ctx, "jobs", workspace, ["jobs", "--directory", ROBOT_DIRECTORY, "--since-file", ".uipath/started-at"])
      : { status: "failed" as const, message: checkSignIn.reason };
    const cleanup = checkSignIn.signedIn
      ? await settled(ctx, "cleanup", workspace, ["cleanup", "--directory", ROBOT_DIRECTORY, "--since-file", ".uipath/started-at"])
      : { status: "failed" as const, message: checkSignIn.reason };
    await ctx.settle("remove-token", commands.run({ workspace, argv: ["rm", "-f", ".uipath/npm-token"], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 30 }), { hidden: true });
    return { orchestratorJobs: orchestrator, cleanup, agent: turn };
  },
});

function failed(reason: string) {
  return { status: "failed" as const, reason };
}

async function checkoutPath(ctx: WorkflowContext, id: string, repositoryName: string, pullRequest: number): Promise<string> {
  const { workspace } = await ctx.step(id, repository.checkout({ repository: repositoryName, ...headOf(pullRequest), access: "read-only" }));
  const identity = workspace.path.split("/")[2];
  if (!identity) throw new Error(`Cannot read the repository id from ${workspace.path}`);
  return `/ctrlaltship/products/${identity}`;
}

async function settled(ctx: WorkflowContext, id: string, workspace: Workspace, args: string[]) {
  const run = await ctx.settle(id, commands.run({ workspace, argv: ["node", "{definition}/.ctrlaltship/workflows/agents-frontend-spike/orchestrator.mjs", ...args], environment: UIPATH_ENVIRONMENT, env: { NODE_USE_ENV_PROXY: "1" }, timeoutSeconds: 600 }), {
    display: { title: id === "jobs" ? "Check the Orchestrator jobs" : "Clean up the debug deployment" },
  });
  return summary(run);
}

function summary(run: Settled<{ readonly ok: boolean; readonly output: string }>) {
  if (run.status === "failed") return { status: run.status, message: run.message };
  return { status: run.status, ok: run.value.ok, output: run.value.output.slice(-3500) };
}

function instructions(org: string, agentsPath: string, runtimePath: string, agentsPythonPath: string): string {
  const stackArguments = ["--work", "/ctrlaltship/work", ...(runtimePath ? ["--runtime", runtimePath] : []), ...(agentsPythonPath ? ["--agents", agentsPythonPath] : [])].join(" ");
  return [
    `Your working copy is /ctrlaltship/work: UiPath/Agents (${agentsPath}). Never open, read, print or copy ${UIPATH_ACCOUNT_FILE}, .uipath/npm-token or any .env, and never type a password.`,
    `Step 1. Run "sh .uipath/stack.sh start ${stackArguments}" in the background with nohup, its output in .uipath/stack.log. It installs and builds the frontend (about 10 to 20 minutes), starts the dev server on 127.0.0.1:5101 and the local robot, and prints "stack: ready" last. Wait for that line by checking the log every few minutes. Lines "stack: ... exit=" show each phase. If a phase fails, return stackReady false with the lines and stop.`,
    `Step 2. Run "node .uipath/studio-web-browser.mjs --mfe-override '${LOCAL_REMOTE}'" in the background, with its output in a file, and wait for a line starting "studio-web-browser: ready" (pgrep is not installed; check processes with kill -0). The line has cdp=<url> and playwright=<folder>. It signs in to https://alpha.uipath.com/${org}/studio_/ and makes Studio Web load the Agents frontend from the dev server. If it exits, return signedIn false and its message.`,
    "Drive the signed-in browser only with your own Node scripts: require playwright-core from the printed playwright folder, call chromium.connectOverCDP(<cdp>), and use browser.contexts()[0] and its first page. Never create a new context: it has no session. Disconnect at the end of a script without closing the browser. Save screenshots into .uipath/shots.",
    `Step 3. In Studio Web open the existing agent project "${PROJECT}" (do not create, change or delete any project or solution). Listen to the page console: set overrideLoaded true only if it logs "Using MFE overrides from local storage for agent_builder_remote" and the dev server log .uipath/dev.log shows requests. If the line is missing, reload the page once, then report it in notes.`,
    'Step 4. Keep the ribbon run target on Cloud. Open the debug configuration, tick "Force development execution using uipath-robot-python", give a simple valid input (for example 2 and 3), and start Debug. Studio Web shows no trace for this job. Instead wait, up to 15 minutes, until .uipath/robot.log (strip colours with sed \'s/\\x1b\\[[0-9;]*m//g\') shows "Process completed successfully", "Process exit code" or an error. Put the job result lines into output.',
    'Step 5. Run "sh .uipath/stack.sh evidence" and return its complete output as evidence. Save a screenshot of Studio Web after the run and return its path as screenshot. Then stop the processes you started (the stack script, the dev server, the robot and the browser) by their process ids.',
    "Wait only with foreground commands that you start yourself, for example until grep -q \"stack: ready\" .uipath/stack.log; do sleep 10; done, with a timeout of at most 9 minutes, and repeat it. Do not use background watchers or monitors, and never end your turn before you return the result: ending the turn restarts the sandbox and kills every process.",
    "Return signedIn, stackReady, overrideLoaded, debugStarted, output, screenshot, evidence and notes: anything that blocked you or did not match these steps.",
  ].join(" ");
}
