import { z } from "zod";
import {
  BranchNameSchema,
  commands,
  defineWorkflow,
  input as taskInput,
  present,
  repository,
  TASK_REPOSITORY,
  when,
  type Settled,
  type Workspace,
  type WorkflowContext,
} from "@ctrlaltship/sdk";
import { github, GitHubAssociationSchema } from "@ctrlaltship/sdk/github";
import { studioWebTester } from "../../agents.js";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";
import { mayUseUipath } from "../../shared/reproduction-trust.js";
import { describeSource } from "../../shared/source-presentation.js";
import { UIPATH_ACCOUNT_CONNECTION } from "../../shared/uipath-account.js";
import { UIPATH_ACCOUNT_FILE, writeUipathAccountFile } from "../../shared/uipath-account-file.js";
import { uipathSignIn } from "../../shared/uipath-sign-in.js";
import { readPullRequestAuthorAssociation } from "../pull-request-review/reproduction-operations.js";

const GITHUB = "github";
const WORK = "/ctrlaltship/work";
const AGENTS_REPOSITORY = "UiPath/Agents";
const UIPATH_AGENTS_REPOSITORY = "UiPath/uipath-agents-python";
const ROBOT_DIRECTORY = ".uipath/robot";
const LOCAL_REMOTE = '{"agent_builder_remote":{"remoteEntry":"http://127.0.0.1:5101/remoteEntry.js"}}';
const PROJECT = "number adder";
const PROJECT_LIST = ".uipath/projects-before.json";

const PullRequestSource = z.strictObject({ pullRequest: z.number().int().positive() });
const BranchSource = z.strictObject({ branch: BranchNameSchema });
const Revision = z.union([PullRequestSource, BranchSource]);
const Source = z.union([z.literal("released"), PullRequestSource, BranchSource]);
type Revision = z.infer<typeof Revision>;

const Input = z.object({
  agents: Revision.default({ branch: "main" }).meta({
    title: "uipath-agents",
    description: 'The UiPath/uipath-agents-python revision, as {"pullRequest": <number>} or {"branch": "<name>"}. It is the agent\'s working copy, and the local robot uses it.',
  }),
  runtime: Source.default("released").meta({ title: "uipath-runtime", description: '"released" for the version from PyPI, or a UiPath/uipath-runtime-python revision: {"pullRequest": <number>} or {"branch": "<name>"}.' }),
  uipath: Source.default("released").meta({ title: "uipath", description: '"released", or a UiPath/uipath-python revision. The local robot then uses uipath and uipath-platform from it.' }),
  langchain: Source.default("released").meta({ title: "uipath-langchain", description: '"released", or a UiPath/uipath-langchain-python revision.' }),
  agentsPullRequest: z.number().int().positive().optional().meta({ title: "Agents pull request", description: "A UiPath/Agents pull request whose frontend Studio Web loads. Empty: Studio Web uses its own frontend." }),
  cleanupCheck: z.boolean().default(false).meta({ title: "Check the project cleanup", description: "The agent creates one empty agent project, which the cleanup must delete." }),
  localRobot: z.boolean().default(true).meta({ title: "Local robot", description: "Debug on a local robot with the Development runtime and the chosen sources. Off: Debug in the cloud with the released packages." }),
});

const PYTHON_SOURCES = [
  { input: "runtime", repository: "UiPath/uipath-runtime-python", packages: [{ name: "uipath-runtime", folder: ".", editable: false }] },
  {
    input: "uipath",
    repository: "UiPath/uipath-python",
    checkout: TASK_REPOSITORY,
    packages: [
      { name: "uipath", folder: "packages/uipath", editable: true },
      { name: "uipath-platform", folder: "packages/uipath-platform", editable: true },
    ],
  },
  { input: "langchain", repository: "UiPath/uipath-langchain-python", packages: [{ name: "uipath-langchain", folder: ".", editable: false }] },
] as const;

const OutputSchema = z.object({
  signedIn: z.boolean(),
  stackReady: z.boolean(),
  overrideLoaded: z.boolean(),
  debugStarted: z.boolean(),
  overrideRemoved: z.boolean(),
  output: z.string().max(2000),
  screenshot: z.string().max(500).default(""),
  evidence: z.string().max(8000),
  notes: z.string().max(4000).default(""),
});

type Checkout = { readonly workspace: Workspace; readonly commit: string; readonly label: string } | { readonly refused: string };

