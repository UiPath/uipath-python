export const UIPATH_ENVIRONMENT = "uipath";

export const LLM_CLIENT_FIX = "uipath-llm-client @ git+https://github.com/UiPath/uipath-llm-client-python@5bf6228243b1cd8428ec75eb67162310ef6d3a1d";

export const UIPATH_ENV: Record<string, string> = {
  UIPATH_URL: "https://alpha.uipath.com/unifiedruntimedogfooding/DefaultTenant",
  UIPATH_ORGANIZATION_ID: "cd76b364-4e42-4f47-97c2-1223ae385b5b",
  UIPATH_TENANT_ID: "7aad01bf-02cb-4e32-9d2e-3ce6b7b7f3e9",
};

const ENV_ASSIGNMENTS = Object.entries(UIPATH_ENV)
  .map(([name, value]) => `${name}=${value}`)
  .join(" ");

export const UIPATH_REPRODUCTION_INSTRUCTIONS = [
  `A real UiPath agent run is allowed when the finding needs one: run the example closest to the change, for example uv run --directory examples/calculator --with "${LLM_CLIENT_FIX}" uipath run agent.json '{"a":5,"b":3,"operator":"+"}'.`,
  "Temporary: the --with override makes the model client honour the sandbox proxy. Without it a model call fails with a name-resolution Connection error. Drop it once uipath-llm-client releases that fix.",
  `Start such a run with these values, written in the argument array as env ${ENV_ASSIGNMENTS} uv run …; the workflow sets them again when it runs your arguments.`,
  "UIPATH_ACCESS_TOKEN already holds a stand-in that the sandbox swaps for a real login, only for the paths the sandbox allows. Never print it, write it to a file or change it.",
  "A refused request returns a message that names the rule. Report a refusal as could-not-run, with the refused path in notes.",
  "Keep real runs few: one on the head, and one with the finding's fix if the run's output must differ.",
].join(" ");

export const NO_UIPATH_INSTRUCTIONS =
  "A real uipath run is not available for this pull request: write and run unit tests only. A finding that needs a real run gets verdict could-not-run, with that reason in notes.";

/** For a trusted pull request when UiPath did not accept the runner's login. */
export function uipathUnavailableInstructions(reason: string): string {
  return `A real uipath run is not available: ${reason} Write and run unit tests only. A finding that needs a real run gets verdict could-not-run, with that reason in notes.`;
}
