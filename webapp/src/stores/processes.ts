/**
 * Background process store — workspace-bound processes started by the agent.
 *
 * Tracks process list per workspace (DB + live merge from the backend).
 * Live updates arrive via the `process:status_changed` / `process:removed`
 * socket events; REST polling acts as fallback.
 */

import { defineStore } from 'pinia'
import { computed, ref, type Ref } from 'vue'

import type {
  ProcessRemoved,
  ProcessStatusChanged,
} from '@opencuria/chat-core/generated/realtimeFrontend'
import type { WorkspaceProcess } from '@opencuria/client/types/workspaces'
import * as workspacesApi from '@/services/workspaces.api'
import { omitKeys } from '@/lib/records'
import { errorMessage, loadFailure } from '@opencuria/client/failures'
import { useWorkspaceStore } from './workspaces'
import { useNotificationStore } from './notifications'

function processKey(workspaceId: string, processId: string): string {
  return `${workspaceId}:${processId}`
}

/**
 * Local changes per process, on one clock. A list response fetched before a
 * change must not undo it: the changed row (or its removal) wins.
 */
class MutationLedger {
  private clock = 0
  private readonly versions = new Map<string, number>()
  private readonly removals = new Map<string, number>()

  record(workspaceId: string, processId: string): void {
    const key = processKey(workspaceId, processId)
    this.versions.set(key, ++this.clock)
    this.removals.delete(key)
  }

  recordRemoval(workspaceId: string, processId: string): void {
    const key = processKey(workspaceId, processId)
    const version = ++this.clock
    this.versions.set(key, version)
    this.removals.set(key, version)
  }

  snapshot(): ReadonlyMap<string, number> {
    return new Map(this.versions)
  }

  /** `changed`: touched since the snapshot; `removed`: and that change removed it. */
  private changeSince(snapshot: ReadonlyMap<string, number>, key: string) {
    const version = this.versions.get(key) ?? 0
    const changed = version > (snapshot.get(key) ?? 0)
    return { changed, removed: changed && this.removals.get(key) === version }
  }

  /** The fetched rows with local changes made since `snapshot` kept. */
  merge(
    workspaceId: string,
    current: WorkspaceProcess[],
    fetched: WorkspaceProcess[],
    snapshot: ReadonlyMap<string, number>,
  ): WorkspaceProcess[] {
    const currentById = new Map(current.map((process) => [process.id, process]))
    const fetchedIds = new Set(fetched.map((process) => process.id))
    const merged = fetched.flatMap((process) => {
      const { changed, removed } = this.changeSince(snapshot, processKey(workspaceId, process.id))
      if (removed) return []
      return [changed ? (currentById.get(process.id) ?? process) : process]
    })
    for (const row of currentById.values()) {
      const { changed, removed } = this.changeSince(snapshot, processKey(workspaceId, row.id))
      if (changed && !removed && !fetchedIds.has(row.id)) merged.unshift(row)
    }
    return merged
  }

  forgetWorkspace(workspaceId: string): void {
    for (const key of this.versions.keys()) {
      if (key.startsWith(`${workspaceId}:`)) {
        this.versions.delete(key)
        this.removals.delete(key)
      }
    }
  }

  clear(): void {
    this.versions.clear()
    this.removals.clear()
    this.clock = 0
  }
}

/** The row after a status event: end time on the first non-running status. */
function applyStatusEvent(
  current: WorkspaceProcess,
  event: ProcessStatusChanged,
): WorkspaceProcess {
  const now = new Date().toISOString()
  return {
    ...current,
    status: event.status,
    exit_code: event.exit_code,
    pid: event.pid,
    ...(event.log_path !== undefined ? { log_path: event.log_path } : {}),
    ...(event.run_count !== undefined ? { run_count: event.run_count } : {}),
    ended_at: event.status === 'running' ? current.ended_at : (current.ended_at ?? now),
    updated_at: now,
  }
}

