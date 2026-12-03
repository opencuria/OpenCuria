import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useChatContextSheet } from './useChatContextSheet'

describe('useChatContextSheet', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('opens and closes, and shows a sheet once the composer reported metrics', () => {
    const context = useChatContextSheet()
    expect(context.sheet.value).toBeNull()
    context.toggle()
    expect(context.open.value).toBe(true)
    context.close()
    expect(context.open.value).toBe(false)

    context.setMetrics({ used: 1_000, limit: 10_000, percent: 10 })
    expect(context.sheet.value).toEqual({
      used: 1_000,
      limit: 10_000,
      percent: 10,
      promptTokens: context.usage.value.promptTokens,
      completionTokens: context.usage.value.completionTokens,
    })
  })
})
