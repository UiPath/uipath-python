import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY, type Settled, type Workspace, type WorkflowContext } from "@ctrlaltship/sdk";
import { studioWebTester } from "../../agents.js";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";
import { UIPATH_ACCOUNT_CONNECTION } from "../../shared/uipath-account.js";
import { UIPATH_ACCOUNT_FILE, writeUipathAccountFile } from "../../shared/uipath-account-file.js";
import { uipathSignIn } from "../../shared/uipath-sign-in.js";

const AGENTS_REPOSITORY = "UiPath/Agents";
const RUNTIME_REPOSITORY = "UiPath/uipath-runtime-python";
const UIPATH_AGENTS_REPOSITORY = "UiPath/uipath-agents-python";
const ROBOT_DIRECTORY = ".uipath/robot";
const LOCAL_REMOTE = '{"agent_builder_remote":{"remoteEntry":"http://127.0.0.1:5101/remoteEntry.js"}}';
const PROJECT = "number adder";
const PROJECT_LIST = ".uipath/projects-before.json";

const Input = z.object({
  agentsPullRequest: z.number().int().positive().optional().meta({ title: "Agents pull request", description: "The UiPath/Agents pull request whose frontend runs. Its head is checked out; empty for main." }),
  cleanupCheck: z.boolean().default(false).meta({ title: "Check the project cleanup", description: "The agent creates one empty agent project, which the cleanup must delete." }),
  localRobot: z.boolean().default(false).meta({ title: "Local robot", description: "Debug on a local robot with the Development runtime, not in the cloud. The robot uses uipath-agents and uipath-runtime from main." }),
  npmToken: z.string().default("").meta({ title: "GitHub Packages token", description: "Passed to the container as GH_NPM_REGISTRY_TOKEN, for the Agents frontend install." }),
});

const OutputSchema = z.object({
  signedIn: z.boolean(),
  stackReady: z.boolean(),
  overrideLoaded: z.boolean(),
  debugStarted: z.boolean(),
  overrideRemoved: z.boolean(),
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
    detail: "Runs a pull request's Agents frontend in a container, debugs an agent in the cloud from Studio Web on alpha, and checks the job in Orchestrator.",
  },
  inputs: Input,
  needs: { connections: ["github", UIPATH_ACCOUNT_CONNECTION], connectionValues: [UIPATH_ACCOUNT_CONNECTION], environments: [UIPATH_ENVIRONMENT], agents: [studioWebTester] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const robotDeps = input.localRobot
      ? {
          runtime: productPath((await ctx.step("runtime", repository.checkout({ repository: RUNTIME_REPOSITORY, revision: { branch: "main" }, access: "read-only" }))).workspace),
          agents: productPath((await ctx.step("uipath-agents", repository.checkout({ repository: UIPATH_AGENTS_REPOSITORY, revision: { branch: "main" }, access: "read-only" }))).workspace),
        }
      : undefined;
    const { workspace } = await ctx.step("agents", repository.checkout({ repository: AGENTS_REPOSITORY, ...headOf(input.agentsPullRequest), access: "write" }));

    const staged = await ctx.settle(
      "stage",
      commands.run({ workspace, argv: ["node", "{definition}/.ctrlaltship/workflows/agents-frontend-spike/stage.mjs"], environment: UIPATH_ENVIRONMENT, env: { GH_NPM_REGISTRY_TOKEN: input.npmToken }, timeoutSeconds: 60 }),
      { display: { title: "Stage files", detail: "Write the stack script and the robot login folder into the working copy." } },
    );
    if (staged.status === "failed" || !staged.value.ok) return failed("Staging the stack files failed.");
    const firstSignIn = await uipathSignIn(ctx, workspace, ROBOT_DIRECTORY, "first-");
    if (!firstSignIn.signedIn) return failed(firstSignIn.reason);
    const projectsBefore = await settled(ctx, "projects", workspace, ["projects", "--directory", ROBOT_DIRECTORY, "--list", PROJECT_LIST]);
    if (projectsBefore.status === "failed" || !projectsBefore.ok) return failed(`Listing the Studio Web projects failed: ${projectsBefore.status === "failed" ? projectsBefore.message : projectsBefore.output}`);
    const account = await writeUipathAccountFile(ctx, workspace);
    if (!account.written) return failed(account.reason);

    const agent = await ctx.agent("tester", { profile: studioWebTester, title: "Studio Web tester", asks: "deny" });
    const turn = await ctx.settle(
      "debug-in-studio-web",
      agent.run({
        workspace,
        instructions: { text: instructions(account.org, workspace.path, input.cleanupCheck, input.localRobot, robotDeps) },
        output: OutputSchema,
        budget: { wallTimeSeconds: 4200, idleSeconds: 1200 },
      }),
      { display: { title: "Debug with the local frontend", detail: "Start the frontend, sign in the browser, and debug an agent in the cloud from Studio Web." } },
    );

    const checkSignIn = await uipathSignIn(ctx, workspace, ROBOT_DIRECTORY, "check-");
    const orchestrator = checkSignIn.signedIn
      ? await settled(ctx, "jobs", workspace, ["jobs", "--directory", ROBOT_DIRECTORY, "--since-file", ".uipath/started-at"])
      : { status: "failed" as const, message: checkSignIn.reason };
    const cleanup = checkSignIn.signedIn
      ? await settled(ctx, "cleanup", workspace, ["cleanup", "--directory", ROBOT_DIRECTORY, "--list", PROJECT_LIST])
      : { status: "failed" as const, message: checkSignIn.reason };
    await ctx.settle("remove-token", commands.run({ workspace, argv: ["rm", "-f", ".uipath/npm-token"], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 30 }), { hidden: true });
    const evidence = summary(
      await ctx.settle("evidence", commands.run({ workspace, argv: ["sh", ".uipath/stack.sh", "evidence"], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 60 }), { display: { title: "Collect the evidence" } }),
    );
    return { projectsBefore, agent: turn, orchestratorJobs: orchestrator, cleanup, evidence };
  },
});

