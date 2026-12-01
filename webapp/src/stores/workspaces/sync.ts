/**
 * Server state into the workspace store: single-flight REST loads of the
 * list and the open workspace per organization, and the lifecycle events
 * pushed over the socket.
 */

import type { Workspace, WorkspaceDetail } from '@/types'
import type { WorkspaceDiskUsage } from '@opencuria/client/types/workspaces'
import { WorkspaceOperation, WorkspaceStatus } from '@/types'
import * as workspacesApi from '@/services/workspaces.api'
import { useNotificationStore } from '../notifications'
import { requestContext, type WorkspaceState } from './state'
import type { WorkspaceTransitions } from './transitions'

export function createSync(state: WorkspaceState, transitions: WorkspaceTransitions) {
  const {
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
  } = state
  const {
    reconcileRestOperation,
    reconcileCapture,
    reconcilePendingWorkspaceOperation,
    clearPendingWorkspaceOperation,
    getWorkspaceName,
  } = transitions

  // Keep duplicate loads single-flight while isolating organization contexts.
  const workspaceListFlights = new Map<string, Promise<Workspace[]>>()
  const workspaceDetailFlights = new Map<string, Promise<WorkspaceDetail>>()
  let workspaceListGeneration = 0
  let workspaceListContext = requestContext()
  let activeListRequestKey: string | null = null
  let workspaceDetailGeneration = 0
  let requestedDetailId: string | null = null
  let requestedDetailContext: string | null = null
  let activeDetailRequestKey: string | null = null

  async function fetchWorkspaces(runnerId?: string): Promise<void> {
    const notifications = useNotificationStore()
    const context = requestContext()
    const key = `${context}:${runnerId ?? ''}`
    if (workspaceListContext !== context) {
      workspaceListContext = context
      workspaceListFlights.clear()
      workspaceListGeneration += 1
      workspaces.value = []
      loaded.value = false
    }
    let flight = workspaceListFlights.get(key)
    if (!flight) {
      const revision = counters.operationRevision
      const captureSnapshot = new Set(
        Object.keys(pendingCaptures.value).filter((id) => !pendingCaptures.value[id]?.requesting),
      )
      const generation = ++workspaceListGeneration
      flight = workspacesApi
        .listWorkspaces(runnerId)
        .then((result) => {
          const latestContext = requestContext()
          if (generation === workspaceListGeneration && latestContext === context) {
            const previousStatuses = new Map(
              workspaces.value.map((workspace) => [workspace.id, workspace.status]),
            )
            const previousWorkspaceIds = new Set(workspaces.value.map((workspace) => workspace.id))
            result = result.map((workspace) => reconcileRestOperation(workspace, revision))
            workspaces.value = result
            const currentWorkspaceIds = new Set(result.map((workspace) => workspace.id))
            for (const workspace of result) {
              if (workspace.active_operation !== null || captureSnapshot.has(workspace.id)) {
                reconcileCapture(
                  workspace.id,
                  workspace.active_operation,
                  captureSnapshot.has(workspace.id),
                )
              }
              reconcilePendingWorkspaceOperation(
                workspace.id,
                workspace.status,
                previousStatuses.get(workspace.id),
              )
            }
            for (const workspaceId of previousWorkspaceIds) {
              const pending = pendingWorkspaceOperations.value[workspaceId]
              if (pending?.operation === 'remove' && !currentWorkspaceIds.has(workspaceId)) {
                notifications.success(
                  'Workspace removed',
                  'The workspace was removed successfully.',
                )
                clearPendingWorkspaceOperation(workspaceId)
              }
            }
          }
          return result
        })
        .finally(() => {
          if (workspaceListFlights.get(key) === flight) workspaceListFlights.delete(key)
        })
      workspaceListFlights.set(key, flight)
    }
    const generation = workspaceListGeneration
    activeListRequestKey = key
    loading.value = true
    error.value = null
    try {
      await flight
    } catch (e: unknown) {
      if (context === requestContext() && generation === workspaceListGeneration) {
        error.value = e instanceof Error ? e.message : 'Failed to load workspaces'
      }
    } finally {
      if (
        context === requestContext() &&
        generation === workspaceListGeneration &&
        activeListRequestKey === key
      ) {
        loading.value = false
        loaded.value = true
        activeListRequestKey = null
      }
    }
  }

  async function fetchWorkspaceDetail(id: string): Promise<void> {
    const context = requestContext()
    const key = `${context}:${id}`
    if (requestedDetailId !== id || requestedDetailContext !== context) {
      requestedDetailId = id
      requestedDetailContext = context
      workspaceDetailGeneration += 1
      workspaceDetailFlights.clear()
    }
    let flight = workspaceDetailFlights.get(key)
    if (!flight) {
      const revision = counters.operationRevision
      const captureEligible = Boolean(
        pendingCaptures.value[id] && !pendingCaptures.value[id]?.requesting,
      )
      const generation = workspaceDetailGeneration
      flight = workspacesApi
        .getWorkspace(id)
        .then((fresh) => {
          if (
            generation === workspaceDetailGeneration &&
            requestedDetailId === id &&
            context === requestContext()
          ) {
            fresh = reconcileRestOperation(fresh, revision)
            if (fresh.active_operation !== null || captureEligible)
              reconcileCapture(id, fresh.active_operation, captureEligible)
            activeWorkspace.value = fresh
            const index = workspaces.value.findIndex((workspace) => workspace.id === id)
            if (index >= 0) workspaces.value[index] = fresh
          }
          return fresh
        })
        .finally(() => {
          if (workspaceDetailFlights.get(key) === flight) workspaceDetailFlights.delete(key)
        })
      workspaceDetailFlights.set(key, flight)
    }
    activeDetailRequestKey = key
    loading.value = true
    error.value = null
    try {
      await flight
    } catch (e: unknown) {
      if (requestedDetailId === id && context === requestContext()) {
        error.value = e instanceof Error ? e.message : 'Failed to load workspace'
      }
    } finally {
      if (
        requestedDetailId === id &&
        context === requestContext() &&
        activeDetailRequestKey === key
      ) {
        loading.value = false
        activeDetailRequestKey = null
      }
    }
  }

  function updateWorkspaceStatus(
    workspaceId: string,
    status: WorkspaceStatus,
    credentialsPresent?: boolean,
  ): void {
    const previousStatus = findWorkspace(workspaceId)?.status
    patchWorkspace(workspaceId, (workspace) => {
      workspace.status = status
      if (credentialsPresent !== undefined) workspace.credentials_present = credentialsPresent
      if (status === WorkspaceStatus.STOPPED) workspace.auto_stop_at = null
    })
    reconcilePendingWorkspaceOperation(workspaceId, status, previousStatus)
  }

  function updateWorkspaceOperation(
    workspaceId: string,
    activeOperation: WorkspaceOperation | null,
    interventionRequired?: boolean,
    lifecycleDiagnostic?: string,
  ): void {
    const key = `${requestContext()}:${workspaceId}`
    const previous = operationEvents.get(key)
    operationEvents.set(key, {
      revision: ++counters.operationRevision,
      operation: activeOperation,
      intervention_required: interventionRequired ?? previous?.intervention_required,
      lifecycle_diagnostic: lifecycleDiagnostic ?? previous?.lifecycle_diagnostic,
    })
    reconcileCapture(workspaceId, activeOperation)
    patchWorkspace(workspaceId, (workspace) => {
      workspace.active_operation = activeOperation
      if (interventionRequired !== undefined) workspace.intervention_required = interventionRequired
      if (lifecycleDiagnostic !== undefined) workspace.lifecycle_diagnostic = lifecycleDiagnostic
    })
    if (activeOperation === null) {
      clearPendingWorkspaceOperation(workspaceId)
    }
  }

  /** Update runner_online flag for a single workspace. */
  function updateWorkspaceRunnerOnline(workspaceId: string, online: boolean): void {
    patchWorkspace(workspaceId, (workspace) => {
      workspace.runner_online = online
    })
  }

  /** Apply a pushed filesystem usage observation to a single workspace. */
  function updateWorkspaceDiskUsage(workspaceId: string, diskUsage: WorkspaceDiskUsage): void {
    patchWorkspace(workspaceId, (workspace) => {
      workspace.disk_usage = diskUsage
    })
  }

  function handleWorkspaceError(workspaceId: string, errorMsg: string): void {
    const notifications = useNotificationStore()
    const workspaceName = getWorkspaceName(workspaceId)
    notifications.error('Workspace error', `${workspaceName}: ${errorMsg}`)
    // Child stop/resume errors are notifications, not capture coordinator completion.
    if (
      pendingCaptures.value[workspaceId] ||
      workspaces.value.some(
        (workspace) =>
          workspace.id === workspaceId &&
          workspace.active_operation === WorkspaceOperation.CAPTURING_IMAGE,
      ) ||
      (activeWorkspace.value?.id === workspaceId &&
        activeWorkspace.value.active_operation === WorkspaceOperation.CAPTURING_IMAGE)
    )
      return
    updateWorkspaceOperation(workspaceId, null)
    clearPendingWorkspaceOperation(workspaceId)
  }

  return {
    fetchWorkspaces,
    fetchWorkspaceDetail,
    updateWorkspaceStatus,
    updateWorkspaceOperation,
    updateWorkspaceRunnerOnline,
    updateWorkspaceDiskUsage,
    handleWorkspaceError,
  }
}
