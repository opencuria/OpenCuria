import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick, ref } from 'vue'
import type { ReturnedTexts } from '@opencuria/chat-core/unsentMessages'

import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { mountComposable } from '../composableHost.fixtures'
import { useReturnedTexts } from './useReturnedTexts'

function setup(first: string) {
  const chat = ref(first)
  const revise = vi.fn<(texts: ReturnedTexts) => void>()
  const { wrapper } = mountComposable(() => {
    useReturnedTexts(() => chat.value, revise)
  })
  const texts = () => revise.mock.calls.map(([returned]) => returned.text).filter(Boolean)
  return { chat, revise, texts, wrapper }
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('useReturnedTexts', () => {
  it('takes over what the chat left behind and what comes back later, each once', async () => {
    const unsent = useUnsentMessageStore()
    unsent.giveBack('s1', { prompt: 'before' })
    const { texts, revise } = setup('s1')
    await nextTick()
    expect(texts()).toEqual(['before'])

    const held = unsent.hold('s1', 'later', [], ['id-1'])
    unsent.giveBack('s2', { prompt: 'of another chat' })
    await nextTick()
    expect(texts()).toEqual(['before'])
    held.giveBack()
    await nextTick()
    expect(texts()).toEqual(['before', 'later'])

    unsent.settle(['s1'], new Set(['id-1']))
    await nextTick()
    expect(revise).toHaveBeenLastCalledWith({ text: '', skillIds: [], arrived: ['later'] })
  })

  it('follows the composer to its next chat and tells which one is on screen', async () => {
    const unsent = useUnsentMessageStore()
    unsent.giveBack('s2', { prompt: 'waits in s2' })
    const { chat, texts, wrapper } = setup('s1')
    await nextTick()
    expect(texts()).toEqual([])
    expect(useHarnessStore().composerChat).toBe('s1')
    chat.value = 's2'
    await nextTick()
    expect(texts()).toEqual(['waits in s2'])
    expect(useHarnessStore().composerChat).toBe('s2')
    wrapper.unmount()
    expect(useHarnessStore().composerChat).toBeNull()
  })
})
