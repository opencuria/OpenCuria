/**
 * Server state into the workspace store: single-flight REST loads of the
 * list and the open workspace per organization, and the lifecycle events
 * pushed over the socket.
 */

import type { Workspace } from '@opencuria/client/types/workspaces'
import type { WorkspaceDiskUsage } from '@opencuria/client/types/workspaces'
import type { WorkspaceOperation, WorkspaceStatus } from '@opencuria/client/types/workspaces'
import * as workspacesApi from '@/services/workspaces.api'
import type {
  WorkspaceOperationChanged,
  WorkspaceStatusChanged,
} from '@opencuria/chat-core/generated/realtimeFrontend'
import { errorMessage } from '@/lib/utils'
import { isWorkspaceOperation, isWorkspaceStatus } from '@/lib/workspaceStates'
import { useNotificationStore } from '../notifications'
import { requestContext, type WorkspaceState } from './state'
import type { WorkspaceTransitions } from './transitions'

/** Single-flight list loads per organization and runner filter; newer generations win. */
interface ListLoads {
  flights: Map<string, Promise<Workspace[]>>
  generation: number
  context: string
  /** Request whose completion ends `loading`. */
  activeKey: string | null
}

/** What a list load saw before its request, to apply only what is newer. */
interface ListSnapshot {
  revision: number
  /** Captures whose request finished, so a missing operation ends them. */
  settledCaptures: Set<string>
}

function snapshotBeforeList(state: WorkspaceState): ListSnapshot {
  const settledCaptures = Object.entries(state.pendingCaptures.value)
    .filter(([, capture]) => !capture.requesting)
    .map(([id]) => id)
  return { revision: state.counters.operationRevision, settledCaptures: new Set(settledCaptures) }
}

/** Workspaces with a pending removal that left the list were removed. */
function noticeRemovals(
  state: WorkspaceState,
  transitions: WorkspaceTransitions,
  ids: { previous: Set<string>; current: Set<string> },
): void {
  for (const workspaceId of ids.previous) {
    const pending = state.pendingWorkspaceOperations.value[workspaceId]
    if (pending?.operation === 'remove' && !ids.current.has(workspaceId)) {
      useNotificationStore().success('Workspace removed', 'The workspace was removed successfully.')
      transitions.clearPendingWorkspaceOperation(workspaceId)
    }
  }
}

/** Take over a listed result: newer socket fields win, fences settle, removals are noticed. */
function applyList(
  state: WorkspaceState,
  transitions: WorkspaceTransitions,
  listed: Workspace[],
  snapshot: ListSnapshot,
): Workspace[] {
  const { workspaces } = state
  const previousStatuses = new Map(
    workspaces.value.map((workspace) => [workspace.id, workspace.status]),
  )
  const result = listed.map((workspace) =>
    transitions.reconcileRestOperation(workspace, snapshot.revision),
  )
  workspaces.value = result
  for (const workspace of result) {
    const settled = snapshot.settledCaptures.has(workspace.id)
    if (workspace.active_operation !== null || settled) {
      transitions.reconcileCapture(workspace.id, workspace.active_operation, settled)
    }
    transitions.reconcilePendingWorkspaceOperation(
      workspace.id,
      workspace.status,
      previousStatuses.get(workspace.id),
    )
  }
  noticeRemovals(state, transitions, {
    previous: new Set(previousStatuses.keys()),
    current: new Set(result.map((workspace) => workspace.id)),
  })
  return result
}

