import { describe, expect, it } from 'vitest'
import { ref } from 'vue'
import { useComposerContext } from './useComposerContext'

describe('useComposerContext', () => {
  it('prefers the reported limit and falls back to the catalog limit', () => {
    const used = ref<number | undefined>(50_000)
    const limit = ref<number | undefined>(100_000)
    const context = useComposerContext({
      used: () => used.value,
      limit: () => limit.value,
      fallbackLimit: () => 200_000,
    })
    expect(context.metrics.value).toEqual({ used: 50_000, limit: 100_000, percent: 50 })

    limit.value = 0
    expect(context.contextLimit.value).toBe(200_000)
    expect(context.contextPercent.value).toBe(25)
  })

  it('reports no percent without a known limit and never a negative usage', () => {
    const context = useComposerContext({
      used: () => -5,
      limit: () => undefined,
      fallbackLimit: () => 0,
    })
    expect(context.metrics.value).toEqual({ used: 0, limit: 0, percent: 0 })
  })
})
