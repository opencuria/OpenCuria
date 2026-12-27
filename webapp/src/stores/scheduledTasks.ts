import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { loadFailure } from '@opencuria/client/failures'
import { useAuthStore } from '@/stores/auth'
import {
  createScheduledTask,
  deleteScheduledTask,
  listScheduledTasks,
  updateScheduledTask,
} from '@/services/scheduledTasks.api'
import type {
  ScheduledTask,
  ScheduledTaskInput,
  ScheduledTaskPatch,
} from '@opencuria/chat-core/scheduledTasks'

/** Initial values for a new task, e.g. from a calendar slot. */
export interface ScheduledTaskPrefill {
  workspace_id?: string
  /** YYYY-MM-DD of a one-time run */
  date?: string
  /** 0 = Monday … 6 = Sunday */
  weekdays?: number[]
  /** HH:MM */
  times?: string[]
  /** IANA zone the times are meant in. */
  timezone_name?: string
}

const byNextRun = (a: ScheduledTask, b: ScheduledTask) => a.next_run_at.localeCompare(b.next_run_at)

type AuthStore = ReturnType<typeof useAuthStore>

/**
 * Tasks of the active organization. `generation` changes with the organization,
 * `load` with every list request and `mutation` with every write, so responses
 * that arrive late are dropped or merged.
 */
function createTaskListState(authStore: AuthStore) {
  const tasks = ref<ScheduledTask[]>([])
  const selectedTaskId = ref<string | null>(null)
  const dialogOpen = ref(false)
  const loading = ref(false)
  /** True once a list request settled for this organization; polls then refresh silently. */
  const loaded = ref(false)
  const loadError = ref('')
  const organizationId = ref<string | null>(authStore.activeOrganizationId)
  const counters = { generation: 0, load: 0, mutation: 0 }
  const pending: { load: Promise<void> | null } = { load: null }

  function invalidatePendingLoad(): void {
    counters.mutation += 1
    counters.load += 1
    pending.load = null
    loading.value = false
  }

  function syncOrganization(): number {
    const current = authStore.activeOrganizationId
    if (organizationId.value !== current) {
      organizationId.value = current
      counters.generation += 1
      pending.load = null
      counters.load += 1
      tasks.value = []
      selectedTaskId.value = null
      dialogOpen.value = false
      loadError.value = ''
      loading.value = false
      loaded.value = false
    }
    return counters.generation
  }

  /** The organization is still the one a request started in. */
  function sameOrganization(requestGeneration: number): boolean {
    return (
      counters.generation === requestGeneration &&
      organizationId.value === authStore.activeOrganizationId
    )
  }

  function upsert(task: ScheduledTask): void {
    tasks.value = [...tasks.value.filter((item) => item.id !== task.id), task].sort(byNextRun)
  }

  return {
    tasks,
    selectedTaskId,
    dialogOpen,
    loading,
    loaded,
    loadError,
    organizationId,
    counters,
    pending,
    invalidatePendingLoad,
    syncOrganization,
    sameOrganization,
    upsert,
  }
}

type TaskListState = ReturnType<typeof createTaskListState>

/** One list request at a time; a forced refresh supersedes the pending one. */
function createRefresh(state: TaskListState) {
  const { tasks, loading, loaded, loadError, counters, pending } = state

  /** A list that started before a write keeps the written tasks. */
  function applyList(result: ScheduledTask[], requestMutationGeneration: number): void {
    // Clear a previous error only on success so a failing poll does not blink.
    loadError.value = ''
    if (requestMutationGeneration === counters.mutation) {
      tasks.value = [...result].sort(byNextRun)
      return
    }
    const refreshed = new Map(result.map((task) => [task.id, task]))
    for (const task of tasks.value) refreshed.set(task.id, task)
    tasks.value = [...refreshed.values()].sort(byNextRun)
  }

  async function refresh(force = false): Promise<void> {
    const requestGeneration = state.syncOrganization()
    if (!state.organizationId.value) {
      tasks.value = []
      return
    }
    if (pending.load && !force) return pending.load
    if (force) counters.load += 1
    const requestMutationGeneration = counters.mutation
    loading.value = true
    const requestId = ++counters.load
    const current = () => counters.generation === requestGeneration && requestId === counters.load
    const request = listScheduledTasks()
      .then((result) => {
        if (state.sameOrganization(requestGeneration) && requestId === counters.load)
          applyList(result, requestMutationGeneration)
      })
      .catch((error: unknown) => {
        if (!current()) return
        const shown = loaded.value && !loadError.value
        loadError.value = loadFailure(error, 'Could not load scheduled tasks.', shown) ?? ''
        throw error
      })
      .finally(() => {
        if (!current()) return
        loading.value = false
        loaded.value = true
        pending.load = null
      })
    pending.load = request
    return request
  }

  return refresh
}

/** Writes drop pending lists and apply their result only in the organization they started in. */
function createMutations(state: TaskListState) {
  async function write(send: () => Promise<ScheduledTask>): Promise<ScheduledTask> {
    const requestGeneration = state.syncOrganization()
    state.invalidatePendingLoad()
    const task = await send()
    if (state.sameOrganization(requestGeneration)) {
      state.invalidatePendingLoad()
      state.upsert(task)
    }
    return task
  }

  async function remove(id: string): Promise<void> {
    const requestGeneration = state.syncOrganization()
    state.invalidatePendingLoad()
    await deleteScheduledTask(id)
    if (!state.sameOrganization(requestGeneration)) return
    state.invalidatePendingLoad()
    state.tasks.value = state.tasks.value.filter((task) => task.id !== id)
    if (state.selectedTaskId.value === id) state.selectedTaskId.value = null
  }

  return {
    create: (input: ScheduledTaskInput) => write(() => createScheduledTask(input)),
    update: (id: string, input: ScheduledTaskPatch) => write(() => updateScheduledTask(id, input)),
    remove,
  }
}

export const useScheduledTaskStore = defineStore('scheduledTasks', () => {
  const authStore = useAuthStore()
  const state = createTaskListState(authStore)
  const { tasks, selectedTaskId, dialogOpen, syncOrganization } = state
  const newTaskPrefill = ref<ScheduledTaskPrefill | null>(null)

  const selectedTask = computed(
    () => tasks.value.find((task) => task.id === selectedTaskId.value) ?? null,
  )

  watch(
    () => authStore.activeOrganizationId,
    () => {
      syncOrganization()
    },
  )

  function openNew(prefill: ScheduledTaskPrefill | null = null): void {
    syncOrganization()
    selectedTaskId.value = null
    newTaskPrefill.value = prefill
    dialogOpen.value = true
  }

  function openTask(id: string): void {
    syncOrganization()
    selectedTaskId.value = id
    dialogOpen.value = true
  }

  function closeDialog(): void {
    dialogOpen.value = false
  }

  return {
    tasks,
    selectedTaskId,
    selectedTask,
    newTaskPrefill,
    dialogOpen,
    loading: state.loading,
    loaded: state.loaded,
    loadError: state.loadError,
    refresh: createRefresh(state),
    ...createMutations(state),
    upsert: state.upsert,
    openNew,
    openTask,
    closeDialog,
  }
})
