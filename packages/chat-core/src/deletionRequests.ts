/**
 * Deletion requests of images, runner builds and image definitions, shared by
 * the web and native clients.
 */

export type DeletionTargetKind =
  | "image"
  | "captured_image"
  | "assignment"
  | "definition";

interface DeletionTargetRef {
  target_type: string;
  target_id: string;
}

/** What a deletion target is called, e.g. "Delete this runner build?". */
export const DELETION_TARGET_LABELS: Record<DeletionTargetKind, string> = {
  image: "image version",
  captured_image: "captured image",
  assignment: "runner build",
  definition: "image definition",
};

const PHASE_LABELS: Record<string, string> = {
  intent: "Deletion requested",
  waiting_inventory: "Waiting for the runner",
  waiting_dependency: "Waiting until unused",
  executing: "Deleting…",
  reconfirmation_required: "Needs your confirmation",
  attention_required: "Needs attention",
  intervention: "Needs attention",
  completed: "Deleted",
  cancelled: "Cancelled",
  failed: "Failed",
};

/**
 * Phases after which a request no longer holds its target; mirrors `DONE` in
 * `backend/apps/runners/repositories/deletion_graph.py`.
 */
export const DONE_DELETION_PHASES: ReadonlySet<string> = new Set([
  "completed",
  "cancelled",
]);

/** Phases in which requesting again does something; otherwise a request is underway. */
export const REQUESTABLE_DELETION_PHASES: ReadonlySet<string> = new Set([
  "cancelled",
  "failed",
  "reconfirmation_required",
]);

export function isDeletionTargetKind(
  value: string,
): value is DeletionTargetKind {
  return Object.prototype.hasOwnProperty.call(DELETION_TARGET_LABELS, value);
}

/** "Waiting until unused" for "waiting_dependency"; unknown phases read as words. */
export function deletionPhaseLabel(phase: string): string {
  const label = PHASE_LABELS[phase];
  if (label) return label;
  const words = phase.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The target's request that is still underway, if any. */
export function activeDeletionRequest<
  R extends DeletionTargetRef & { phase: string },
>(requests: readonly R[], target: DeletionTargetRef): R | null {
  return (
    requests.find(
      (request) =>
        request.target_type === target.target_type &&
        request.target_id === target.target_id &&
        !DONE_DELETION_PHASES.has(request.phase),
    ) ?? null
  );
}
