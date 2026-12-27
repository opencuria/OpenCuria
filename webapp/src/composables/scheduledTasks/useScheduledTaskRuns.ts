import { errorMessage } from '@opencuria/client/failures'
import { onUnmounted, ref, watch, type Ref } from 'vue'

import { isScheduleRunActive, type ScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks'
import { listScheduledTaskRuns } from '@/services/scheduledTasks.api'
import { usePolling } from '@/composables/usePolling'

/**
 * Run history of the scheduled task selected in the dialog. It loads while
 * the Runs tab shows, polls while a run is active and drops responses for
 * another selection or a hidden tab.
 */
export function useScheduledTaskRuns(options: {
  selectedId: Ref<string | null>
  tab: Ref<'settings' | 'runs'>
  open: () => boolean
}) {
  const { selectedId, tab, open } = options
  const runs = ref<ScheduledTaskRun[]>([])
  const loadingRuns = ref(false)
  const runsError = ref('')
  let requestGeneration = 0

  const shown = () => open() && tab.value === 'runs'

  async function loadRuns(id: string): Promise<void> {
    const request = ++requestGeneration
    const current = () => request === requestGeneration && selectedId.value === id && shown()
    loadingRuns.value = true
    runsError.value = ''
    try {
      const result = await listScheduledTaskRuns(id)
      if (current()) runs.value = result
    } catch (error) {
      if (current()) {
        runsError.value = errorMessage(error, 'Could not load run history.')
        runs.value = []
      }
    } finally {
      if (request === requestGeneration && shown()) loadingRuns.value = false
    }
  }

  /** Another task is selected: forget the history and drop responses in flight. */
  function resetRuns(): void {
    requestGeneration += 1
    runs.value = []
  }

  const polling = usePolling(async () => {
    if (!shown() || !selectedId.value || !runs.value.some(isScheduleRunActive)) return
    await loadRuns(selectedId.value)
  }, 10_000)

  watch(tab, (value) => {
    if (value === 'runs' && open()) {
      if (selectedId.value) void loadRuns(selectedId.value)
      polling.start()
    } else polling.stop()
  })

  /** The dialog opened. */
  function show(): void {
    if (tab.value === 'runs' && selectedId.value) void loadRuns(selectedId.value)
    polling.start()
  }

  /** The dialog closed: drop responses in flight and stop polling. */
  function hide(): void {
    requestGeneration += 1
    loadingRuns.value = false
    polling.stop()
  }

  onUnmounted(() => {
    polling.stop()
    requestGeneration += 1
  })

  return { runs, loadingRuns, runsError, loadRuns, resetRuns, show, hide }
}
