import { z } from "zod";

/** A builder's commit for the whole change so far: what a person receives when it is delivered. */
export const Commit = z.object({
  subject: z
    .string()
    .trim()
    .min(1)
    .max(72)
    .regex(/^[^\n\r]*[^.\n\r]$/, "One line, without a full stop at the end."),
  body: z.string().trim().min(1).max(4000),
});
export type Commit = z.infer<typeof Commit>;

/** How a builder is told to write the commit for `change`, as the last sentences of its instructions. */
export function writeTheCommit(change: string): string {
  return `Then write the commit for ${change} as you would for a teammate: a subject of at most 72 characters in the imperative mood, without a full stop at the end, and a body that says what changed and why in plain sentences. If git log shows the repository's own commit style, follow it. Return that subject and body; do not commit yourself.`;
}

/** How a builder is told to write the commit for its whole change so far. */
export const WRITE_THE_COMMIT = writeTheCommit("the whole change so far");

/** The commit's message as Git keeps it: the subject, a blank line, the body. */
export function commitMessage(commit: Commit): string {
  return `${commit.subject}\n\n${commit.body}`;
}
