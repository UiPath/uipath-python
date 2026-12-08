// Reads the reproducer's test file through the runner's confined worktree read: a path or link that leads outside the
// task's own folders is refused, so only the copy's own file can reach the posted review.
import { z } from "zod";
import { defineOperation, WorkspaceSchema } from "@ctrlaltship/sdk";
import { MAX_POSTED_TEST_CHARS } from "./reproduction-words.js";

export const readReproducerTest = defineOperation({
  id: "pull-request-review.readReproducerTest",
  input: z.object({ workspace: WorkspaceSchema, path: z.string().min(1).max(300) }),
  output: z.object({
    code: z
      .string()
      .max(MAX_POSTED_TEST_CHARS + 1)
      .nullable(),
    length: z.number().int().nonnegative(),
  }),
  recovery: "repeatable",
  async execute(context, { workspace, path }) {
    try {
      const text = await context.readWorktreeFile({ workspace, path });
      return { code: text.slice(0, MAX_POSTED_TEST_CHARS + 1), length: text.length };
    } catch (error) {
      context.signal.throwIfAborted();
      if (error instanceof Error && error.name === "AbortError") throw error;
      return { code: null, length: 0 };
    }
  },
});
