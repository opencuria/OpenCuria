import { afterEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { armComposerTransition, COMPOSER_MORPH_MS } from '@/lib/composerTransition'
import { consumePromptTransition } from '@/lib/promptTransition'
import { useComposerMorph } from './useComposerMorph'

function composerSection(): { container: HTMLElement; card: HTMLElement } {
  const container = document.createElement('div')
  const card = document.createElement('div')
  card.dataset['testid'] = 'composer-card'
  const text = document.createElement('div')
  text.dataset['testid'] = 'composer-textarea'
  card.append(text)
  container.append(card)
  return { container, card }
}

describe('useComposerMorph', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('moves the card from the armed home position and settles', () => {
    vi.useFakeTimers()
    vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
      callback(0)
      return 0
    })
    const { container, card } = composerSection()
    const morph = useComposerMorph(ref(container))
    armComposerTransition(new DOMRect(40, -200, 300, 80))

    morph.start()
    expect(morph.entering.value).toBe(true)
    expect(card.style.transform).toBe('')
    expect(card.style.transition).toContain(`${String(COMPOSER_MORPH_MS)}ms`)
    vi.advanceTimersByTime(COMPOSER_MORPH_MS + 60)
    expect(morph.entering.value).toBe(false)
    expect(card.style.transition).toBe('')
  })

  it('does nothing without an armed transition and arms the prompt bubble', () => {
    const { container } = composerSection()
    const morph = useComposerMorph(ref(container))
    morph.start()
    expect(morph.entering.value).toBe(false)
    morph.armPrompt()
    expect(consumePromptTransition()).not.toBeNull()
  })
})
