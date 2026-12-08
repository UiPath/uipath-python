import type { StageDeclaration, WorkflowContext, WorkflowDisplay } from "@ctrlaltship/sdk";

/**
 * One declared stage as one Flow box, with the work inside folded into it. The Flow shows a declared stage as upcoming
 * until the `ctx.stage` with its id starts.
 */
export function inStage<T>(ctx: WorkflowContext, stage: StageDeclaration, body: (ctx: WorkflowContext) => Promise<T>): Promise<T> {
  return ctx.stage(stage.id, boxOf(stage), body);
}

/** The same box as one round of a loop: the Flow draws each round's box apart. */
export function inRound<T>(ctx: WorkflowContext, stage: StageDeclaration, round: number, body: (ctx: WorkflowContext) => Promise<T>): Promise<T> {
  return ctx.stage(stage.id, { ...boxOf(stage), round }, body);
}

function boxOf({ title, detail }: StageDeclaration): WorkflowDisplay {
  return { title, ...(detail ? { detail } : {}), group: true };
}
