import { describe, expect, it } from 'vitest'
import { ref } from 'vue'
import type { HarnessId } from '@opencuria/chat-core/harness'

import { useChatInputCache } from './useChatInputCache'

describe('useChatInputCache', () => {
  it('keeps one draft per workspace, chat and engine', () => {
    const workspace = ref('ws-1')
    const chat = ref<string | null>(null)
    const cache = useChatInputCache(workspace, chat, 'native')
    cache.saveToCache('new chat draft')
    chat.value = 's1'
    expect(cache.loadFromCache()).toBe('')
    cache.saveToCache('reply draft')
    workspace.value = 'ws-2'
    expect(cache.loadFromCache()).toBe('')
    workspace.value = 'ws-1'
    expect(cache.loadFromCache()).toBe('reply draft')
    chat.value = null
    expect(cache.loadFromCache()).toBe('new chat draft')
    expect(useChatInputCache('ws-1', null, 'claude').loadFromCache()).not.toBe('new chat draft')
  })

  it('clears a sent draft', () => {
    const cache = useChatInputCache('ws-3', 's9')
    cache.saveToCache('to send')
    cache.clearCache()
    expect(cache.loadFromCache()).toBe('')
    expect(useChatInputCache('ws-3', 's9').loadFromCache()).toBe('')
  })

  it('takes a draft along to another engine, after the one that is there', () => {
    const engine = ref<HarnessId>('claude')
    const cache = useChatInputCache('ws-4', null, engine)
    cache.saveToCache('for Claude')
    engine.value = 'native'
    cache.saveToCache('typed')
    expect(cache.moveToEngine('claude', 'typed')).toBe('for Claude\n\ntyped')
    expect(cache.loadFromCache()).toBe('')
    engine.value = 'claude'
    expect(cache.loadFromCache()).toBe('for Claude\n\ntyped')
  })
})
