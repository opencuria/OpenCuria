/** State of the workspace store, shared by its action modules. */

import { ref } from 'vue'

import { activeOrganizationId } from '@/lib/storedSession'
import type {
  Workspace,
  WorkspaceOperation,
  WorkspaceStatus,
} from '@opencuria/client/types/workspaces'

export type PendingWorkspaceOperationType = 'create' | 'start' | 'stop' | 'remove'

export interface PendingWorkspaceOperation {
  operation: PendingWorkspaceOperationType
  expectedStatus: WorkspaceStatus
}

/** Lifecycle fields of the last socket event per organization and workspace. */
export interface OperationEvent {
  revision: number
  operation: WorkspaceOperation | null
  intervention_required?: boolean | undefined
  lifecycle_diagnostic?: string | undefined
}

/** Organization requests run for; responses for another one are dropped. */
export function requestContext(): string {
  return activeOrganizationId() ?? ''
}

export function createWorkspaceState() {
  const workspaces = ref<Workspace[]>([])
  const activeWorkspace = ref<Workspace | null>(null)
  const loading = ref(false)
  /** True once the list loaded for the active organization; polls then refresh silently. */
  const loaded = ref(false)
  const error = ref<string | null>(null)
  const pendingCaptures = ref<
    Record<string, { requesting: boolean; observed: boolean; completed: boolean }>
  >({})
  const pendingWorkspaceOperations = ref<Record<string, PendingWorkspaceOperation>>({})

  // Local WS revisions prevent in-flight REST snapshots from rolling back operations.
  const operationEvents = new Map<string, OperationEvent>()
  const counters = { operationRevision: 0 }

  /** The workspace from the list, else the open detail view. */
  function findWorkspace(workspaceId: string): Workspace | null {
    return (
      workspaces.value.find((workspace) => workspace.id === workspaceId) ??
      (activeWorkspace.value?.id === workspaceId ? activeWorkspace.value : null)
    )
  }

  /** Apply one change to the list entry and to the open detail view. */
  function patchWorkspace(workspaceId: string, patch: (workspace: Workspace) => void): void {
    const listed = workspaces.value.find((workspace) => workspace.id === workspaceId)
    if (listed) patch(listed)
    if (activeWorkspace.value?.id === workspaceId) patch(activeWorkspace.value)
  }

  return {
    workspaces,
    activeWorkspace,
    loading,
    loaded,
    error,
    pendingCaptures,
    pendingWorkspaceOperations,
    operationEvents,
    counters,
    findWorkspace,
    patchWorkspace,
  }
}

export type WorkspaceState = ReturnType<typeof createWorkspaceState>
