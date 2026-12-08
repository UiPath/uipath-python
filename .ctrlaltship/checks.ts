import { z } from "zod";
import { EnvironmentNameSchema } from "@ctrlaltship/sdk";
import { TestReportFormatSchema } from "@ctrlaltship/sdk/test-reports";

const Argv = z.array(z.string()).min(1).max(100);

export const CheckDefinition = z.object({
  id: z.string().min(1).max(80),
  prepare: z.array(Argv).max(12).default([]),
  argv: Argv,
  environment: EnvironmentNameSchema.nullable().default(null),
  report: z.object({ file: z.string().min(1).max(100), format: TestReportFormatSchema }).optional(),
});

export const productChecks: z.infer<typeof CheckDefinition>[] = [
  {
    id: "uipath-tests",
    prepare: [["uv", "sync", "--directory", "packages/uipath", "--all-extras"]],
    argv: ["uv", "run", "--directory", "packages/uipath", "pytest", "-q"],
    environment: null,
  },
];
