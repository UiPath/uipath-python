import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";

const AGENTS_REPOSITORY = "UiPath/Agents";

const PROBE = [
  "set +e",
  "cd frontend-sw",
  "node -v",
  "t() { s=$(date +%s); \"$@\"; echo \"exit=$? seconds=$(( $(date +%s) - s ))\"; }",
  "echo '--- public npm'; t curl -s -o /dev/null -w 'http=%{http_code} time=%{time_total}\\n' https://registry.npmjs.org/react",
  "echo '--- github packages'; t curl -s -o /dev/null -w 'http=%{http_code}\\n' https://npm.pkg.github.com/@uipath%2fapollo-core",
  "echo '--- pnpm install'; export CI=1; t corepack pnpm install --frozen-lockfile --reporter=append-only 2>&1 | tail -25",
].join("\n");

export const agentsFrontendSpike = defineWorkflow({
  id: "agents-frontend-spike",
  display: { title: "Agents frontend spike", detail: "Installs and starts the Agents frontend in the uipath container environment." },
  inputs: z.object({ agentsBranch: z.string().default("main") }),
  needs: { connections: ["github"], environments: [UIPATH_ENVIRONMENT] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const { workspace } = await ctx.step("agents", repository.checkout({ repository: AGENTS_REPOSITORY, revision: { branch: input.agentsBranch }, access: "write" }));
    const probe = await ctx.settle("probe", commands.run({ workspace, argv: ["sh", "-c", PROBE], environment: UIPATH_ENVIRONMENT, timeoutSeconds: 1500 }));
    if (probe.status === "failed") return { status: probe.status, message: probe.message };
    return { status: probe.status, ok: probe.value.ok, exit: probe.value.execution.exit.code ?? null, output: probe.value.output.slice(-4000) };
  },
});