export const agentsFrontendSpike = defineWorkflow({
  id: "agents-frontend-spike",
  display: {
    title: "Agents Debug spike",
    detail: "Debugs an agent from Studio Web on alpha on a local robot with chosen revisions of the UiPath Python packages, with a pull request's Agents frontend if one is given, and checks the job in Orchestrator.",
  },
  inputs: Input,
  needs: {
    connections: [GITHUB, when(present(taskInput("agentsPullRequest")), "npm-github"), UIPATH_ACCOUNT_CONNECTION],
    connectionValues: [UIPATH_ACCOUNT_CONNECTION],
    environments: [UIPATH_ENVIRONMENT],
    agents: [studioWebTester],
  },
  async run(ctx, input) {
    const chosen = PYTHON_SOURCES.filter((source) => input[source.input] !== "released");
    if (!input.localRobot && chosen.length) return failed("Python sources other than uipath-agents need the local robot.");
    if (!input.localRobot && !input.agentsPullRequest) return failed("Choose an Agents pull request, the local robot, or both.");
    if (input.uipath === "released")
      await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });

    const deps: string[] = [];
    const sources: string[] = [];
    for (const source of chosen) {
      const revision = input[source.input];
      if (revision === "released") continue;
      const checkedOut = await checkout(ctx, source.input, source.repository, revision, "read-only", "checkout" in source ? source.checkout : source.repository);
      if ("refused" in checkedOut) return failed(checkedOut.refused);
      const folder = productPath(checkedOut.workspace);
      const name = repositoryName(source.repository);
      for (const dep of source.packages) deps.push(`${dep.name} ${name} ${checkedOut.commit} ${folder} ${dep.folder} ${dep.editable}`);
      sources.push(`${source.packages.map((dep) => dep.name).join(" and ")}: ${source.repository} ${checkedOut.label}, read-only at ${folder}`);
    }
    const frontend = input.agentsPullRequest ? await checkout(ctx, "agents-frontend", AGENTS_REPOSITORY, { pullRequest: input.agentsPullRequest }, "read-only") : undefined;
    if (frontend && "refused" in frontend) return failed(frontend.refused);
    const agents = await checkout(ctx, "agents", UIPATH_AGENTS_REPOSITORY, input.agents, "write");
    if ("refused" in agents) return failed(agents.refused);
    const { workspace } = agents;
    deps.unshift(`uipath-agents ${repositoryName(UIPATH_AGENTS_REPOSITORY)} ${agents.commit} ${WORK} . false`);
    sources.unshift(`uipath-agents: your working copy, ${agents.label}`);

    const staged = await ctx.settle(
      "stage",
      commands.run({ workspace, argv: ["node", "{definition}/.ctrlaltship/workflows/agents-frontend-spike/stage.mjs", ...deps.flatMap((dep) => ["--dep", dep])], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 60 }),
      { display: { title: "Stage files", detail: "Write the stack script, the robot's source list and its first uipath.robot.toml into the working copy." } },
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
        instructions: {
          text: instructions({
            org: account.org,
            agents: agents.label,
            sources: input.localRobot ? sources : [],
            frontend: frontend ? { pullRequest: input.agentsPullRequest ?? 0, folder: productPath(frontend.workspace) } : undefined,
            cleanupCheck: input.cleanupCheck,
          }),
        },
        output: OutputSchema,
        budget: { wallTimeSeconds: 4200, idleSeconds: 1200 },
      }),
      { display: { title: "Debug in Studio Web", detail: "Prepare the robot's environment or the frontend, sign in the browser, and debug an agent from Studio Web." } },
    );

    const checkSignIn = await uipathSignIn(ctx, workspace, ROBOT_DIRECTORY, "check-");
    const orchestrator = checkSignIn.signedIn
      ? await settled(ctx, "jobs", workspace, ["jobs", "--directory", ROBOT_DIRECTORY, "--since-file", ".uipath/started-at"])
      : { status: "failed" as const, message: checkSignIn.reason };
    const cleanup = checkSignIn.signedIn
      ? await settled(ctx, "cleanup", workspace, ["cleanup", "--directory", ROBOT_DIRECTORY, "--list", PROJECT_LIST])
      : { status: "failed" as const, message: checkSignIn.reason };
    const evidence = summary(
      await ctx.settle("evidence", commands.run({ workspace, argv: ["sh", ".uipath/stack.sh", "evidence"], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 60 }), { display: { title: "Collect the evidence" } }),
    );
    return { sources, projectsBefore, agent: turn, orchestratorJobs: orchestrator, cleanup, evidence };
  },
});

