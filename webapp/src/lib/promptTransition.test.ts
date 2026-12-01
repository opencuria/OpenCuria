import { afterEach, describe, expect, it, vi } from 'vitest'

import { armPromptTransition, consumePromptTransition } from './promptTransition'

const rect = (top: number) => ({ top, left: 0, width: 100, height: 20 }) as DOMRect

describe('promptTransition', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    consumePromptTransition()
  })

  it('hands an armed rect to exactly one bubble', () => {
    armPromptTransition(rect(500))
    expect(consumePromptTransition()?.top).toBe(500)
    expect(consumePromptTransition()).toBeNull()
  })
})
