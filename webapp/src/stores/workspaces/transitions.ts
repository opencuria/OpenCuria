/**
 * Lifecycle fences of the workspace store: operations the user started until
 * the workspace reaches the expected status (with their notices), the image
 * capture fence and the transition labels and chat readiness derived from
 * both. Socket revisions keep older REST snapshots from rolling them back.
 */

import type { Workspace } from '@opencuria/client/types/workspaces'
import type { WorkspaceOperation, WorkspaceStatus } from '@opencuria/client/types/workspaces'
import * as workspacesApi from '@/services/workspaces.api'
import {
  isWorkspaceReadyForChat,
  isWorkspaceRunning,
} from '@opencuria/chat-core/workspaceReadiness'
import {
  isWorkspaceLifecycleBusy,
  workspaceOperationLabel,
} from '@opencuria/chat-core/workspaceLifecycle'
import { nonEmpty } from '@opencuria/chat-core/text'
import { omitKeys } from '@/lib/records'
import { useNotificationStore } from '../notifications'
import {
  requestContext,
  type OperationEvent,
  type PendingWorkspaceOperationType,
  type WorkspaceState,
} from './state'

/** Labels of operations the user started, shown until the server reports its own. */
const PENDING_LABELS: Record<PendingWorkspaceOperationType, string> = {
  create: 'Creating…',
  start: 'Starting…',
  stop: 'Stopping…',
  remove: 'Removing…',
}

interface Notice {
  title: string
  detail: (workspaceName: string) => string
}

/** Notices when a started operation reaches its expected status, or fails. */
const OPERATION_NOTICES: Record<
  PendingWorkspaceOperationType,
  { succeeded: Notice; failed: Notice }
> = {
  create: {
    succeeded: { title: 'Workspace ready', detail: (name) => `${name} is now running.` },
    failed: { title: 'Creation failed', detail: (name) => `${name} failed to start.` },
  },
  start: {
    succeeded: { title: 'Workspace started', detail: (name) => `${name} is now running.` },
    failed: { title: 'Start failed', detail: (name) => `${name} could not be started.` },
  },
  stop: {
    succeeded: { title: 'Workspace stopped', detail: (name) => `${name} is now stopped.` },
    failed: { title: 'Stop failed', detail: (name) => `${name} could not be stopped.` },
  },
  remove: {
    succeeded: { title: 'Workspace removed', detail: (name) => `${name} was removed.` },
    failed: { title: 'Removal failed', detail: (name) => `${name} could not be removed.` },
  },
}

/** The lifecycle fields a socket event carries (absent fields keep the snapshot's). */
function eventLifecycleFields(event: OperationEvent): Partial<Workspace> {
  return {
    active_operation: event.operation,
    ...(event.intervention_required !== undefined
      ? { intervention_required: event.intervention_required }
      : {}),
    ...(event.lifecycle_diagnostic !== undefined
      ? { lifecycle_diagnostic: event.lifecycle_diagnostic }
      : {}),
  }
}

/** Operations the user started, until the workspace reaches the expected status. */
function createOperationFences(state: WorkspaceState) {
  const { pendingWorkspaceOperations, findWorkspace } = state

  function setPendingWorkspaceOperation(
    workspaceId: string,
    operation: PendingWorkspaceOperationType,
    expectedStatus: WorkspaceStatus,
  ): void {
    pendingWorkspaceOperations.value[workspaceId] = { operation, expectedStatus }
  }

  function clearPendingWorkspaceOperation(workspaceId: string): void {
    if (pendingWorkspaceOperations.value[workspaceId]) {
      pendingWorkspaceOperations.value = omitKeys(pendingWorkspaceOperations.value, workspaceId)
    }
  }

  function getWorkspaceName(workspaceId: string): string {
    return nonEmpty(findWorkspace(workspaceId)?.name) ?? `Workspace ${workspaceId.slice(0, 8)}`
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
    const notices = OPERATION_NOTICES[pending.operation]
    if (status === pending.expectedStatus) {
      const { title, detail } = notices.succeeded
      notifications.success(title, detail(getWorkspaceName(workspaceId)))
    } else if (status === 'failed' || status === 'delete_failed') {
      const { title, detail } = notices.failed
      notifications.error(title, detail(getWorkspaceName(workspaceId)))
    } else {
      return
    }
    clearPendingWorkspaceOperation(workspaceId)
  }

  return {
    setPendingWorkspaceOperation,
    clearPendingWorkspaceOperation,
    getWorkspaceName,
    reconcilePendingWorkspaceOperation,
  }
}