async function checkout(ctx: WorkflowContext, id: string, slug: string, source: Revision, access: "read-only" | "write", target = slug): Promise<Checkout> {
  const head = "branch" in source ? { revision: { branch: source.branch }, expectedCommit: null, label: `branch ${source.branch}` } : await pullRequestHead(ctx, id, slug, source.pullRequest);
  if ("refused" in head) return head;
  const { workspace } = await ctx.step(id, repository.checkout({ repository: target, revision: head.revision, expectedCommit: head.expectedCommit, access }), {
    explain: (prepared) => describeSource(slug, head.label, prepared.workspace),
  });
  if (!workspace.commit) return { refused: `The ${slug} checkout has no commit.` };
  return { workspace, commit: workspace.commit, label: `${head.label} (commit ${workspace.commit.slice(0, 12)})` };
}

type Head = { readonly revision: { ref: string }; readonly expectedCommit: string; readonly label: string } | { readonly refused: string };

async function pullRequestHead(ctx: WorkflowContext, id: string, slug: string, number: number): Promise<Head> {
  const target = { connection: GITHUB, repository: slug, pullRequest: number };
  const pullRequest = await ctx.step(`${id}-pull-request`, github.readPullRequest(target), { hidden: true });
  const author = await ctx.step(`${id}-author`, readPullRequestAuthorAssociation(target), { hidden: true });
  if (!mayUseUipath({ baseRepository: pullRequest.base.repository, headRepository: pullRequest.head.repository, authorAssociation: GitHubAssociationSchema.parse(author.association) }))
    return { refused: `${slug} #${number} comes from a fork or from an author who is not an owner, member or collaborator.` };
  return { revision: { ref: `refs/pull/${number}/head` }, expectedCommit: pullRequest.head.commit, label: `pull request #${number}` };
}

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

function repositoryName(slug: string) {
  return slug.split("/")[1] ?? slug;
}

interface Plan {
  org: string;
  agents: string;
  sources: readonly string[];
  frontend: { pullRequest: number; folder: string } | undefined;
  cleanupCheck: boolean;
}

