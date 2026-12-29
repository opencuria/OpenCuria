import { describe, expect, it, vi } from 'vitest'
import { reactive, ref } from 'vue'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { useChatTranscript } from './useChatTranscript'

const harness = reactive({
  activeSession: null as HarnessSession | null,
  activeSessionId: null as string | null,
  activeMessages: [] as HarnessMessage[],
  messagesBySession: {},
  loadErrors: {},
  loading: false,
})
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))
const unsentMessages = reactive({ firstPrompts: {} })
vi.mock('@/stores/unsentMessages', () => ({ useUnsentMessageStore: () => unsentMessages }))

/** The transcript of `ws-1`; `awaited` while the route's chat is not loaded yet. */
function setup() {
  const awaited = ref(false)
  const transcript = useChatTranscript(
    () => 'ws-1',
    () => awaited.value,
  )
  return { ...transcript, awaited }
}

function message(id: string, overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return { id, session_id: 's1', role: 'assistant', content: '', parts: [], ...overrides }
}

describe('useChatTranscript', () => {
  it('streams into the running answer of a busy chat only', () => {
    const transcript = setup()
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
    const transcript = setup()
    harness.activeSessionId = null
    unsentMessages.firstPrompts = { 'ws-1': message('pending', { role: 'user' }) }
    expect(transcript.messages.value.map((item) => item.id)).toEqual(['pending'])
    unsentMessages.firstPrompts = {}
    expect(transcript.messages.value).toEqual([])
  })

  it('shows the loading skeleton only before any message', () => {
    const transcript = setup()
    harness.loading = true
    harness.activeSessionId = 's1'
    harness.messagesBySession = { s1: [] }
    harness.activeMessages = []
    expect(transcript.loading.value).toBe(true)
    harness.activeMessages = [message('m')]
    expect(transcript.loading.value).toBe(false)
  })

  it('never passes a chat that is not loaded off as an empty one', () => {
    const transcript = setup()
    harness.loading = false
    harness.activeSessionId = 's1'
    harness.activeMessages = []
    harness.messagesBySession = {}
    expect(transcript.loading.value).toBe(true)
    expect(transcript.loadError.value).toBeNull()

    harness.loadErrors = { s1: 'No answer' }
    expect(transcript.loading.value).toBe(false)
    expect(transcript.loadError.value).toBe('No answer')

    harness.messagesBySession = { s1: [] }
    expect(transcript.loading.value).toBe(false)
    expect(transcript.loadError.value).toBeNull()
  })

  it('shows the skeleton instead of a new chat while the chat of the route is loaded', () => {
    const transcript = setup()
    harness.loading = false
    harness.activeSessionId = null
    unsentMessages.firstPrompts = { 'ws-1': message('pending', { role: 'user' }) }
    transcript.awaited.value = true
    expect(transcript.messages.value).toEqual([])
    expect(transcript.loading.value).toBe(true)
  })
})
