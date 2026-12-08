import type { GitHubAssociation } from "@ctrlaltship/sdk/github";
import { isTrustedGitHubAuthor } from "./trusted-github-author.js";

export interface ReproductionSource {
  readonly baseRepository: string;
  readonly headRepository: string | null;
  readonly authorAssociation: GitHubAssociation;
}

/** Only a same-repository pull request from an owner, member or collaborator may reproduce in the uipath container. */
export function mayUseUipath({ baseRepository, headRepository, authorAssociation }: ReproductionSource): boolean {
  if (headRepository === null || headRepository.toLowerCase() !== baseRepository.toLowerCase()) return false;
  return isTrustedGitHubAuthor(authorAssociation, null);
}
