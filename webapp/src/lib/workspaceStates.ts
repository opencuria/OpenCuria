/**
 * Workspace status and operation values of the REST contract. The realtime
 * contract names them as free text, so socket events are checked against
 * these before they reach typed state.
 */
import type { WorkspaceOperation, WorkspaceStatus } from '@opencuria/client/types/workspaces'

/** Every status; `satisfies` fails when the contract adds or drops one. */
const STATUS_TABLE = {
  creating: true,
  running: true,
  stopped: true,
  failed: true,
  pending_deletion: true,
  deleting: true,
  deleted: true,
  delete_failed: true,
} satisfies Record<WorkspaceStatus, true>

/** Every lifecycle operation, checked against the contract the same way. */
const OPERATION_TABLE = {
  creating: true,
  starting: true,
  stopping: true,
  restarting: true,
  removing: true,
  capturing_image: true,
  resetting: true,
  updating: true,
  synchronizing_credentials: true,
} satisfies Record<WorkspaceOperation, true>

const STATUS_NAMES = new Set<string>(Object.keys(STATUS_TABLE))
const OPERATION_NAMES = new Set<string>(Object.keys(OPERATION_TABLE))

export function isWorkspaceStatus(value: string): value is WorkspaceStatus {
  return STATUS_NAMES.has(value)
}

export function isWorkspaceOperation(value: string): value is WorkspaceOperation {
  return OPERATION_NAMES.has(value)
}

/** @internal Every status, for exhaustive tests of status-dependent rules. */
export const WORKSPACE_STATUSES: readonly WorkspaceStatus[] =
  Object.keys(STATUS_TABLE).filter(isWorkspaceStatus)

/** @internal Every operation, for exhaustive tests of operation-dependent rules. */
export const WORKSPACE_OPERATIONS: readonly WorkspaceOperation[] =
  Object.keys(OPERATION_TABLE).filter(isWorkspaceOperation)
