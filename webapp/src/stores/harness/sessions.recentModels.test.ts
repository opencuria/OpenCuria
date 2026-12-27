/**
 * Save-on-send: successful create/send records model+effort usage
 * (fire-and-forget); failures record nothing.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import { createHarnessSession, saveRecentModel } from '@/services/harness.api'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { buildNewChatDraft } from '@/stores/harness.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    createHarnessSession: vi.fn(),
    sendHarnessMessage: vi.fn(),
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
    saveRecentModel: vi.fn(),
  }
})

vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({ error: vi.fn(), success: vi.fn(), info: vi.fn() }),
}))

vi.mock('@/stores/harnessConversations', async () => {
  const actual = await vi.importActual<typeof import('@/stores/harnessConversations')>(
    '@/stores/harnessConversations',
  )
  return {
    ...actual,
    useHarnessConversationStore: () => ({
      fetchConversations: vi.fn().mockResolvedValue(undefined),
    }),
  }
})

const createMock = vi.mocked(createHarnessSession)
const saveMock = vi.mocked(saveRecentModel)
saveMock.mockResolvedValue({
  model: 'x',
  effort: '',
  harness_id: 'native',
  mode: 'build',
  last_used_at: '',
})

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'acme/think',
    reasoning_effort: 'high',
    ...overrides,
  })
}

describe('harness store recent-models save-on-send', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('records usage after createSession succeeds', async () => {
    createMock.mockResolvedValue(makeSession())
    const store = useHarnessStore()
    const session = await store.createSession(
      buildNewChatDraft({ model: 'acme/think', reasoningEffort: 'high' }),
    )
    expect(session?.id).toBe('session-1')
    expect(saveMock).toHaveBeenCalledWith({
      model: 'acme/think',
      effort: 'high',
      harness_id: 'native',
      mode: 'build',
    })
  })

  it('records the resolved Codex model and effort after creating a chat with defaults', async () => {
    createMock.mockResolvedValue(
      makeSession({
        harness_id: 'codex',
        model: 'chatgpt/gpt-6.1-sol',
        reasoning_effort: 'high',
      }),
    )
    const store = useHarnessStore()
    await store.createSession(buildNewChatDraft({ harnessId: 'codex' }))
    expect(saveMock).toHaveBeenCalledWith({
      model: 'chatgpt/gpt-6.1-sol',
      effort: 'high',
      harness_id: 'codex',
      mode: 'build',
    })
  })

  it('persists Claude selection with its engine', async () => {
    createMock.mockResolvedValue(makeSession({ harness_id: 'claude', model: 'sonnet' }))
    const store = useHarnessStore()
    const session = await store.createSession(
      buildNewChatDraft({ model: 'sonnet', reasoningEffort: 'high', harnessId: 'claude' }),
    )
    expect(session?.harness_id).toBe('claude')
    expect(createMock).toHaveBeenCalledWith('ws-1', {
      prompt: 'hello',
      client_message_id: expect.any(String) as string,
      mode: 'build',
      model: 'sonnet',
      agent_name: 'build',
      skill_ids: [],
      reasoning_effort: 'high',
      harness_id: 'claude',
    })
    expect(saveMock).toHaveBeenCalledWith({
      model: 'sonnet',
      effort: 'high',
      harness_id: 'claude',
      mode: 'build',
    })
  })

  it('records nothing when createSession fails', async () => {
    createMock.mockRejectedValue(new Error('down'))
    const store = useHarnessStore()
    const session = await store.createSession(buildNewChatDraft({ model: 'acme/think' }))
    expect(session).toBeNull()
    expect(saveMock).not.toHaveBeenCalled()
  })
})