/** The workspace list of the active organization. */
function createListSync(state: WorkspaceState, transitions: WorkspaceTransitions) {
  const { workspaces, loading, loaded, error } = state
  const loads: ListLoads = {
    flights: new Map(),
    generation: 0,
    context: requestContext(),
    activeKey: null,
  }

  /** Another organization: forget its list and the requests for the previous one. */
  function followContext(context: string): void {
    if (loads.context === context) return
    loads.context = context
    loads.flights.clear()
    loads.generation += 1
    workspaces.value = []
    loaded.value = false
  }

  function listFlight(key: string, context: string, runnerId?: string): Promise<Workspace[]> {
    const existing = loads.flights.get(key)
    if (existing) return existing
    const snapshot = snapshotBeforeList(state)
    const generation = ++loads.generation
    const flight = workspacesApi
      .listWorkspaces(runnerId)
      .then((result) =>
        generation === loads.generation && requestContext() === context
          ? applyList(state, transitions, result, snapshot)
          : result,
      )
      .finally(() => {
        if (loads.flights.get(key) === flight) loads.flights.delete(key)
      })
    loads.flights.set(key, flight)
    return flight
  }

  async function fetchWorkspaces(runnerId?: string): Promise<void> {
    const context = requestContext()
    const key = `${context}:${runnerId ?? ''}`
    followContext(context)
    const flight = listFlight(key, context, runnerId)
    const generation = loads.generation
    const current = () => context === requestContext() && generation === loads.generation
    loads.activeKey = key
    loading.value = true
    error.value = null
    try {
      await flight
    } catch (e: unknown) {
      if (current()) error.value = errorMessage(e, 'Failed to load workspaces')
    } finally {
      if (current() && loads.activeKey === key) {
        loading.value = false
        loaded.value = true
        loads.activeKey = null
      }
    }
  }

  return { fetchWorkspaces }
}

/** Single-flight detail loads of the open workspace. */
interface DetailLoads {
  flights: Map<string, Promise<Workspace>>
  generation: number
  requestedId: string | null
  requestedContext: string | null
  activeKey: string | null
}

/** The workspace open in the detail view. */
function createDetailSync(state: WorkspaceState, transitions: WorkspaceTransitions) {
  const { workspaces, activeWorkspace, loading, error, pendingCaptures } = state
  const loads: DetailLoads = {
    flights: new Map(),
    generation: 0,
    requestedId: null,
    requestedContext: null,
    activeKey: null,
  }

  function followRequest(id: string, context: string): void {
    if (loads.requestedId === id && loads.requestedContext === context) return
    loads.requestedId = id
    loads.requestedContext = context
    loads.generation += 1
    loads.flights.clear()
  }

  function applyDetail(
    id: string,
    loaded: Workspace,
    revision: number,
    captureEligible: boolean,
  ): Workspace {
    const fresh = transitions.reconcileRestOperation(loaded, revision)
    if (fresh.active_operation !== null || captureEligible) {
      transitions.reconcileCapture(id, fresh.active_operation, captureEligible)
    }
    activeWorkspace.value = fresh
    const index = workspaces.value.findIndex((workspace) => workspace.id === id)
    if (index >= 0) workspaces.value[index] = fresh
    return fresh
  }

  function detailFlight(id: string, key: string, context: string): Promise<Workspace> {
    const existing = loads.flights.get(key)
    if (existing) return existing
    const revision = state.counters.operationRevision
    const held = pendingCaptures.value[id]
    const captureEligible = Boolean(held && !held.requesting)
    const generation = loads.generation
    const flight = workspacesApi
      .getWorkspace(id)
      .then((fresh) =>
        generation === loads.generation && loads.requestedId === id && context === requestContext()
          ? applyDetail(id, fresh, revision, captureEligible)
          : fresh,
      )
      .finally(() => {
        if (loads.flights.get(key) === flight) loads.flights.delete(key)
      })
    loads.flights.set(key, flight)
    return flight
  }

  async function fetchWorkspaceDetail(id: string): Promise<void> {
    const context = requestContext()
    const key = `${context}:${id}`
    followRequest(id, context)
    const flight = detailFlight(id, key, context)
    const current = () => loads.requestedId === id && context === requestContext()
    loads.activeKey = key
    loading.value = true
    error.value = null
    try {
      await flight
    } catch (e: unknown) {
      if (current()) error.value = errorMessage(e, 'Failed to load workspace')
    } finally {
      if (current() && loads.activeKey === key) {
        loading.value = false
        loads.activeKey = null
      }
    }
  }

  return { fetchWorkspaceDetail }
}

