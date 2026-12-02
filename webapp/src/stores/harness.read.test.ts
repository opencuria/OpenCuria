import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import { useHarnessConversationStore } from '@/stores/harnessConversations'
import { markHarnessSessionRead, listHarnessSessions } from '@/services/harness.api'
import type { HarnessSession } from '@opencuria/chat-core/harness'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
  }
})

const markReadMock = vi.mocked(markHarnessSessionRead)

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return {
    summary: '',
    skill_ids: [],
    manual_unread: false,
    needs_attention: false,
    attention_kind: '',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    id: 'session-1',
    workspace_id: 'ws-1',
    harness_id: 'native',
    parent_id: null,
    title: 'Chat',
    mode: 'build',
    agent_name: 'build',
    model: 'acme/think',
    reasoning_effort: 'high',
    status: 'busy',
    unread: false,
    cost: 0,
    tokens: {},
    ...overrides,
  }
}

describe('harness store read tracking', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('marks an idle session read when it becomes the viewing session', async () => {
    const store = useHarnessStore()
    const conversations = useHarnessConversationStore()
    store.sessions = [makeSession({ status: 'idle', unread: true })]
    conversations.conversations = [
      {
        harness_id: 'native',
        manual_unread: false,
        needs_attention: false,
        attention_kind: '',
        session_id: 'session-1',
        workspace_id: 'ws-1',
        workspace_name: 'Workspace One',
        title: 'Chat',
        status: 'idle',
        mode: 'build',
        agent_name: 'build',
        model: 'acme/think',
        reasoning_effort: 'high',
        unread: true,
        updated_at: '2026-03-29T10:00:00.000Z',
        last_message_at: '2026-03-29T10:00:00.000Z',
      },
    ]

    store.setViewingSession('session-1')
    await vi.waitFor(() => expect(markReadMock).toHaveBeenCalledWith('session-1'))
    expect(store.sessions[0]?.unread).toBe(false)
    expect(conversations.conversations[0]?.unread).toBe(false)
  })

  it('coalesces duplicate read requests for the same viewing session', async () => {
    const store = useHarnessStore()
    const conversations = useHarnessConversationStore()
    store.sessions = [makeSession({ status: 'idle', unread: true })]
    conversations.conversations = [
      {
        harness_id: 'native',
        manual_unread: false,
        needs_attention: false,
        attention_kind: '',
        session_id: 'session-1',
        workspace_id: 'ws-1',
        workspace_name: 'Workspace One',
        title: 'Chat',
        status: 'idle',
        mode: 'build',
        agent_name: 'build',
        model: 'acme/think',
        reasoning_effort: 'high',
        unread: true,
        updated_at: '2026-03-29T10:00:00.000Z',
        last_message_at: '2026-03-29T10:00:00.000Z',
      },
    ]
    let resolve!: () => void
    markReadMock.mockImplementationOnce(
      () =>
        new Promise<void>((r) => {
          resolve = r
        }),
    )
    store.setViewingSession('session-1')
    store.handleSessionStatus('session-1', 'idle')
    expect(markReadMock).toHaveBeenCalledTimes(1)
    resolve()
    await vi.waitFor(() => expect(markReadMock).toHaveBeenCalledTimes(1))
  })

  it('keeps manual unread when an idle event arrives for the viewing session', () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy', unread: true, manual_unread: true })]
    store.setViewingSession('session-1')
    store.handleSessionStatus('session-1', 'idle')
    expect(markReadMock).not.toHaveBeenCalled()
    expect(store.sessions[0]?.unread).toBe(true)
  })

  it('reads the viewed session only while the tab is visible', async () => {
    let visibility: DocumentVisibilityState = 'hidden'
    const visibilityState = vi
      .spyOn(document, 'visibilityState', 'get')
      .mockImplementation(() => visibility)
    try {
      const store = useHarnessStore()
      store.sessions = [makeSession({ status: 'busy', unread: false })]
      store.setViewingSession('session-1')
      store.handleSessionStatus('session-1', 'idle')
      expect(store.sessions[0]?.unread).toBe(true)
      store.setViewingSession('session-1')
      expect(markReadMock).not.toHaveBeenCalled()

      visibility = 'visible'
      store.markViewedSessionRead()
      await vi.waitFor(() => expect(markReadMock).toHaveBeenCalledWith('session-1'))
      expect(store.sessions[0]?.unread).toBe(false)
    } finally {
      visibilityState.mockRestore()
    }
  })

  it('marks unread when an idle event arrives for a session that is not viewed', () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy', unread: false })]
    store.setViewingSession(null)
    store.handleSessionStatus('session-1', 'idle')
    expect(store.sessions[0]?.unread).toBe(true)
    expect(markReadMock).not.toHaveBeenCalled()
  })

  it('clears the active session when a previously listed session disappears', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.setActiveSession('session-1')
    vi.mocked(listHarnessSessions).mockResolvedValueOnce([])
    await store.fetchSessions('ws-1')
    expect(store.activeSessionId).toBeNull()
  })

  it('keeps unread state retryable after a failed persisted read', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'idle', unread: true })]
    const conversations = useHarnessConversationStore()
    conversations.conversations = [
      {
        harness_id: 'native',
        manual_unread: false,
        needs_attention: false,
        attention_kind: '',
        session_id: 'session-1',
        workspace_id: 'ws-1',
        workspace_name: 'Workspace One',
        title: 'Chat',
        status: 'idle',
        mode: 'build',
        agent_name: 'build',
        model: 'acme/think',
        reasoning_effort: 'high',
        unread: true,
        updated_at: '2026-03-29T10:00:00.000Z',
        last_message_at: '2026-03-29T10:00:00.000Z',
      },
    ]
    markReadMock.mockRejectedValueOnce(new Error('offline'))

    await store.markSessionRead('session-1')
    await store.markSessionRead('session-1')

    expect(markReadMock).toHaveBeenCalledTimes(2)
  })

  it('stamps completed_at on the live assistant message when the session goes idle', () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.messagesBySession['session-1'] = [
      {
        id: 'msg-assistant-1',
        session_id: 'session-1',
        role: 'assistant',
        content: '',
        parts: [],
        created_at: '2026-03-29T10:00:00.000Z',
      },
    ]

    store.handleSessionStatus('session-1', 'idle')

    const completed = store.messagesBySession['session-1']?.[0]?.completed_at
    expect(completed).toBeTruthy()
    expect(Date.parse(completed ?? '')).toBeGreaterThan(Date.parse('2026-03-29T10:00:00.000Z'))
  })

  it('keeps the summary of a settled run and drops it when the next run starts', () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'idle', summary: 'Old sentence.' })]

    store.handleSessionStatus('session-1', 'busy')
    expect(store.sessions[0]?.summary).toBe('')

    // A late sentence of the previous run must not reappear while busy.
    store.handleSessionSummary('session-1', 'Late sentence.')
    expect(store.sessions[0]?.summary).toBe('')

    store.handleSessionStatus('session-1', 'idle')
    store.handleSessionSummary('session-1', 'New sentence.')
    expect(store.sessions[0]?.summary).toBe('New sentence.')
  })
})
