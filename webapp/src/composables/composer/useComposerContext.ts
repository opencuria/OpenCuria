/** Context window usage of the composer's run: tokens used, limit and percent. */
import { computed } from 'vue'

export interface ComposerContextSource {
  used: () => number | undefined
  /** The run's reported limit; zero or absent falls back to `fallbackLimit`. */
  limit: () => number | undefined
  /** The selected model's catalog limit (zero when unknown). */
  fallbackLimit: () => number
}

export function useComposerContext(source: ComposerContextSource) {
  const contextLimit = computed(() => {
    const limit = source.limit()
    return limit !== undefined && limit > 0 ? limit : source.fallbackLimit()
  })
  const contextUsed = computed(() => Math.max(0, source.used() ?? 0))
  const contextPercent = computed(() =>
    contextLimit.value <= 0 ? 0 : Math.round((contextUsed.value / contextLimit.value) * 100),
  )
  const metrics = computed(() => ({
    used: contextUsed.value,
    limit: contextLimit.value,
    percent: contextPercent.value,
  }))
  return { contextLimit, contextPercent, metrics }
}
