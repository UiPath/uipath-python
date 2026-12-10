import { defineProject } from "@ctrlaltship/sdk";
import { uipathSmoke } from "./workflows/uipath-smoke/index.js";
import { reviewPullRequest } from "./workflows/pull-request-review/index.js";
import { multiRepoSpike } from "./workflows/multi-repo-spike/index.js";
import { studioWebSpike } from "./workflows/studio-web-spike/index.js";
import { agentsFrontendSpike } from "./workflows/agents-frontend-spike/index.js";

export default defineProject({
  id: "uipath-python",
  defaultWorkflow: reviewPullRequest.id,
  workflows: [reviewPullRequest, uipathSmoke, multiRepoSpike, studioWebSpike, agentsFrontendSpike],
  triggers: [],
});
