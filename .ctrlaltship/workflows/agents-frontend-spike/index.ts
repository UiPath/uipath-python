import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { UIPATH_ENVIRONMENT } from "../../reproduction.js";

const AGENTS_REPOSITORY = "UiPath/Agents";

const PROBE = [
  "set +e",
  "export NODE_USE_ENV_PROXY=1 CI=1",
  "R=/tmp/probe; mkdir -p $R; S=$(date +%s)",
  "npm install --prefix /tmp/pnpm-bin pnpm@10.34.1 --silent > $R/pnpm-install.log 2>&1; export PATH=/tmp/pnpm-bin/node_modules/.bin:$PATH",
  "printf '%s\\n' '//npm.pkg.github.com/:_authToken=${GH_NPM_REGISTRY_TOKEN}' > $HOME/.npmrc",
  "df -h /tmp /ctrlaltship/work > $R/df-before.log 2>&1",
  "export npm_config_store_dir=/tmp/pnpm-store",
  "cd frontend-sw",
  "t() { n=$1; shift; s=$(date +%s); \"$@\" > $R/$n.log 2>&1; echo \"$n exit=$? seconds=$(( $(date +%s) - s ))\" >> $R/summary.log; }",
  "for d in . ../packages/*; do echo \"pnpm in $d: $(cd $d && pnpm -v)\" >> $R/summary.log; done",
  "t install pnpm install --frozen-lockfile --reporter=append-only",
  "t build-packages pnpm run build:packages",
  "(pnpm run dev > $R/dev.log 2>&1 &)",
  "s=$(date +%s); for i in $(seq 1 120); do c=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5101/remoteEntry.js); [ \"$c\" = 200 ] && break; sleep 5; done; echo \"remoteEntry http=$c seconds=$(( $(date +%s) - s ))\" >> $R/summary.log",
  "sleep 90",
  "df -h /tmp /ctrlaltship/work > $R/df-after.log 2>&1",
  "echo '=== install tail'; tail -4 $R/install.log; echo '=== build-packages tail'; tail -12 $R/build-packages.log; echo '=== dev log tail'; tail -15 $R/dev.log; echo '=== errors in dev log'; grep -c -i 'error' $R/dev.log; echo '=== disk'; cat $R/df-before.log $R/df-after.log; echo '=== summary'; cat $R/summary.log",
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
