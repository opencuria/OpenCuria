import { type WorkspaceAccessInput, workspaceAllows } from "./workspaceAccess";

/** Minimal inputs used by chat workspace readiness selectors. */
export interface WorkspaceReadinessInput extends WorkspaceAccessInput {
  status: string;
  runner_online: boolean;
  active_operation?: string | null;
  intervention_required?: boolean;
}

/**
 * Whether a workspace can accept chat prompts given access, runtime and
 * transition state; workspaces shared for previews only never do.
 */
export function isWorkspaceReadyForChat(
  workspace: WorkspaceReadinessInput,
  transitioning = false,
): boolean {
  return (
    workspaceAllows(workspace, "use") &&
    workspace.status === "running" &&
    workspace.runner_online &&
    !workspace.active_operation &&
    !workspace.intervention_required &&
    !transitioning
  );
}