function instructions({ org, agents, sources, frontend, cleanupCheck }: Plan): string {
  const robot = sources.length > 0;
  return [
    `Your working copy is ${WORK}: UiPath/uipath-agents-python at ${agents}. Never open, read, print or copy ${UIPATH_ACCOUNT_FILE}, ${ROBOT_DIRECTORY}/.env or any other .env, and never type a password. The sandbox has 8 GiB of memory: keep one Studio Web tab open.`,
    frontend
      ? `Step 1. Run "sh .uipath/stack.sh start --agents-checkout ${frontend.folder}" in the background with nohup, its output in .uipath/stack.log. It copies the frontend of UiPath/Agents pull request #${frontend.pullRequest} into .agents-frontend, installs and builds it (about 10 to 20 minutes), starts the dev server on 127.0.0.1:5101 and prints "stack: ready" last. Lines "stack: ... exit=" show each phase. If a phase fails, return stackReady false with the lines and stop.${robot ? " Do step 2 while it runs." : ""}`
      : "Step 1. There is no local frontend: Studio Web uses its own frontend. Set overrideLoaded and overrideRemoved false.",
    ...(robot
      ? [
          `Step 2. The local robot makes the job environment from these sources: ${sources.join("; ")}. Other packages are released: uv selects them from PyPI. ${ROBOT_DIRECTORY}/uipath.robot.toml names each source as a path dependency on a copy in /tmp/robot-deps/<repository>-<commit>.`,
          'Run "sh .uipath/stack.sh preflight" in the foreground. It copies the sources again (also your working copy), makes the same project that the robot makes for a Studio Web job, runs uv lock on it, and prints uv\'s result and then "stack: preflight passed" or "stack: preflight failed".',
          `If the preflight fails, read uv's message and make the smallest change that removes the conflict: a version range or pin in pyproject.toml of your working copy (uipath-agents), or an entry in ${ROBOT_DIRECTORY}/uipath.robot.toml. The robot reads only [dependencies] from that file: tables with path and editable, or requirement strings such as ">=0.13". [tool.uv] settings, such as override-dependencies, have no effect in it or in a dependency's pyproject.toml. Do not change source code. Run the preflight again after each change until it passes. If a range in a released package causes the conflict (for example, released uipath requires uipath-runtime<0.14), you cannot remove it: report it in notes as a known limit, set debugStarted false and go to step 6.`,
          'When the preflight passes, run "sh .uipath/stack.sh robot" in the foreground. It runs the preflight again, deletes old job environments, starts uipath-robot (its output is in .uipath/robot.log) and prints "stack: robot:" lines; "Listening for jobs" shows that the robot is ready. Do not change the sources or the two files after this. Report in notes each range or pin that you changed and why (the uv message), the last preflight result with its "stack: locked" lines, and the "stack: robot:" lines.',
        ]
      : []),
    `Step 3. ${frontend ? 'Only after "stack: ready", run' : "Run"} "node .uipath/studio-web-browser.mjs ${frontend ? `--mfe-override '${LOCAL_REMOTE}' ` : ""}--network-log .uipath/browser-network.log" in the background, its output in .uipath/browser.log, and wait for a line starting "studio-web-browser: ready" (pgrep is not installed; check processes with kill -0). The line has cdp=<url> and playwright=<folder>. It signs in to https://alpha.uipath.com/${org}/studio_/${frontend ? " and makes Studio Web load the Agents frontend from the dev server" : ""}. If it exits before it is ready, start it once more; if it fails again, return signedIn false and its message.`,
    "Drive the signed-in browser only with your own Node scripts: require playwright-core from the printed playwright folder, call chromium.connectOverCDP(<cdp>), and use browser.contexts()[0] and its first page. Never create a new context: it has no session. Disconnect at the end of a script without closing the browser. Save screenshots into .uipath/shots.",
    "After your turn the workflow deletes every Studio Web project and solution that you created. Other resources, such as Orchestrator folders, stay; delete those you created only if you no longer need them.",
    `Step 4. In Studio Web open the existing agent project "${PROJECT}" (do not change or delete it).${frontend ? ' Set overrideLoaded true only if .uipath/browser-network.log has a "response 200 GET http://127.0.0.1:5101/remoteEntry.js" line and the console line "Using MFE overrides from local storage for agent_builder_remote". If one is missing, reload the page once, then report it in notes.' : ""}`,
    robot
      ? 'Step 5. Keep the ribbon run target on Cloud. Open the debug configuration. On the Entrypoint arguments tab, tick "Force development execution" so that the job runs on the local robot with the Development runtime. Give the inputs 2 and 3 and start Debug (if Studio Web offers only "Save & Debug", use it). Start Debug exactly once: do not start a second Debug, also if the job fails. Then run "sh .uipath/stack.sh jobs" in the foreground: it waits until the Orchestrator jobs of this task have a final state (at most 8 minutes) and prints each job with its state, end time and TraceId. Run it again until the job has a final state (Successful, Faulted or Stopped). Do not wait for a line in .uipath/robot.log. Set debugStarted true if the job started, and put its final state and the agent output into output. 10 seconds, 60 seconds and 3 minutes after the job is final, save a screenshot and report in notes what Studio Web shows (status badge, trace) and when you took it. Then open the Logs panel once and report the status that it shows. Report in notes whether the TraceId of the begin-session line in .uipath/browser-network.log is the same as the TraceId of the job.'
      : 'Step 5. Keep the ribbon run target on Cloud. Open the debug configuration. Make sure "Force development execution" is not ticked; untick it if it is. Give the inputs 2 and 3 and start Debug (if Studio Web offers only "Save & Debug", use it). Wait, up to 15 minutes, until Studio Web shows the final status of the run and its trace. Set debugStarted true if the run started, and put the final status and the agent output into output.',
    ...(cleanupCheck ? ['Step 5b. On the Studio Web projects page, create one new empty agent project named "ctrlaltship cleanup check". Do not change, run or delete it. Report its name and the time you created it in notes.'] : []),
    `Step 6. Save a screenshot of Studio Web after the run and return its path as screenshot. Stop the browser script with a plain "kill <pid>".${frontend ? ' On that signal it removes SW_MFE_OVERRIDES from localStorage and prints "studio-web-browser: SW_MFE_OVERRIDES after removal: null" before it exits. Set overrideRemoved true only if .uipath/browser.log has that line.' : ""} Then stop ${[robot ? "the robot (uipath-robot)" : "", frontend ? "the stack script and the dev server" : ""].filter(Boolean).join(" and ")} by their process ids, found with ps or /proc and checked with kill -0. Run "sh .uipath/stack.sh evidence" and return its output as evidence (its last 8000 characters if it is longer).`,
    'Wait only with foreground commands that you start yourself, for example until grep -q "stack: ready" .uipath/stack.log; do sleep 10; done, with a timeout of at most 9 minutes, and repeat it. Do not use background watchers or monitors, and never end your turn before you return the result: ending the turn restarts the sandbox and kills every process.',
    `Return signedIn, stackReady (true if ${[frontend ? '"stack: ready" came' : "", robot ? 'the robot printed "Listening for jobs"' : ""].filter(Boolean).join(" and ")}), overrideLoaded, debugStarted, overrideRemoved, output, screenshot, evidence and notes: anything that blocked you or did not match these steps.`,
  ].join(" ");
}