function failed(reason: string) {
  return { status: "failed" as const, reason };
}

async function settled(ctx: WorkflowContext, id: string, workspace: Workspace, args: string[]) {
  const run = await ctx.settle(id, commands.run({ workspace, argv: ["node", "{definition}/.ctrlaltship/workflows/agents-frontend-spike/orchestrator.mjs", ...args], environment: UIPATH_ENVIRONMENT, env: { NODE_USE_ENV_PROXY: "1" }, timeoutSeconds: 600 }), {
    display: { title: { jobs: "Check the Orchestrator jobs", projects: "List the Studio Web projects" }[id] ?? "Delete the new Studio Web projects" },
  });
  return summary(run);
}

function summary(run: Settled<{ readonly ok: boolean; readonly output: string }>) {
  if (run.status === "failed") return { status: run.status, message: run.message };
  return { status: run.status, ok: run.value.ok, output: run.value.output.slice(-3500) };
}

function productPath(workspace: Workspace) {
  return `/ctrlaltship/products/${workspace.path.split("/")[2]}`;
}

function instructions(org: string, agentsPath: string, cleanupCheck: boolean, localRobot: boolean, robotDeps?: { runtime: string; agents: string }): string {
  return [
    `Your working copy is /ctrlaltship/work: UiPath/Agents (${agentsPath}). Never open, read, print or copy ${UIPATH_ACCOUNT_FILE}, .uipath/npm-token or any .env, and never type a password. The sandbox has 8 GiB of memory: keep one Studio Web tab open.`,
    `Step 1. Run "sh .uipath/stack.sh start --work /ctrlaltship/work${localRobot ? " --robot" : ""}${robotDeps ? ` --runtime ${robotDeps.runtime} --agents ${robotDeps.agents}` : ""}" in the background with nohup, its output in .uipath/stack.log. It installs and builds the frontend (about 10 to 20 minutes), starts the dev server on 127.0.0.1:5101${localRobot ? " and the local robot (its output is in .uipath/robot.log)" : ""} and prints "stack: ready" last. Lines "stack: ... exit=" show each phase. If a phase fails, return stackReady false with the lines and stop.`,
    ...(localRobot ? ['After "stack: ready" and before you start Debug, report in notes the "stack: robot:" lines of .uipath/stack.log (they include the robot "Loaded dependency" lines) and its "stack: uipath-runtime checkout" and "stack: uipath-agents checkout" lines.'] : []),
    `Step 2. Only after "stack: ready", run "node .uipath/studio-web-browser.mjs --mfe-override '${LOCAL_REMOTE}' --network-log .uipath/browser-network.log" in the background, its output in .uipath/browser.log, and wait for a line starting "studio-web-browser: ready" (pgrep is not installed; check processes with kill -0). The line has cdp=<url> and playwright=<folder>. It signs in to https://alpha.uipath.com/${org}/studio_/ and makes Studio Web load the Agents frontend from the dev server. If it exits before it is ready, start it once more; if it fails again, return signedIn false and its message.`,
    "Drive the signed-in browser only with your own Node scripts: require playwright-core from the printed playwright folder, call chromium.connectOverCDP(<cdp>), and use browser.contexts()[0] and its first page. Never create a new context: it has no session. Disconnect at the end of a script without closing the browser. Save screenshots into .uipath/shots.",
    "After your turn the workflow deletes every Studio Web project and solution that you created. Other resources, such as Orchestrator folders, stay; delete those you created only if you no longer need them.",
    `Step 3. In Studio Web open the existing agent project "${PROJECT}" (do not change or delete it). Set overrideLoaded true only if .uipath/browser-network.log has a "response 200 GET http://127.0.0.1:5101/remoteEntry.js" line and the console line "Using MFE overrides from local storage for agent_builder_remote". If one is missing, reload the page once, then report it in notes.`,
    localRobot
      ? 'Step 4. Keep the ribbon run target on Cloud. Open the debug configuration. On the Entrypoint arguments tab, tick "Force development execution" so that the job runs on the local robot with the Development runtime. Give the inputs 2 and 3 and start Debug (if Studio Web offers only "Save & Debug", use it). Start Debug exactly once: do not start a second Debug, also if the first job fails. Wait, up to 15 minutes, until the Orchestrator job has a final status. Set debugStarted true if the run started, and put the final status and the agent output into output. Studio Web showed no trace for an earlier Development job: 10 seconds, 60 seconds and 3 minutes after the job is final, save a screenshot and report in notes what Studio Web shows (status badge, trace). Also report in notes whether .uipath/robot.log (strip colours with sed \'s/\\x1b\\[[0-9;]*m//g\') shows the job: "Job ", "Starting process" and "exit code". Compare the TraceId in .uipath/browser-network.log (the begin-session lines) with the trace ids in .uipath/robot.log (the robot sets UIPATH_TRACE_ID but does not log it by default: report only what the logs show), and report the debug-session lines that you saw.'
      : 'Step 4. Keep the ribbon run target on Cloud. Open the debug configuration. Make sure "Force development execution" is not ticked; untick it if it is. Give the inputs 2 and 3 and start Debug (if Studio Web offers only "Save & Debug", use it). Wait, up to 15 minutes, until Studio Web shows the final status of the run and its trace. Set debugStarted true if the run started, and put the final status and the agent output into output.',
    ...(cleanupCheck ? ['Step 4b. On the Studio Web projects page, create one new empty agent project named "ctrlaltship cleanup check". Do not change, run or delete it. Report its name and the time you created it in notes.'] : []),
    `Step 5. Save a screenshot of Studio Web after the run and return its path as screenshot. Stop the browser script with a plain "kill <pid>": on that signal it removes SW_MFE_OVERRIDES from localStorage and prints "studio-web-browser: SW_MFE_OVERRIDES after removal: null" before it exits. Set overrideRemoved true only if .uipath/browser.log has that line. Then stop ${localRobot ? "the robot (uipath-robot) by its process id, found with ps or /proc and checked with kill -0, and then " : ""}the stack script and the dev server by their process ids. Run "sh .uipath/stack.sh evidence" and return its complete output as evidence.`,
    "Wait only with foreground commands that you start yourself, for example until grep -q \"stack: ready\" .uipath/stack.log; do sleep 10; done, with a timeout of at most 9 minutes, and repeat it. Do not use background watchers or monitors, and never end your turn before you return the result: ending the turn restarts the sandbox and kills every process.",
    "Return signedIn, stackReady, overrideLoaded, debugStarted, overrideRemoved, output, screenshot, evidence and notes: anything that blocked you or did not match these steps.",
  ].join(" ");
}
