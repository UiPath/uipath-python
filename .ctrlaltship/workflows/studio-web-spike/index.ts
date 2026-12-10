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
    `Use your browser. Open https://alpha.uipath.com/${org}/studio_/ and sign in. The account for this alpha test is in ${UIPATH_ACCOUNT_FILE}, as lines of NAME=value: UIPATH_SIGN_IN_EMAIL and UIPATH_SIGN_IN_PASSWORD. Read the file once, type the values into the sign-in form, and never print, repeat, save or write the password anywhere else, including your answer, notes and screenshots. If an organization picker shows, pick ${org}.`,
    "Open an existing agent project. Do not create, change or delete any project, solution or other resource.",
    "Start one Debug run of that agent in the cloud. If it needs input, give a simple valid input; if you cannot, try another agent. Wait until the run finishes.",
    "Save a screenshot of the finished run in your folder for artefacts.",
    "Return signedIn, project (its name), debugFinished, output (the run's output or error text) and notes: anything that blocked you, such as a page that did not load or a request that failed.",
  ].join(" ");
}
