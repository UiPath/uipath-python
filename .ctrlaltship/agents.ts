import { defineAgent } from "@ctrlaltship/sdk";

/** Every coding agent these workflows run: its coding tool, model, effort and access. Use models your installation supports. */
export const investigator = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "read-only" });
export const reviewers = [
  { id: "architecture", profile: investigator },
  { id: "correctness", profile: defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "read-only" }) },
];

/** Optional specialist pass for pull request reviews when the coordinator asks for dedicated security scrutiny. */
export const securityReviewer = defineAgent({ harness: "codex", model: "gpt-6.1-sol", effort: "high", access: "read-only" });

/**
 * Ask an agent's investigator, the one its workflow always runs: Claude Code on Opus 5.5 at high effort, with its tool's
 * full powers, so it may install, build and run the tests to check what it finds. It works on a snapshot of the source:
 * whatever it changes is put back, and none of it is kept.
 */
export const questionInvestigator = defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "write" });

/** The reproducer: `questionInvestigator`, run in the `uipath` container environment where a real `uipath run` signs in with a stand-in. */
export const reproducer = defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "write", environment: "uipath" });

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
export const studioWebTester = defineAgent({ harness: "claude-code", model: "opus", effort: "high", access: "write", environment: "uipath" });
