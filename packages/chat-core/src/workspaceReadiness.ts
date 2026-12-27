import { type WorkspaceAccessInput, workspaceAllows } from "./workspaceAccess";

/** Minimal inputs used by chat workspace readiness selectors. */
export interface WorkspaceReadinessInput extends WorkspaceAccessInput {
  status: string;
  runner_online: boolean;
  active_operation?: string | null;
  intervention_required?: boolean;
}

/**
 * Whether a workspace runs for its user, also while its runner is away, such
 * as for an update; workspaces shared for previews only never do.
 */
export function isWorkspaceRunning(
  workspace: WorkspaceReadinessInput,
  transitioning = false,
): boolean {
  return (
    workspaceAllows(workspace, "use") &&
    workspace.status === "running" &&
    !workspace.active_operation &&
    !workspace.intervention_required &&
    !transitioning
  );
}

/** Whether a workspace can take a chat prompt right now. */
export function isWorkspaceReadyForChat(
  workspace: WorkspaceReadinessInput,
  transitioning = false,
): boolean {
  return (
    workspace.runner_online && isWorkspaceRunning(workspace, transitioning)
  );
}
