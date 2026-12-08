import type { GitHubAssociation } from "@ctrlaltship/sdk/github";

/**
 * Repository participants whose reviews and comments workflows act on: owners, members, collaborators, and installed
 * GitHub Apps (restricted to `allowedApps` when the workflow names specific app slugs).
 */
export function isTrustedGitHubAuthor(association: GitHubAssociation, app: string | null, allowedApps?: readonly string[]): boolean {
  if (association === "owner" || association === "member" || association === "collaborator") return true;
  if (app === null) return false;
  return allowedApps ? allowedApps.includes(app) : true;
}
