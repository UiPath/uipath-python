import { ui, type WorkflowStepDetails } from "@ctrlaltship/sdk";
import { stripMarkdownCode } from "../../shared/plain-text.js";
import type { CombinedFinding } from "./model.js";
import type { FindingReproduction } from "./reproduction-model.js";
import { REPRODUCTION_WORDS } from "./reproduction-words.js";

export function describeReproductions(findings: readonly CombinedFinding[], reproductions: ReadonlyMap<string, FindingReproduction>): WorkflowStepDetails {
  const states = findings.map((finding) => reproductions.get(finding.id)?.state);
  const count = (state: string) => states.filter((entry) => entry === state).length;
  return {
    outcome: `${count("reproduced")} of ${findings.length} reproduced`,
    sections: [
      ui.table({
        title: "Reproductions",
        columns: [
          { id: "finding", label: "Finding" },
          { id: "state", label: "Result" },
          { id: "why", label: "Why" },
        ],
        emptyMessage: "No finding was reproduced.",
        rows: findings.map((finding) => {
          const reproduction = reproductions.get(finding.id);
          return {
            id: finding.id,
            cells: {
              finding: stripMarkdownCode(finding.title),
              state: reproduction ? REPRODUCTION_WORDS[reproduction.state] : "",
              why: stripMarkdownCode(reproduction?.why ?? ""),
            },
          };
        }),
      }),
    ],
  };
}
