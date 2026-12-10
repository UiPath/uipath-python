import { z } from "zod";
import { defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { studioWebTester } from "../../agents.js";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";
import { UIPATH_ACCOUNT_CONNECTION } from "../../shared/uipath-account.js";
import { UIPATH_ACCOUNT_FILE, writeUipathAccountFile } from "../../shared/uipath-account-file.js";

const StudioWebOutputSchema = z.object({
  signedIn: z.boolean(),
  project: z.string().max(300),
  debugFinished: z.boolean(),
  output: z.string().max(2000),
  notes: z.string().max(2000).default(""),
});

export const studioWebSpike = defineWorkflow({
  id: "studio-web-spike",
  display: { title: "Studio Web spike", detail: "An agent signs in to Studio Web on alpha with its browser and debugs an existing agent in the cloud." },
  inputs: z.object({}),
  needs: { connections: [UIPATH_ACCOUNT_CONNECTION], connectionValues: [UIPATH_ACCOUNT_CONNECTION], environments: [UIPATH_ENVIRONMENT], agents: [studioWebTester] },
  async run(ctx) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const { workspace } = await ctx.step("source", repository.checkout({ repository: "UiPath/uipath-agents-python", revision: { branch: "main" }, access: "write" }));
    const account = await writeUipathAccountFile(ctx, workspace);
    if (!account.written) return { signedIn: false, project: "", debugFinished: false, output: "", notes: account.reason };
    const agent = await ctx.agent("tester", { profile: studioWebTester, title: "Studio Web tester", asks: "deny" });
    return ctx.step(
      "debug-in-studio-web",
      agent.run({
        workspace,
        instructions: { text: studioWebInstructions(account.org) },
        output: StudioWebOutputSchema,
        budget: { wallTimeSeconds: 1800, idleSeconds: 600 },
      }),
      { display: { title: "Debug in Studio Web", detail: "Sign in to Studio Web and debug an existing agent in the cloud." } },
    );
  },
});

function studioWebInstructions(org: string): string {
  return [
    `Run "node .uipath/studio-web-browser.mjs" in the background, with its output in a file, and wait until the file has a line starting "studio-web-browser: ready" (pgrep is not installed; check the process with kill -0). The line has cdp=<url> and playwright=<folder>. The script signs in to https://alpha.uipath.com/${org}/studio_/ for you. If it exits instead, return signedIn false and the message it printed. Never open, read, print or copy ${UIPATH_ACCOUNT_FILE}, and never type a password.`,
    "Drive the signed-in browser only with your own Node scripts: require playwright-core from the printed playwright folder, call chromium.connectOverCDP(<cdp>), and use browser.contexts()[0] and its first page (context.pages()[0]). Never create a new context: it has no session. Disconnect at the end of a script without closing the browser. Take screenshots with page.screenshot into your folder for artefacts.",
    "Open an existing agent project. Do not create, change or delete any project, solution or other resource.",
    "Start one Debug run of that agent in the cloud. If it needs input, give a simple valid input; if you cannot, try another agent. Wait until the run finishes.",
    "Save a screenshot of the finished run.",
    "Return signedIn, project (its name), debugFinished, output (the run's output or error text) and notes: anything that blocked you, such as a page that did not load or a request that failed.",
  ].join(" ");
}
