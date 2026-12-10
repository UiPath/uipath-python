import { defineProject } from "@ctrlaltship/sdk";
import { uipathSmoke } from "./workflows/uipath-smoke/index.js";
import { reviewPullRequest } from "./workflows/pull-request-review/index.js";
import { multiRepoSpike } from "./workflows/multi-repo-spike/index.js";

export default defineProject({
  id: "uipath-python",
  defaultWorkflow: reviewPullRequest.id,
  workflows: [reviewPullRequest, uipathSmoke, multiRepoSpike],
  triggers: [],
});
