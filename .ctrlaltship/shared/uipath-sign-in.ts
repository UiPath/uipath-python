import { commands, type Workspace, type WorkflowContext } from "@ctrlaltship/sdk";
import { UIPATH_ENVIRONMENT } from "../reproduction.js";
import { readUipathAccount, UIPATH_ACCOUNT_CONNECTION, type UipathAccount } from "./uipath-account.js";

export type UipathSignIn = { readonly signedIn: true; readonly account: UipathAccount } | { readonly signedIn: false; readonly reason: string };

/** Signs the UiPath CLI in with the reproduction account: `.env` and `.uipath/` in `directory` of the workspace. */
export async function uipathSignIn(ctx: WorkflowContext, workspace: Workspace, directory = ".", stepPrefix = ""): Promise<UipathSignIn> {
  const account = await ctx.settle(`${stepPrefix}uipath-account`, readUipathAccount({ connection: UIPATH_ACCOUNT_CONNECTION }), { hidden: true });
  if (account.status === "failed") return { signedIn: false, reason: account.message };
  const run = await ctx.settle(
    `${stepPrefix}uipath-sign-in`,
    commands.run({
      workspace,
      argv: ["node", "{definition}/.ctrlaltship/shared/uipath-sign-in.mjs", "--directory", directory],
      environment: UIPATH_ENVIRONMENT,
      env: account.value,
      timeoutSeconds: 900,
    }),
    { display: { title: "Sign in to UiPath", detail: "Sign the UiPath CLI in with the reproduction account." } },
  );
  if (run.status === "failed") return { signedIn: false, reason: run.message };
  if (!run.value.ok) return { signedIn: false, reason: `UiPath sign-in failed: ${run.value.output.slice(-300)}` };
  return { signedIn: true, account: account.value };
}
