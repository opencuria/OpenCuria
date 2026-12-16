/**
 * Who manages a runner and its image builds, as the server decides it, shared
 * by the web and native settings: an instance runner (no organization) serves
 * every organization and only instance admins manage it; organization admins
 * manage their own runners.
 */

/** A row naming its owning organization; `null` is the instance. */
interface Owned {
  organization_id: string | null;
}

/** The signed-in user's roles in the active organization and the instance. */
export interface RunnerRoles {
  /** Admin of the active organization. */
  isAdmin: boolean;
  isInstanceAdmin: boolean;
}

/** An instance runner belongs to no organization and serves all of them. */
export function isInstanceRunner(runner: Owned): boolean {
  return runner.organization_id === null;
}

/** Whether the user may change, rotate, delete and inspect the storage of `runner`. */
export function canManageRunner(runner: Owned, roles: RunnerRoles): boolean {
  return isInstanceRunner(runner) ? roles.isInstanceAdmin : roles.isAdmin;
}

/**
 * Whether the user may build, activate or remove `definition` on `runner`: a
 * global recipe's build belongs to the runner's owner, an organization
 * recipe's to the organization.
 */
export function canManageImageBuild(
  definition: Owned,
  runner: Owned,
  roles: RunnerRoles,
): boolean {
  return definition.organization_id === null
    ? canManageRunner(runner, roles)
    : roles.isAdmin;
}