/** Lifecycle events pushed over the socket. */
function createEventSync(state: WorkspaceState, transitions: WorkspaceTransitions) {
  const { workspaces, activeWorkspace, pendingCaptures, operationEvents, counters } = state
  const { findWorkspace, patchWorkspace } = state

  function updateWorkspaceStatus(
    workspaceId: string,
    status: WorkspaceStatus,
    credentialsPresent?: boolean,
  ): void {
    const previousStatus = findWorkspace(workspaceId)?.status
    patchWorkspace(workspaceId, (workspace) => {
      workspace.status = status
      if (credentialsPresent !== undefined) workspace.credentials_present = credentialsPresent
      if (status === 'stopped') workspace.auto_stop_at = null
    })
    transitions.reconcilePendingWorkspaceOperation(workspaceId, status, previousStatus)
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
    transitions.reconcileCapture(workspaceId, activeOperation)
    patchWorkspace(workspaceId, (workspace) => {
      workspace.active_operation = activeOperation
      if (interventionRequired !== undefined) workspace.intervention_required = interventionRequired
      if (lifecycleDiagnostic !== undefined) workspace.lifecycle_diagnostic = lifecycleDiagnostic
    })
    if (activeOperation === null) transitions.clearPendingWorkspaceOperation(workspaceId)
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

  function isCapturing(workspaceId: string): boolean {
    const capturing = (workspace: Workspace | null | undefined) =>
      workspace?.id === workspaceId && workspace.active_operation === 'capturing_image'
    return (
      Boolean(pendingCaptures.value[workspaceId]) ||
      workspaces.value.some(capturing) ||
      capturing(activeWorkspace.value)
    )
  }

  function handleWorkspaceError(workspaceId: string, errorMsg: string): void {
    const notifications = useNotificationStore()
    const workspaceName = transitions.getWorkspaceName(workspaceId)
    notifications.error('Workspace error', `${workspaceName}: ${errorMsg}`)
    // Child stop/resume errors are notifications, not capture coordinator completion.
    if (isCapturing(workspaceId)) return
    updateWorkspaceOperation(workspaceId, null)
    transitions.clearPendingWorkspaceOperation(workspaceId)
  }

  return {
    updateWorkspaceStatus,
    updateWorkspaceOperation,
    updateWorkspaceRunnerOnline,
    updateWorkspaceDiskUsage,
    handleWorkspaceError,
  }
}

type EventSync = ReturnType<typeof createEventSync>

/** Socket events whose values the realtime contract names as free text. */
function createContractEvents(events: EventSync) {
  /** A `workspace:status_changed` event; a status outside the contract is ignored. */
  function handleStatusChanged(event: WorkspaceStatusChanged): void {
    if (!isWorkspaceStatus(event.status)) return
    events.updateWorkspaceStatus(event.workspace_id, event.status, event.credentials_present)
  }

  /** A `workspace:operation_changed` event; an operation outside the contract is ignored. */
  function handleOperationChanged(event: WorkspaceOperationChanged): void {
    const operation = event.active_operation
    if (operation !== null && !isWorkspaceOperation(operation)) return
    events.updateWorkspaceOperation(
      event.workspace_id,
      operation,
      event.intervention_required,
      event.lifecycle_diagnostic,
    )
  }

  return { handleStatusChanged, handleOperationChanged }
}

export function createSync(state: WorkspaceState, transitions: WorkspaceTransitions) {
  const events = createEventSync(state, transitions)
  return {
    ...createListSync(state, transitions),
    ...createDetailSync(state, transitions),
    ...events,
    ...createContractEvents(events),
  }
}
