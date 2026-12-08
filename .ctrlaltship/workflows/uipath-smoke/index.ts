import { z } from "zod";
import { commands, defineWorkflow, repository, TASK_REPOSITORY } from "@ctrlaltship/sdk";
import { UIPATH_ENV, UIPATH_ENVIRONMENT } from "../../reproduction.js";

const PROBE = "import logging,sys,json\nimport uipath.llm_client.utils.exceptions as ex\norig=ex.as_uipath_error\ndef patched(exc):\n    x=exc\n    seen=0\n    while x is not None and seen<8:\n        print('CAUSE',type(x).__module__+'.'+type(x).__name__,str(x)[:240].replace('\\\\n',' '),file=sys.stderr)\n        x=x.__cause__ or x.__context__\n        seen+=1\n    return orig(exc)\nex.as_uipath_error=patched\nsys.argv=['uipath','run','agent.json',json.dumps({'a':5,'b':3,'operator':'+'})]\nfrom uipath._cli import cli\ncli()";
const REPOSITORY = "UiPath/uipath-agents-python";

export const uipathSmoke = defineWorkflow({
  id: "uipath-smoke",
  display: { title: "UiPath smoke test", detail: "Runs the calculator example with uipath run in the uipath container environment." },
  inputs: z.object({ connection: z.string().default("github"), askFirst: z.boolean().default(false) }),
  needs: { connections: ["github"], environments: [UIPATH_ENVIRONMENT] },
  async run(ctx, input) {
    await ctx.step("product", repository.checkout({ repository: TASK_REPOSITORY, revision: { branch: "ctrlaltship/review-experiment" }, access: "read-only" }), { hidden: true });
    const checkout = repository.checkout({ repository: REPOSITORY, revision: { branch: "main" }, access: "write" });
    const { workspace } = await ctx.step("source", checkout);
    const run = (name: string, argv: string[], env: Record<string, string> = {}) =>
      ctx.settle(name, commands.run({ workspace, argv, environment: UIPATH_ENVIRONMENT, env, timeoutSeconds: 900 }));
    if (input.askFirst) {
      await run("open-sandbox", ["true"]);
      await ctx.approval("allow-uipath", {
        title: "Allow the uipath service in the Inbox, then continue",
        output: z.object({ action: z.literal("continue") }).meta({ title: "Continue" }),
      });
    }
    const tokenShape = await run("token-shape", [
      "python3",
      "-c",
      "import os;t=os.environ.get('UIPATH_ACCESS_TOKEN','');print('set' if t else 'unset', 'dots', t.count('.'), 'len', len(t))",
    ]);
    const probe = await run(
      "probe",
      [
        "python3",
        "-c",
        "import os,urllib.request as u\nfor k in ('HTTPS_PROXY','https_proxy','SSL_CERT_FILE','REQUESTS_CA_BUNDLE'):print(k,'set' if os.environ.get(k) else 'unset')\nr=u.Request(os.environ['UIPATH_URL'].rsplit('/',0)[0]+'/agenthub_/llm/api/discovery',headers={'Authorization':'Bearer '+os.environ.get('UIPATH_ACCESS_TOKEN','')})\ntry:\n print(u.urlopen(r,timeout=30).status)\nexcept Exception as e:\n print('ERR',type(e).__name__,getattr(e,'code',''),dict(getattr(e,'headers',{}) or {}).get('server'),(e.read()[:400] if hasattr(e,'read') else str(e)[:300]))",
      ],
      UIPATH_ENV,
    );
    const sync = await run("sync", ["uv", "sync", "--frozen"]);
    const agent = await run(
      "run-agent",
      ["uv", "run", "--directory", "examples/calculator", "uipath", "run", "agent.json", '{"a":5,"b":3,"operator":"+"}'],
      UIPATH_ENV,
    );
    const debug = await run(
      "run-agent-debug",
      ["sh", "-c", "uv run --directory examples/calculator python -c \"$PROBE\" 2>&1 | grep -E 'CAUSE|HTTP Request' | grep -v -E 'automationtracker|Traces/v3|featureFlags' | cut -c1-320 | head -40"],
      { ...UIPATH_ENV, PROBE: PROBE },
    );
    return { debug: debug.status, probe: probe.status, tokenShape: tokenShape.status, sync: sync.status, agent: agent.status };
  },
});
