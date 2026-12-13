import { describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { useChatTranscript } from './useChatTranscript'

const harness = reactive({
  activeSession: null as HarnessSession | null,
  activeSessionId: null as string | null,
  activeMessages: [] as HarnessMessage[],
  pendingPrompts: {},
  loading: false,
})
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))

function message(id: string, overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return { id, session_id: 's1', role: 'assistant', content: '', parts: [], ...overrides }
}

describe('useChatTranscript', () => {
  it('streams into the running answer of a busy chat only', () => {
    const transcript = useChatTranscript(() => 'ws-1')
    harness.activeSessionId = 's1'
    harness.activeSession = buildHarnessSession({ id: 's1', status: 'busy' })
    harness.activeMessages = [
      message('old', { completed_at: '2026-01-01T00:00:00Z' }),
      message('running'),
      message('user', { role: 'user' }),
      message('other-chat', { session_id: 's2' }),
    ]
    expect(transcript.streamingMessageId.value).toBe('running')
    harness.activeMessages = [message('done', { completed_at: '2026-01-01T00:00:00Z' })]
    expect(transcript.streamingMessageId.value).toBeNull()
    harness.activeMessages = [message('running')]
    harness.activeSession = buildHarnessSession({ id: 's1', status: 'idle' })
    expect(transcript.streamingMessageId.value).toBeNull()
  })

  it('shows a new chat prompt until the server created the chat', () => {
    const transcript = useChatTranscript(() => 'ws-1')
    harness.activeSessionId = null
    harness.pendingPrompts = { 'ws-1': message('pending', { role: 'user' }) }
    expect(transcript.messages.value.map((item) => item.id)).toEqual(['pending'])
    harness.pendingPrompts = {}
    expect(transcript.messages.value).toEqual([])
  })

  it('shows the loading skeleton only before any message', () => {
    const transcript = useChatTranscript(() => 'ws-1')
    harness.loading = true
    harness.activeSessionId = 's1'
    harness.activeMessages = []
    expect(transcript.loading.value).toBe(true)
    harness.activeMessages = [message('m')]
    expect(transcript.loading.value).toBe(false)
  })
})
