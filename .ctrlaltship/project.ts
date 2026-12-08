import { defineProject } from "@ctrlaltship/sdk";
import { reviewPullRequest } from "./workflows/pull-request-review/index.js";

export default defineProject({
  id: "uipath-python",
  defaultWorkflow: reviewPullRequest.id,
  workflows: [reviewPullRequest],
  triggers: [],
});