/** The image capture fence: held from the request until the capture is observed to end. */
function createCaptureFence(
  state: WorkspaceState,
  isWorkspaceTransitioning: (id: string) => boolean,
) {
  const { pendingCaptures, operationEvents, counters, patchWorkspace } = state

  /** A REST snapshot with the lifecycle fields of a newer socket event. */
  function reconcileRestOperation<T extends Workspace>(workspace: T, revision: number): T {
    const event = operationEvents.get(`${requestContext()}:${workspace.id}`)
    return event && event.revision > revision
      ? { ...workspace, ...eventLifecycleFields(event) }
      : workspace
  }

  /** The fence as it is now: an await may have released it meanwhile. */
  function heldCapture(workspaceId: string) {
    return pendingCaptures.value[workspaceId]
  }

  function releaseCapture(workspaceId: string): void {
    pendingCaptures.value = omitKeys(pendingCaptures.value, workspaceId)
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

  /** Shared optimistic capture fence; status changes never release it. */
  async function captureImage(
    workspaceId: string,
    request: () => Promise<unknown>,
  ): Promise<boolean> {
    if (isWorkspaceTransitioning(workspaceId)) return false
    pendingCaptures.value[workspaceId] = { requesting: true, observed: false, completed: false }
    try {
      await request()
      const current = heldCapture(workspaceId)
      if (current) {
        current.requesting = false
        if (current.completed) releaseCapture(workspaceId)
      }
      await refreshCapture(workspaceId)
      return true
    } catch (e) {
      releaseCapture(workspaceId)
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
      if (!pending.requesting) releaseCapture(workspaceId)
    }
  }

  return { reconcileRestOperation, captureImage, reconcileCapture }
}

export function createTransitions(state: WorkspaceState) {
  const { pendingCaptures, pendingWorkspaceOperations, findWorkspace } = state
  const fences = createOperationFences(state)

  function isWorkspaceTransitioning(workspaceId: string): boolean {
    if (pendingCaptures.value[workspaceId]) return true
    if (pendingWorkspaceOperations.value[workspaceId]) return true
    const workspace = findWorkspace(workspaceId)
    return Boolean(workspace && isWorkspaceLifecycleBusy(workspace))
  }

  function canUseWorkspace(workspaceId: string): boolean {
    const workspace = findWorkspace(workspaceId)
    return Boolean(
      workspace && isWorkspaceReadyForChat(workspace, isWorkspaceTransitioning(workspaceId)),
    )
  }

  /** Like `canUseWorkspace`, but also while the runner is away. */
  function workspaceRuns(workspaceId: string): boolean {
    const workspace = findWorkspace(workspaceId)
    return Boolean(
      workspace && isWorkspaceRunning(workspace, isWorkspaceTransitioning(workspaceId)),
    )
  }

  function getWorkspaceTransitionLabel(workspaceId: string): string | null {
    const workspace = findWorkspace(workspaceId)
    if (workspace?.intervention_required) return 'Checking state'
    if (pendingCaptures.value[workspaceId]) return 'Capturing'
    const persisted = workspace ? workspaceOperationLabel(workspace) : null
    if (persisted) return persisted
    const pending = pendingWorkspaceOperations.value[workspaceId]
    return pending ? PENDING_LABELS[pending.operation] : null
  }

  return {
    ...fences,
    ...createCaptureFence(state, isWorkspaceTransitioning),
    canUseWorkspace,
    workspaceRuns,
    isWorkspaceTransitioning,
    getWorkspaceTransitionLabel,
  }
}

export type WorkspaceTransitions = ReturnType<typeof createTransitions>
