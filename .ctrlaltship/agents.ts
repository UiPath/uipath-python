import { defineAgent } from "@ctrlaltship/sdk";

/** Every coding agent these workflows run: its coding tool, model, effort and access. Use models your installation supports. */
export const investigator = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "read-only" });
export const reviewers = [
  { id: "architecture", profile: investigator },
  { id: "correctness", profile: investigator },
];

/** Optional specialist pass for pull request reviews when the coordinator asks for dedicated security scrutiny. */
export const securityReviewer = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "read-only" });

export const questionInvestigator = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "write" });
export const reproducer = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "write", environment: "uipath" });

/**
 * Development's builder changes files. Its tester runs and builds the product with its tool's full powers and a browser
 * for screenshots; it works on the handed-over snapshot, so any source change it makes is put back.
 */
export const builder = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "write" });
export const tester = defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "write", browser: true });

/** Pull request follow-up's builder answers review feedback on the pull request's own branch. */
export const followUpBuilder = defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "write" });

/** Work as a crew: a read-only lead starts builders in their own copies and read-only reviewers on snapshots. */
export const lead = defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "read-only" });
export const crewBuilder = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "write" });
export const crewReviewer = defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "read-only" });

/** The Studio Web tester: the reproducer that drives its own signed-in browser, for findings a person would check in Studio Web. */
export const studioWebTester = reproducer;
