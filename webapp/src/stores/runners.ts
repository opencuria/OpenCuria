/**
 * Runner Pinia store.
 *
 * Manages runner state with REST API integration and
 * Socket.IO real-time updates.
 */

import { errorMessage } from '@opencuria/client/failures'
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

import type { Runner, RunnerCreateResult, RunnerUpdateInput } from '@opencuria/client/types/runners'
import type { RunnerStatus } from '@opencuria/client/types/runners'
import * as runnersApi from '@/services/runners.api'
import { loadFailure } from '@opencuria/client/failures'
import { useNotificationStore } from './notifications'

/** The runner list with its load state and live status updates. */
function createRunnerList() {
  const runners = ref<Runner[]>([])
  const loading = ref(false)
  /** True once a list request settled; later refreshes keep the current list on screen. */
  const loaded = ref(false)
  const error = ref<string | null>(null)

  const onlineRunners = computed(() => runners.value.filter((r) => r.status === 'online'))

  const offlineRunners = computed(() => runners.value.filter((r) => r.status === 'offline'))

  function runnerById(id: string): Runner | undefined {
    return runners.value.find((r) => r.id === id)
  }

  async function fetchRunners(): Promise<void> {
    loading.value = true
    try {
      runners.value = await runnersApi.listRunners()
      // Cleared only on success so a failing background refresh does not blink.
      error.value = null
    } catch (e: unknown) {
      error.value = loadFailure(e, 'Failed to load runners', loaded.value && error.value === null)
    } finally {
      loading.value = false
      loaded.value = true
    }
  }

  /** Socket.IO: a runner connected or disconnected. */
  function updateRunnerStatus(runnerId: string, status: RunnerStatus): void {
    const runner = runners.value.find((r) => r.id === runnerId)
    if (runner) {
      runner.status = status
    }
  }

  return {
    runners,
    loading,
    loaded,
    error,
    onlineRunners,
    offlineRunners,
    runnerById,
    fetchRunners,
    updateRunnerStatus,
  }
}

type RunnerList = ReturnType<typeof createRunnerList>

/** Software updates of a runner; how they go on arrives as `runner:update_changed`. */
function createRunnerSoftwareUpdates(list: RunnerList) {
  function show(updated: Runner): void {
    list.runners.value = list.runners.value.map((r) => (r.id === updated.id ? updated : r))
  }

  /** Let the runner update itself to the version of this OpenCuria. */
  async function startRunnerUpdate(id: string): Promise<void> {
    const notifications = useNotificationStore()
    try {
      show(await runnersApi.startRunnerUpdate(id))
    } catch (e: unknown) {
      notifications.error('Update not started', errorMessage(e, 'Please try again.'))
      // What was on screen allowed it; the runner has moved on.
      await list.fetchRunners()
    }
  }

  /** Whether the runner takes new versions without being told. */
  async function setRunnerAutoUpdate(id: string, enabled: boolean): Promise<void> {
    const notifications = useNotificationStore()
    try {
      show(await runnersApi.updateRunner(id, { auto_update: enabled }))
    } catch (e: unknown) {
      notifications.error('Setting not saved', errorMessage(e, 'Please try again.'))
    }
  }

  return { startRunnerUpdate, setRunnerAutoUpdate }
}

/** Register, configure, rotate and delete runners; each reports its outcome as a toast. */
function createRunnerActions(list: RunnerList) {
  const { runners } = list

  /** `instance`: an instance runner serving every organization (instance admins only). */
  async function createRunner(name: string, instance = false): Promise<RunnerCreateResult | null> {
    const notifications = useNotificationStore()
    try {
      const result = await runnersApi.createRunner({ name, instance })
      // Refresh runners list
      await list.fetchRunners()
      notifications.success(
        'Runner registered',
        `Runner "${result.name || result.id}" created successfully.`,
      )
      return result
    } catch (e: unknown) {
      const msg = errorMessage(e, 'Failed to create runner')
      notifications.error('Registration failed', msg)
      return null
    }
  }

  async function updateRunner(
    id: string,
    data: RunnerUpdateInput,
    options: { silent?: boolean } = {},
  ): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      const updated = await runnersApi.updateRunner(id, data)
      const index = runners.value.findIndex((r) => r.id === id)
      if (index !== -1) runners.value[index] = updated
      if (!options.silent)
        notifications.success('Runner updated', 'QEMU limits and defaults were saved.')
      return true
    } catch (e: unknown) {
      const msg = errorMessage(e, 'Failed to update runner')
      if (!options.silent) notifications.error('Update failed', msg)
      return false
    }
  }

  /** Replace the runner's token; the old one and its connection end now. */
  async function rotateRunnerToken(id: string): Promise<RunnerCreateResult | null> {
    const notifications = useNotificationStore()
    try {
      const result = await runnersApi.rotateRunnerToken(id)
      list.updateRunnerStatus(id, 'offline')
      return result
    } catch (e: unknown) {
      notifications.error('Token not rotated', errorMessage(e, 'Please try again.'))
      return null
    }
  }

  /**
   * Hand a runner to the instance (all organizations) or to the active
   * organization; the server refuses while other organizations still use it.
   */
  async function setRunnerInstance(id: string, instance: boolean): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      await runnersApi.updateRunner(id, { instance })
      await list.fetchRunners()
      notifications.success(
        'Runner moved',
        instance ? 'It serves all organizations now.' : 'It serves this organization only now.',
      )
      return true
    } catch (e: unknown) {
      notifications.error('Runner not moved', errorMessage(e, 'Please try again.'))
      return false
    }
  }

  /** Delete a runner that never hosted a workspace; the server refuses others. */
  async function deleteRunner(id: string): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      await runnersApi.deleteRunner(id)
      runners.value = runners.value.filter((r) => r.id !== id)
      notifications.success('Runner deleted', 'Its token no longer works.')
      return true
    } catch (e: unknown) {
      notifications.error('Runner not deleted', errorMessage(e, 'Please try again.'))
      return false
    }
  }

  return { createRunner, updateRunner, setRunnerInstance, rotateRunnerToken, deleteRunner }
}

export const useRunnerStore = defineStore('runners', () => {
  const list = createRunnerList()
  return { ...list, ...createRunnerActions(list), ...createRunnerSoftwareUpdates(list) }
})
