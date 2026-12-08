import { z } from "zod";

const RepositoryRelativePath = z
  .string()
  .min(1)
  .max(300)
  .refine((path) => !path.startsWith("/") && !path.includes("\0") && !path.split(/[\\/]/).includes(".."), "Name a file inside the repository.");

export const ReproducerOutputSchema = z.object({
  testFile: RepositoryRelativePath,
  argv: z.array(z.string().max(500)).min(1).max(30),
  verdict: z.enum(["reproduced", "not-reproduced", "could-not-run"]),
  expectedFailure: z.string().trim().max(300).nullable().default(null),
  notes: z.string().max(500).default(""),
});
export type ReproducerOutput = z.infer<typeof ReproducerOutputSchema>;

/** Where a finding stands after its reproduction attempt; only `not-validated` is an unknown. */
export type ReproductionState = "reproduced" | "not-reproduced" | "not-validated";

/** What the workflow settled about one finding's reproduction, kept on the finding. */
export interface FindingReproduction {
  readonly state: ReproductionState;
  readonly why: string;
  readonly testFile: string | null;
  readonly testCode: string | null;
}
