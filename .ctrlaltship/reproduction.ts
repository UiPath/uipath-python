export const UIPATH_ENVIRONMENT = "uipath";

export const LLM_CLIENT_FIX = "uipath-llm-client @ git+https://github.com/UiPath/uipath-llm-client-python@5bf6228243b1cd8428ec75eb67162310ef6d3a1d";

export const UIPATH_REPRODUCTION_INSTRUCTIONS = [
  "The UiPath CLI is signed in to an alpha test account for reproductions: .env and .uipath/ in your working copy's root hold the login. uipath reads them from the folder it runs in, so copy both to that folder first.",
  `A real UiPath agent run is allowed when the finding needs one: run the example closest to the change, for example uv run --directory examples/calculator --with "${LLM_CLIENT_FIX}" uipath run agent.json '{"a":5,"b":3,"operator":"+"}'.`,
  "Temporary: the --with override makes the model client honour the sandbox proxy. Without it a model call fails with a name-resolution Connection error. Drop it once uipath-llm-client releases that fix.",
  "Keep real runs few: one on the head, and one with the finding's fix if the run's output must differ.",
].join(" ");

export const NO_UIPATH_INSTRUCTIONS =
  "A real uipath run is not available for this pull request: write and run unit tests only. A finding that needs a real run gets verdict could-not-run, with that reason in notes.";

/** For a trusted pull request when the UiPath sign-in failed. */
export function uipathUnavailableInstructions(reason: string): string {
  return `A real uipath run is not available: ${reason} Write and run unit tests only. A finding that needs a real run gets verdict could-not-run, with that reason in notes.`;
}
