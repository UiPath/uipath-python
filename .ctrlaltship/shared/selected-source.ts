import {
  type RepositoryDescription,
  type RepositoryRevision,
  repository,
  type TaskRepositoryChoice,
  ui,
  type Workspace,
  type WorkflowStepDetails,
} from "@ctrlaltship/sdk";
import { type GitHubPullRequest, github } from "@ctrlaltship/sdk/github";
import type { WorkflowContext } from "@ctrlaltship/sdk";
import { describeSource } from "./source-presentation.js";

export interface SelectedSource {
  workspace: Workspace;
  product: RepositoryDescription;
  label: string;
  branch: string;
  pullRequest: GitHubPullRequest | null;
}
interface SelectedRevision {
  revision: RepositoryRevision;
  expectedCommit: string | null;
  label: string;
  branch: string;
  pullRequest: GitHubPullRequest | null;
}

/** A pull request a workflow's own input names, and the connection that reads it. */
interface NamedPullRequest {
  number: number;
  connection: string;
}

/** This repository's policy: work from the named pull request's exact head when there is one, else from the selected branch. */
export async function selectedSource(
  ctx: WorkflowContext,
  input: { choice: TaskRepositoryChoice; access: "read-only" | "write"; pullRequest?: NamedPullRequest | undefined },
): Promise<SelectedSource> {
  const product = await ctx.step("repository", repository.describe({ repository: input.choice.productId }), { hidden: true });
  const selected = input.pullRequest ? await pullRequestRevision(ctx, input.choice, input.pullRequest, product) : branchRevision(input.choice, product);
  const checkout = repository.checkout({
    repository: input.choice.productId,
    revision: selected.revision,
    expectedCommit: selected.expectedCommit,
    access: input.access,
  });
  const { workspace } = await ctx.step("checkout", checkout, {
    display: { title: "Prepare source", detail: "Prepare the selected source in an isolated task workspace." },
    explain: (prepared) => describeSource(product.remote ?? product.name, selected.label, prepared.workspace),
  });
  return { workspace, product, label: selected.label, branch: selected.branch, pullRequest: selected.pullRequest };
}

/** The branch the task chose to start from, or the repository's default branch. */
function branchRevision(choice: TaskRepositoryChoice, product: RepositoryDescription): SelectedRevision {
  const branch = choice.startFrom.kind === "branch" ? choice.startFrom.name : product.defaultBranch;
  return { revision: { branch }, expectedCommit: null, label: branch, branch, pullRequest: null };
}

/** The named pull request's exact head, read through GitHub. It is the one starting point: a chosen branch as well is refused. */
async function pullRequestRevision(
  ctx: WorkflowContext,
  choice: TaskRepositoryChoice,
  named: NamedPullRequest,
  product: RepositoryDescription,
): Promise<SelectedRevision> {
  if (choice.startFrom.kind === "branch") throw new Error("Start from the default branch when you name a pull request: the work starts from its head.");
  if (!product.remote) throw new Error("This product has no remote address, so it has no pull requests to start from.");
  const pr = await ctx.step("pull-request", github.readPullRequest({ connection: named.connection, repository: product.remote, pullRequest: named.number }), {
    display: { title: "Read pull request", detail: "Resolve the selected pull request and record its exact head commit." },
    explain: describePullRequest,
  });
  if (pr.state !== "open" || pr.merged || !pr.head.repository) throw new Error("Choose an open pull request with an available source repository.");
  return {
    revision: { ref: `refs/pull/${pr.number}/head` },
    expectedCommit: pr.head.commit,
    label: `PR #${pr.number}: ${pr.title}`,
    branch: pr.head.branch,
    pullRequest: pr,
  };
}

function describePullRequest(request: GitHubPullRequest): WorkflowStepDetails {
  return {
    outcome: `Pull request #${request.number} is ${request.state}`,
    sections: [
      ui.facts("Pull request", [
        { label: "Title", value: request.title },
        { label: "Source", value: request.head.repository ?? "Source repository unavailable" },
        { label: "Head branch", value: request.head.branch },
        { label: "Head commit", value: request.head.commit },
        { label: "Base branch", value: request.base.branch },
      ]),
    ],
  };
}