function processLabel(process: WorkspaceProcess): string {
  return `Process ${process.name || process.id.slice(0, 8)}`
}

/** Mark `id` busy in `ids` while `run` is in flight. */
async function whileBusy<T>(ids: Ref<Set<string>>, id: string, run: () => Promise<T>): Promise<T> {
  ids.value = new Set([...ids.value, id])
  try {
    return await run()
  } finally {
    const done = new Set(ids.value)
    done.delete(id)
    ids.value = done
  }
}

function createProcessState() {
  return {
    processesByWorkspace: ref<Record<string, WorkspaceProcess[]>>({}),
    loadingByWorkspace: ref<Record<string, boolean>>({}),
    errorByWorkspace: ref<Record<string, string | null>>({}),
    stoppingIds: ref<Set<string>>(new Set()),
    restartingIds: ref<Set<string>>(new Set()),
    deletingIds: ref<Set<string>>(new Set()),
    fetchFlights: new Map<string, Promise<WorkspaceProcess[]>>(),
    fetchGenerations: new Map<string, number>(),
    workspaceFetchGenerations: new Map<string, number>(),
    activeFetchKeys: new Map<string, string>(),
    ledger: new MutationLedger(),
  }
}

type ProcessState = ReturnType<typeof createProcessState>

/** The list rows: local upserts and removals the ledger protects from older loads. */
function createProcessRows(state: ProcessState) {
  const { processesByWorkspace, ledger } = state

  function upsertProcess(workspaceId: string, process: WorkspaceProcess): void {
    const list = processesByWorkspace.value[workspaceId] ?? []
    const idx = list.findIndex((p) => p.id === process.id)
    ledger.record(workspaceId, process.id)
    if (idx >= 0) list[idx] = process
    else list.unshift(process)
    processesByWorkspace.value[workspaceId] = [...list]
  }

  function removeFromList(workspaceId: string, processId: string): void {
    const list = processesByWorkspace.value[workspaceId]
    ledger.recordRemoval(workspaceId, processId)
    if (!list) return
    processesByWorkspace.value[workspaceId] = list.filter(
      (p) => p.id !== processId && p.name !== processId,
    )
  }

  return { upsertProcess, removeFromList }
}

/** List loads per workspace and source (database or live); newer generations win. */
function createProcessLoads(state: ProcessState) {
  const { processesByWorkspace, loadingByWorkspace, errorByWorkspace } = state
  const { fetchFlights, fetchGenerations, workspaceFetchGenerations, activeFetchKeys } = state

  function bump(generations: Map<string, number>, key: string): number {
    const generation = (generations.get(key) ?? 0) + 1
    generations.set(key, generation)
    return generation
  }

  function startFetch(
    workspaceId: string,
    key: string,
    live: boolean,
  ): Promise<WorkspaceProcess[]> {
    const generation = bump(fetchGenerations, key)
    const workspaceGeneration = bump(workspaceFetchGenerations, workspaceId)
    const current = () =>
      fetchGenerations.get(key) === generation &&
      workspaceFetchGenerations.get(workspaceId) === workspaceGeneration
    const snapshot = state.ledger.snapshot()
    loadingByWorkspace.value[workspaceId] = true
    activeFetchKeys.set(workspaceId, key)
    errorByWorkspace.value[workspaceId] = null
    const request = live
      ? workspacesApi.listLiveProcesses(workspaceId)
      : workspacesApi.listProcesses(workspaceId)
    const flight = request
      .then((rows) => {
        if (current()) {
          const listed = processesByWorkspace.value[workspaceId] ?? []
          processesByWorkspace.value[workspaceId] = state.ledger.merge(
            workspaceId,
            listed,
            rows,
            snapshot,
          )
        }
        return rows
      })
      .catch((e: unknown) => {
        if (!current()) return []
        const shown = Boolean(processesByWorkspace.value[workspaceId]?.length)
        errorByWorkspace.value[workspaceId] = loadFailure(e, 'Failed to load processes', shown)
        return []
      })
      .finally(() => {
        if (fetchFlights.get(key) === flight) fetchFlights.delete(key)
        if (current() && activeFetchKeys.get(workspaceId) === key) {
          loadingByWorkspace.value[workspaceId] = false
          activeFetchKeys.delete(workspaceId)
        }
      })
    fetchFlights.set(key, flight)
    return flight
  }

  async function fetchProcesses(
    workspaceId: string,
    options: { live?: boolean } = {},
  ): Promise<void> {
    const live = options.live ?? false
    if (live && useWorkspaceStore().isWorkspaceTransitioning(workspaceId)) return
    const key = `${workspaceId}:${live ? 'live' : 'db'}`
    await (fetchFlights.get(key) ?? startFetch(workspaceId, key, live))
  }

  return { fetchProcesses }
}

