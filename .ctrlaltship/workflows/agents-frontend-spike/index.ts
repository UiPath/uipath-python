import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";

const AGENTS_REPOSITORY = "UiPath/Agents";

const PROBE = [
  "set +e",
  "export NODE_USE_ENV_PROXY=1 CI=1",
  "mkdir -p /tmp/bin && corepack enable --install-directory /tmp/bin && export PATH=/tmp/bin:$PATH",
  "pnpm config set --location=user '//npm.pkg.github.com/:_authToken' \"$GH_NPM_REGISTRY_TOKEN\" && pnpm config set --location=user '@uipath:registry' https://npm.pkg.github.com/",
  "t() { s=$(date +%s); \"$@\"; echo \"exit=$? seconds=$(( $(date +%s) - s ))\"; }",
  "echo '--- pnpm install'; cd frontend-sw; t pnpm install --frozen-lockfile --reporter=append-only 2>&1 | tail -15",
  "echo '--- build packages'; t env -u CI pnpm run build:packages 2>&1 | tail -15",
  "echo '--- dev server'; (pnpm run dev > /tmp/dev.log 2>&1 &)",
  "s=$(date +%s); for i in $(seq 1 120); do c=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5101/remoteEntry.js); [ \"$c\" = 200 ] && break; sleep 5; done; echo \"remoteEntry http=$c seconds=$(( $(date +%s) - s ))\"",
  "tail -12 /tmp/dev.log",
].join("\n");

export const agentsFrontendSpike = defineWorkflow({
  id: "agents-frontend-spike",
  display: { title: "Agents frontend spike", detail: "Installs and starts the Agents frontend in the uipath container environment." },
  inputs: z.object({ agentsBranch: z.string().default("main"), npmToken: z.string().default("") }),
  needs: { connections: ["github"], environments: [UIPATH_ENVIRONMENT] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const { workspace } = await ctx.step("agents", repository.checkout({ repository: AGENTS_REPOSITORY, revision: { branch: input.agentsBranch }, access: "write" }));
    const probe = await ctx.settle("probe", commands.run({ workspace, argv: ["sh", "-c", PROBE], environment: UIPATH_ENVIRONMENT, env: { GH_NPM_REGISTRY_TOKEN: input.npmToken }, timeoutSeconds: 2400 }));
    if (probe.status === "failed") return { status: probe.status, message: probe.message };
    return { status: probe.status, ok: probe.value.ok, exit: probe.value.execution.exit.code ?? null, output: probe.value.output.slice(-4000) };
  },
});
