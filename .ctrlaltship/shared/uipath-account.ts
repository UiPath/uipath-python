import { z } from "zod";
import { connectionCapability, defineOperation } from "@ctrlaltship/sdk";

/** The runner's connection whose values are the reproduction account: an alpha-only account, safe inside sandboxes. */
export const UIPATH_ACCOUNT_CONNECTION = "uipath-e2e";

const AccountSchema = z.object({
  UIPATH_SIGN_IN_EMAIL: z.string().min(1),
  UIPATH_SIGN_IN_PASSWORD: z.string().min(1),
  UIPATH_SIGN_IN_ORG: z.string().min(1),
});
export type UipathAccount = z.infer<typeof AccountSchema>;

export const readUipathAccount = defineOperation({
  id: "uipath.readAccount",
  input: z.object({ connection: z.string() }),
  output: AccountSchema,
  recovery: "repeatable",
  requires: (input) => [connectionCapability(input.connection)],
  async execute(context, input) {
    return AccountSchema.parse(await context.service(input.connection).values());
  },
});