/** Stop, restart and delete, each process marked busy while its request runs. */
function createProcessActions(state: ProcessState, rows: ReturnType<typeof createProcessRows>) {
  async function stopProcess(workspaceId: string, processId: string): Promise<boolean> {
    if (useWorkspaceStore().isWorkspaceTransitioning(workspaceId)) return false
    const notifications = useNotificationStore()
    return whileBusy(state.stoppingIds, processId, async () => {
      try {
        const updated = await workspacesApi.stopProcess(workspaceId, processId)
        rows.upsertProcess(workspaceId, updated)
        notifications.success('Process stopped', `${processLabel(updated)} was stopped.`)
        return true
      } catch (e: unknown) {
        notifications.error('Stop failed', errorMessage(e, 'Failed to stop process'))
        return false
      }
    })
  }

  async function restartProcess(workspaceId: string, processId: string): Promise<boolean> {
    if (useWorkspaceStore().isWorkspaceTransitioning(workspaceId)) return false
    const notifications = useNotificationStore()
    return whileBusy(state.restartingIds, processId, async () => {
      try {
        const updated = await workspacesApi.restartProcess(workspaceId, processId)
        rows.upsertProcess(workspaceId, updated)
        const verb = updated.run_count === 1 ? 'started' : 'restarted'
        notifications.success(`Process ${verb}`, `${processLabel(updated)} was ${verb}.`)
        return true
      } catch (e: unknown) {
        notifications.error('Restart failed', errorMessage(e, 'Failed to restart process'))
        return false
      }
    })
  }

  async function deleteProcess(workspaceId: string, processId: string): Promise<boolean> {
    if (useWorkspaceStore().isWorkspaceTransitioning(workspaceId)) return false
    const notifications = useNotificationStore()
    return whileBusy(state.deletingIds, processId, async () => {
      try {
        await workspacesApi.deleteProcess(workspaceId, processId)
        rows.removeFromList(workspaceId, processId)
        notifications.success('Process deleted', 'Process was removed from the list.')
        return true
      } catch (e: unknown) {
        notifications.error('Delete failed', errorMessage(e, 'Failed to delete process'))
        return false
      }
    })
  }

  return { stopProcess, restartProcess, deleteProcess }
}

