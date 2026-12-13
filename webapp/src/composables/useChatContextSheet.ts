/**
 * The context sheet of the open chat: token usage from the transcript plus
 * the limit and percent the composer computed for its model.
 */
import { computed, ref } from 'vue'
import type { ContextSheetState } from '@opencuria/chat-core/composerSheets'
import { resolveSessionUsedTokens } from '@opencuria/chat-core/harnessUsage'
import { useHarnessStore } from '@/stores/harness'

type ContextMetrics = Pick<ContextSheetState, 'used' | 'limit' | 'percent'>

export function useChatContextSheet() {
  const harness = useHarnessStore()
  const open = ref(false)
  const metrics = ref<ContextMetrics | null>(null)
  const usage = computed(() => resolveSessionUsedTokens(harness.activeMessages))
  const sheet = computed<ContextSheetState | null>(() => {
    if (!metrics.value) return null
    return {
      ...metrics.value,
      promptTokens: usage.value.promptTokens,
      completionTokens: usage.value.completionTokens,
    }
  })

  function toggle(): void {
    open.value = !open.value
  }

  function close(): void {
    open.value = false
  }

  function setMetrics(value: ContextMetrics): void {
    metrics.value = value
  }

  return { open, usage, sheet, toggle, close, setMetrics }
}
