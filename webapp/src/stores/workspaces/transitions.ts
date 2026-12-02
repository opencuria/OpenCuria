/**
 * Lifecycle fences of the workspace store: operations the user started until
 * the workspace reaches the expected status (with their notices), the image
 * capture fence and the transition labels and chat readiness derived from
 * both. Socket revisions keep older REST snapshots from rolling them back.
 */

import type { Workspace } from '@opencuria/client/types/workspaces'
import type { WorkspaceOperation, WorkspaceStatus } from '@opencuria/client/types/workspaces'
import * as workspacesApi from '@/services/workspaces.api'
import { isWorkspaceReadyForChat } from '@opencuria/chat-core/workspaceReadiness'
import {
  isWorkspaceLifecycleBusy,
  workspaceOperationLabel,
} from '@opencuria/chat-core/workspaceLifecycle'
import { useNotificationStore } from '../notifications'
import { requestContext, type PendingWorkspaceOperationType, type WorkspaceState } from './state'

export function createTransitions(state: WorkspaceState) {
  const {
    pendingCaptures,
    pendingWorkspaceOperations,
    operationEvents,
    counters,
    findWorkspace,
    patchWorkspace,
  } = state

  /** A REST snapshot with the lifecycle fields of a newer socket event. */
  function reconcileRestOperation<T extends Workspace>(workspace: T, revision: number): T {
    const event = operationEvents.get(`${requestContext()}:${workspace.id}`)
    return event && event.revision > revision
      ? {
          ...workspace,
          active_operation: event.operation,
          ...(event.intervention_required !== undefined
            ? { intervention_required: event.intervention_required }
            : {}),
          ...(event.lifecycle_diagnostic !== undefined
            ? { lifecycle_diagnostic: event.lifecycle_diagnostic }
            : {}),
        }
      : workspace
  }

  async function refreshCapture(workspaceId: string): Promise<void> {
    const context = requestContext()
    const revision = counters.operationRevision
    try {
      const result = await workspacesApi.getWorkspace(workspaceId)
      if (context !== requestContext()) return
      const fresh = reconcileRestOperation(result, revision)
      operationEvents.set(`${context}:${workspaceId}`, {
        revision: ++counters.operationRevision,
        operation: fresh.active_operation,
        intervention_required: fresh.intervention_required,
        lifecycle_diagnostic: fresh.lifecycle_diagnostic,
      })
      reconcileCapture(workspaceId, fresh.active_operation, true)
      patchWorkspace(workspaceId, (workspace) => {
        workspace.active_operation = fresh.active_operation
        workspace.intervention_required = fresh.intervention_required
        workspace.lifecycle_diagnostic = fresh.lifecycle_diagnostic
      })
    } catch {
      // Acceptance succeeded: keep the fence until WS or a later REST refresh confirms completion.
    }
  }

  function setPendingWorkspaceOperation(
    workspaceId: string,
    operation: PendingWorkspaceOperationType,
    expectedStatus: WorkspaceStatus,
  ): void {
    pendingWorkspaceOperations.value[workspaceId] = { operation, expectedStatus }
  }

  function clearPendingWorkspaceOperation(workspaceId: string): void {
    if (pendingWorkspaceOperations.value[workspaceId]) {
      delete pendingWorkspaceOperations.value[workspaceId]
    }
  }

  function getWorkspaceName(workspaceId: string): string {
    return findWorkspace(workspaceId)?.name || `Workspace ${workspaceId.slice(0, 8)}`
  }

  function canUseWorkspace(workspaceId: string): boolean {
    const workspace = findWorkspace(workspaceId)
    return Boolean(
      workspace && isWorkspaceReadyForChat(workspace, isWorkspaceTransitioning(workspaceId)),
    )
  }

  /** Shared optimistic capture fence; status changes never release it. */
  async function captureImage(
    workspaceId: string,
    request: () => Promise<unknown>,
  ): Promise<boolean> {
    if (isWorkspaceTransitioning(workspaceId)) return false
    const pending = { requesting: true, observed: false, completed: false }
    pendingCaptures.value[workspaceId] = pending
    try {
      await request()
      const current = pendingCaptures.value[workspaceId]
      if (current) {
        current.requesting = false
        if (current.completed) delete pendingCaptures.value[workspaceId]
      }
      await refreshCapture(workspaceId)
      return true
    } catch (e) {
      delete pendingCaptures.value[workspaceId]
      throw e
    }
  }

  function reconcileCapture(
    workspaceId: string,
    operation: WorkspaceOperation | null,
    authoritativeNull = false,
  ): void {
    const pending = pendingCaptures.value[workspaceId]
    if (!pending) return
    if (operation === 'capturing_image') {
      pending.observed = true
      pending.completed = false
    } else if (operation === null && (pending.observed || authoritativeNull)) {
      pending.completed = true
      if (!pending.requesting) delete pendingCaptures.value[workspaceId]
    }
  }

  function isWorkspaceTransitioning(workspaceId: string): boolean {
    if (pendingCaptures.value[workspaceId]) return true
    const workspace = findWorkspace(workspaceId)
    if (!workspace) return Boolean(pendingWorkspaceOperations.value[workspaceId])
    return (
      isWorkspaceLifecycleBusy(workspace) || Boolean(pendingWorkspaceOperations.value[workspaceId])
    )
  }

  function getWorkspaceTransitionLabel(workspaceId: string): string | null {
    const workspace = findWorkspace(workspaceId)
    if (workspace?.intervention_required) return 'Checking state'
    if (pendingCaptures.value[workspaceId]) return 'Capturing'
    const persisted = workspace ? workspaceOperationLabel(workspace) : null
    if (persisted) return persisted

    const pending = pendingWorkspaceOperations.value[workspaceId]
    if (!pending) return null
    switch (pending.operation) {
      case 'create':
        return 'Creating…'
      case 'start':
        return 'Starting…'
      case 'stop':
        return 'Stopping…'
      case 'remove':
        return 'Removing…'
      default:
        return null
    }
  }

  function reconcilePendingWorkspaceOperation(
    workspaceId: string,
    status: WorkspaceStatus,
    previousStatus?: WorkspaceStatus,
  ): void {
    const notifications = useNotificationStore()
    const pending = pendingWorkspaceOperations.value[workspaceId]
    if (!pending) return
    if (previousStatus && previousStatus === status) return

    if (status === pending.expectedStatus) {
      const workspaceName = getWorkspaceName(workspaceId)
      switch (pending.operation) {
        case 'create':
          notifications.success('Workspace ready', `${workspaceName} is now running.`)
          break
        case 'start':
          notifications.success('Workspace started', `${workspaceName} is now running.`)
          break
        case 'stop':
          notifications.success('Workspace stopped', `${workspaceName} is now stopped.`)
          break
        case 'remove':
          notifications.success('Workspace removed', `${workspaceName} was removed.`)
          break
      }
      clearPendingWorkspaceOperation(workspaceId)
      return
    }

    if (status === 'failed' || status === 'delete_failed') {
      const workspaceName = getWorkspaceName(workspaceId)
      switch (pending.operation) {
        case 'create':
          notifications.error('Creation failed', `${workspaceName} failed to start.`)
          break
        case 'start':
          notifications.error('Start failed', `${workspaceName} could not be started.`)
          break
        case 'stop':
          notifications.error('Stop failed', `${workspaceName} could not be stopped.`)
          break
        case 'remove':
          notifications.error('Removal failed', `${workspaceName} could not be removed.`)
          break
      }
      clearPendingWorkspaceOperation(workspaceId)
    }
  }

  return {
    reconcileRestOperation,
    setPendingWorkspaceOperation,
    clearPendingWorkspaceOperation,
    getWorkspaceName,
    canUseWorkspace,
    captureImage,
    reconcileCapture,
    isWorkspaceTransitioning,
    getWorkspaceTransitionLabel,
    reconcilePendingWorkspaceOperation,
  }
}

export type WorkspaceTransitions = ReturnType<typeof createTransitions>
