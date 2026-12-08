import { repository, type WorkflowContext } from "@ctrlaltship/sdk";
import { GitHubRepositorySchema } from "@ctrlaltship/sdk/github";

export interface ResolvedGitHubRepository {
  readonly productId: string;
  readonly repository: string;
  readonly repositorySlug: string;
  readonly defaultBranch: string;
}

/** Resolve a repository input (`owner/name`, GitHub URL, product ID, or the task's product when omitted) to its canonical `owner/name` slug and default branch. */
export async function resolveGitHubRepositoryInfo(ctx: WorkflowContext, repositoryInput?: string): Promise<ResolvedGitHubRepository> {
  const described = await ctx.step("product", repository.describe({ repository: repositoryInput }), { hidden: true });
  const direct = repositoryInput ? GitHubRepositorySchema.safeParse(repositoryInput) : undefined;
  if (direct?.success) {
    return {
      productId: described.repository,
      repository: repositoryInput ?? described.repository,
      repositorySlug: direct.data,
      defaultBranch: described.defaultBranch,
    };
  }
  if (!described.remote) throw new Error("This product has no remote address, so it has no GitHub pull requests.");
  return {
    productId: described.repository,
    repository: repositoryInput ?? described.repository,
    repositorySlug: GitHubRepositorySchema.parse(described.remote),
    defaultBranch: described.defaultBranch,
  };
}

/** Resolve a repository input (`owner/name`, GitHub URL, product ID, or the task's product when omitted) to its canonical `owner/name` slug. */
export async function resolveGitHubRepositorySlug(ctx: WorkflowContext, repositoryInput?: string): Promise<string> {
  if (repositoryInput) {
    const direct = GitHubRepositorySchema.safeParse(repositoryInput);
    if (direct.success) return direct.data;
  }
  const described = await ctx.step("product", repository.describe({ repository: repositoryInput }), { hidden: true });
  if (!described.remote) throw new Error("This product has no remote address, so it has no GitHub pull requests.");
  return GitHubRepositorySchema.parse(described.remote);
}