/** Forget one workspace, or everything, and fence the loads still in flight. */
function createProcessResets(state: ProcessState) {
  const { fetchFlights, fetchGenerations, workspaceFetchGenerations, activeFetchKeys } = state

  function clearWorkspace(workspaceId: string): void {
    workspaceFetchGenerations.set(
      workspaceId,
      (workspaceFetchGenerations.get(workspaceId) ?? 0) + 1,
    )
    for (const [key, generation] of fetchGenerations) {
      if (key.startsWith(`${workspaceId}:`)) fetchGenerations.set(key, generation + 1)
    }
    for (const key of fetchFlights.keys()) {
      if (key.startsWith(`${workspaceId}:`)) fetchFlights.delete(key)
    }
    state.processesByWorkspace.value = omitKeys(state.processesByWorkspace.value, workspaceId)
    state.loadingByWorkspace.value = omitKeys(state.loadingByWorkspace.value, workspaceId)
    activeFetchKeys.delete(workspaceId)
    state.errorByWorkspace.value = omitKeys(state.errorByWorkspace.value, workspaceId)
    state.ledger.forgetWorkspace(workspaceId)
  }

  function reset(): void {
    for (const [key, generation] of fetchGenerations) fetchGenerations.set(key, generation + 1)
    for (const [workspaceId, generation] of workspaceFetchGenerations) {
      workspaceFetchGenerations.set(workspaceId, generation + 1)
    }
    fetchFlights.clear()
    state.processesByWorkspace.value = {}
    state.loadingByWorkspace.value = {}
    activeFetchKeys.clear()
    state.errorByWorkspace.value = {}
    state.stoppingIds.value = new Set()
    state.restartingIds.value = new Set()
    state.deletingIds.value = new Set()
    state.ledger.clear()
    workspaceFetchGenerations.clear()
  }

  return { clearWorkspace, reset }
}

export const useProcessesStore = defineStore('processes', () => {
  const state = createProcessState()
  const { processesByWorkspace, loadingByWorkspace, errorByWorkspace } = state
  const { stoppingIds, restartingIds, deletingIds } = state
  const rows = createProcessRows(state)
  const { fetchProcesses } = createProcessLoads(state)

  function processesFor(workspaceId: string): WorkspaceProcess[] {
    return processesByWorkspace.value[workspaceId] ?? []
  }

  const runningCountFor = computed(() => {
    return (workspaceId: string): number =>
      processesFor(workspaceId).filter((p) => p.status === 'running').length
  })

  /**
   * Apply a `process:status_changed` push event.
   * Updates the matching entry in place; if unknown locally and the event
   * signals a running process, refetch the list to pick it up.
   */
  async function handleStatusChanged(event: ProcessStatusChanged): Promise<void> {
    const list = processesByWorkspace.value[event.workspace_id]
    if (!list) return
    const idx = list.findIndex((p) => p.id === event.process_id)
    const current = list[idx]
    if (current) {
      state.ledger.record(event.workspace_id, event.process_id)
      const next = applyStatusEvent(current, event)
      // Finished temps vanish from the user list at once (DB rows are
      // kept for the agent); the agent cleanup also stops them.
      if (next.kind === 'temp' && next.status !== 'running') {
        rows.removeFromList(event.workspace_id, event.process_id)
        return
      }
      list[idx] = next
      processesByWorkspace.value[event.workspace_id] = [...list]
      return
    }
    // Unknown process — refetch so newly started processes appear.
    if (event.status === 'running') {
      state.ledger.record(event.workspace_id, event.process_id)
      await fetchProcesses(event.workspace_id, { live: true })
    }
  }

  return {
    // State
    processesByWorkspace,
    loadingByWorkspace,
    errorByWorkspace,
    stoppingIds,
    restartingIds,
    deletingIds,
    // Getters
    processesFor,
    runningCountFor,
    isLoading: (workspaceId: string): boolean => loadingByWorkspace.value[workspaceId] ?? false,
    errorFor: (workspaceId: string): string | null => errorByWorkspace.value[workspaceId] ?? null,
    isStopping: (processId: string): boolean => stoppingIds.value.has(processId),
    isRestarting: (processId: string): boolean => restartingIds.value.has(processId),
    isDeleting: (processId: string): boolean => deletingIds.value.has(processId),
    // Actions
    fetchProcesses,
    ...createProcessActions(state, rows),
    ...rows,
    handleStatusChanged,
    /** Apply a `process:removed` push event — drop the entry locally. */
    handleRemoved: (event: ProcessRemoved): void => {
      rows.removeFromList(event.workspace_id, event.process_id)
    },
    ...createProcessResets(state),
  }
})
