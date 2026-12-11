import { commands, type Workspace, type WorkflowContext } from "@ctrlaltship/sdk";
import { UIPATH_ENVIRONMENT } from "../reproduction.js";
import { readUipathAccount, UIPATH_ACCOUNT_CONNECTION } from "./uipath-account.js";

/** Where the account file is, relative to the workspace. Git ignores `.uipath`. */
export const UIPATH_ACCOUNT_FILE = ".uipath/account.env";

export type UipathAccountFile = { readonly written: true; readonly org: string } | { readonly written: false; readonly reason: string };

/** Writes the reproduction account to `UIPATH_ACCOUNT_FILE` in the workspace, so instructions name the file and not the values. */
export async function writeUipathAccountFile(ctx: WorkflowContext, workspace: Workspace, stepPrefix = ""): Promise<UipathAccountFile> {
  const account = await ctx.settle(`${stepPrefix}uipath-account`, readUipathAccount({ connection: UIPATH_ACCOUNT_CONNECTION }), { hidden: true });
  if (account.status === "failed") return { written: false, reason: account.message };
  const run = await ctx.settle(
    `${stepPrefix}uipath-account-file`,
    commands.run({
      workspace,
      argv: ["node", "{definition}/.ctrlaltship/shared/uipath-account-file.mjs"],
      environment: UIPATH_ENVIRONMENT,
      env: account.value,
      timeoutSeconds: 60,
    }),
    { display: { title: "Save the UiPath account", detail: "Write the reproduction account to an ignored file in the working copy." } },
  );
  if (run.status === "failed") return { written: false, reason: run.message };
  if (!run.value.ok) return { written: false, reason: `Writing the account file failed: ${run.value.output.slice(-300)}` };
  return { written: true, org: account.value.UIPATH_SIGN_IN_ORG };
}
