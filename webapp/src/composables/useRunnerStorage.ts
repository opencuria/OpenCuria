import { errorMessage } from '@opencuria/client/failures'
import { ref, watch, onMounted, onUnmounted, type Ref } from 'vue'
import { usePolling } from './usePolling'
import * as api from '@/services/runnerStorage.api'
import type { RunnerStorage, DeletionRequest } from '@opencuria/client/types/runners'

/** Deletion requests that approve images or workspaces on this runner. */
function deletionsOnRunner(requests: DeletionRequest[], runnerId: string): DeletionRequest[] {
  return requests.filter(
    (r) =>
      r.approval.images.some((i) => i.runner_id === runnerId) ||
      r.approval.workspaces.some((w) => w.runner_id === runnerId),
  )
}

/** Every runtime reported a complete, fresh scan received after the refresh request. */
function scannedSince(snapshot: RunnerStorage, requestedAt: string): boolean {
  return (
    snapshot.latest_complete &&
    snapshot.runtimes.length > 0 &&
    snapshot.runtimes.every((r) => r.fresh && r.received_at && r.received_at > requestedAt)
  )
}

export function useRunnerStorage(runnerId: Ref<string>) {
  const data = ref<RunnerStorage | null>(null)
  const deletions = ref<DeletionRequest[]>([])
  const error = ref('')
  const loading = ref(false)
  const refreshPending = ref(false)
  let requestedAt = ''
  let version = 0
  let active = true
  function apply(snapshot: RunnerStorage, requests: DeletionRequest[], id: string): void {
    data.value = snapshot
    deletions.value = deletionsOnRunner(requests, id)
    error.value = ''
    if (refreshPending.value && scannedSince(snapshot, requestedAt)) refreshPending.value = false
  }
  async function load() {
    const id = runnerId.value
    const token = ++version
    const current = () => active && token === version
    loading.value = true
    try {
      const [snapshot, requests] = await Promise.all([
        api.getRunnerStorage(id),
        api.listDeletions(),
      ])
      if (current() && id === runnerId.value) apply(snapshot, requests, id)
    } catch (e) {
      if (current()) error.value = errorMessage(e, 'Storage inspection failed')
    } finally {
      if (current()) loading.value = false
    }
  }
  async function refresh() {
    const id = runnerId.value
    try {
      const result = await api.refreshRunnerStorage(id)
      if (!active || id !== runnerId.value) return
      requestedAt = result.requested_at
      refreshPending.value = true
      await load()
    } catch (e) {
      if (active && id === runnerId.value) error.value = errorMessage(e, 'Scan request failed')
    }
  }
  const polling = usePolling(load, 5000)
  watch(runnerId, () => {
    version++
    data.value = null
    deletions.value = []
    error.value = ''
    refreshPending.value = false
    void load()
  })
  onMounted(polling.start)
  onUnmounted(() => {
    active = false
    version++
  })
  return { data, deletions, error, loading, refreshPending, load, refresh }
}
