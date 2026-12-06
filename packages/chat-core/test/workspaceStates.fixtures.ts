/**
 * Every workspace status and lifecycle operation of the REST contract, for
 * exhaustive tests of status- and operation-dependent rules.
 */
import type { components } from "../src/generated/openapi";

type WorkspaceStatus = components["schemas"]["WorkspaceStatus"];
type WorkspaceOperation = components["schemas"]["WorkspaceOperation"];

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
} satisfies Record<WorkspaceStatus, true>;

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
} satisfies Record<WorkspaceOperation, true>;

function isStatus(value: string): value is WorkspaceStatus {
  return value in STATUS_TABLE;
}

function isOperation(value: string): value is WorkspaceOperation {
  return value in OPERATION_TABLE;
}

/** @internal Every status, each once. */
export const WORKSPACE_STATUSES: readonly WorkspaceStatus[] =
  Object.keys(STATUS_TABLE).filter(isStatus);

/** @internal Every operation, each once. */
export const WORKSPACE_OPERATIONS: readonly WorkspaceOperation[] =
  Object.keys(OPERATION_TABLE).filter(isOperation);
