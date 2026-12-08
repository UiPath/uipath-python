import { ui, type Workspace, type WorkflowStepDetails } from "@ctrlaltship/sdk";

/** Shared repository policy for explaining checkout evidence in these example workflows. */
export function describeSource(repository: string, revision: string, workspace: Workspace): WorkflowStepDetails {
  return {
    outcome: "Workspace ready",
    transition: { label: "source ready", tone: "on" },
    sections: [
      ui.facts("Starting source", [
        { label: "Repository", value: repository },
        { label: "Requested revision", value: revision },
        { label: "Checked-out commit", value: workspace.commit?.slice(0, 12) ?? "Not recorded" },
      ]),
    ],
  };
}
