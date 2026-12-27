import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import { useNotificationStore } from '@/stores/notifications'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { ApiRequestError } from '@opencuria/client/api'
import {
  abortHarnessSession,
  editHarnessMessage,
  forkHarnessSession,
  listHarnessParts,
} from '@/services/harness.api'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { editOf } from '@opencuria/chat-core/unsentMessages'
import { emptyTimeline } from '@/stores/harness.fixtures'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    abortHarnessSession: vi.fn(),
    forkHarnessSession: vi.fn(),
    editHarnessMessage: vi.fn(),
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
    saveRecentModel: vi.fn().mockResolvedValue(undefined),
  }
})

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

const abortMock = vi.mocked(abortHarnessSession)
const forkMock = vi.mocked(forkHarnessSession)
const editMock = vi.mocked(editHarnessMessage)
const partsMock = vi.mocked(listHarnessParts)

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'acme/think',
    reasoning_effort: 'high',
    ...overrides,
  })
}

function makeMessage(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'msg-1',
    session_id: 'session-1',
    role: 'user',
    content: 'original prompt',
    parts: [],
    ...overrides,
  }
}

describe('harness store fork/edit', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    partsMock.mockResolvedValue({ ...emptyTimeline, session: makeSession(), messages: [] })
  })

  it('forks through an assistant answer and activates the copied session', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.messagesBySession['session-1'] = [
      makeMessage(),
      makeMessage({ id: 'answer-1', role: 'assistant', content: 'Completed answer' }),
    ]
    store.setActiveSession('session-1')
    const forked = makeSession({ id: 'session-fork' })
    forkMock.mockResolvedValueOnce(forked)

    const result = await store.forkSession('session-1', 'answer-1')

    expect(forkMock).toHaveBeenCalledWith('session-1', {
      message_id: 'answer-1',
    })
    expect(result).toEqual(forked)
    expect(store.sessions.map((row) => row.id)).toContain('session-fork')
    expect(store.activeSessionId).toBe('session-fork')
    expect(partsMock).toHaveBeenCalledWith('session-fork', undefined, { limit: 20 })
  })

  it('stays in the chat the user opened while the copy was made', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession(), makeSession({ id: 'session-2' })]
    store.setActiveSession('session-1')
    forkMock.mockImplementationOnce(() => {
      store.setActiveSession('session-2')
      return Promise.resolve(makeSession({ id: 'session-fork' }))
    })

    await store.forkSession('session-1')

    expect(store.sessions.map((row) => row.id)).toContain('session-fork')
    expect(store.activeSessionId).toBe('session-2')
  })

  it('forkSession notifies on failure and keeps the active session', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.setActiveSession('session-1')
    forkMock.mockRejectedValueOnce(new Error('offline'))
    const notifications = useNotificationStore()
    const spy = vi.spyOn(notifications, 'error')

    const result = await store.forkSession('session-1', 'msg-1')

    expect(result).toBeNull()
    expect(spy).toHaveBeenCalledWith('Fork failed', 'offline')
    expect(store.activeSessionId).toBe('session-1')
  })

  it('replaces the edited suffix immediately, even with the same prompt and stale stop fetches', async () => {
    const store = useHarnessStore()
    const idle = makeSession()
    const busy = makeSession({ status: 'busy' })
    store.sessions = [idle]
    const history = [
      makeMessage({ id: 'earlier-user', position: 0 }),
      makeMessage({
        id: 'earlier-answer',
        role: 'assistant',
        content: 'Keep this answer',
        completed_at: '2026-10-21T10:00:00Z',
        position: 1,
      }),
    ]
    const original = [
      ...history,
      makeMessage({ position: 2 }),
      makeMessage({
        id: 'discarded-answer',
        role: 'assistant',
        content: 'Old response',
        finish: 'aborted',
        position: 3,
      }),
      makeMessage({ id: 'discarded-followup', content: 'Also discard this', position: 4 }),
    ]
    store.messagesBySession['session-1'] = original

    // Stop's idle event can leave an old snapshot in flight.
    let finishOldFetch!: (value: Awaited<ReturnType<typeof listHarnessParts>>) => void
    partsMock.mockImplementationOnce(() => new Promise((resolve) => (finishOldFetch = resolve)))
    const oldFetch = store.fetchParts('session-1')
    let finishEdit!: (value: HarnessSession) => void
    editMock.mockImplementationOnce(() => new Promise((resolve) => (finishEdit = resolve)))
    const edit = store.editMessage('session-1', 'msg-1', 'original prompt')

    expect(store.activeMessages).toEqual([])
    expect(store.messagesBySession['session-1'].map((message) => message.content)).toEqual([
      'original prompt',
      'Keep this answer',
      'original prompt',
    ])
    store.handleSessionStatus('session-1', 'busy', {
      message_id: 'new-answer',
      user_message_id: 'new-user',
    })
    store.handlePartUpdated(
      'session-1',
      { text: 'Fresh response' },
      { messageId: 'new-answer', partId: 'new-text' },
    )

    const newMessages = [
      ...history,
      makeMessage({ id: 'new-user', position: 2 }),
      makeMessage({ id: 'new-answer', role: 'assistant', content: '', position: 3 }),
    ]
    partsMock.mockResolvedValueOnce({ ...emptyTimeline, session: busy, messages: newMessages })
    finishEdit(busy)
    // Must fetch a new snapshot instead of joining Stop's stale one.
    await edit
    expect(partsMock).toHaveBeenCalledTimes(2)

    finishOldFetch({ ...emptyTimeline, session: idle, messages: original })
    await oldFetch
    // Also ignore delayed events for every discarded turn.
    store.handlePartUpdated(
      'session-1',
      { text: 'Stale response' },
      { messageId: 'discarded-answer', partId: 'discarded-text' },
    )
    store.handleSubtaskStarted('session-1', {
      subtask_id: 'stale-child',
      part_id: 'stale-child-part',
      agent: 'explore',
      description: 'Discarded subtask',
      message_id: 'discarded-answer',
    })
    store.handleSessionStatus('session-1', 'idle', { message_id: 'discarded-answer' })
    expect(store.sessions[0]?.status).toBe('busy')
    expect(store.messagesBySession['session-1'].map((message) => message.id)).toEqual([
      'earlier-user',
      'earlier-answer',
      'new-user',
      'new-answer',
    ])
    expect(store.messagesBySession['session-1'].slice(-1)[0]?.content).toBe('Fresh response')
  })

  it('restores the full transcript when an edit is rejected', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    const original = [
      makeMessage(),
      makeMessage({
        id: 'answer',
        role: 'assistant',
        content: 'Original response',
        parts: [
          {
            id: 'tool',
            session_id: 'session-1',
            type: 'tool',
            state: 'completed',
            title: 'Read',
            input: { arguments: '{}' },
            output: 'Full tool output',
            detail_loaded: true,
          },
        ],
      }),
    ]
    store.messagesBySession['session-1'] = structuredClone(original)
    editMock.mockRejectedValueOnce(new ApiRequestError(409, 'active run', 'conflict'))

    await store.editMessage('session-1', 'msg-1', 'edited')

    expect(store.messagesBySession['session-1']).toEqual(original)
    store.handlePartUpdated(
      'session-1',
      { text: ' continued' },
      { messageId: 'answer', partId: 'answer-text' },
    )
    expect(store.messagesBySession['session-1'].slice(-1)[0]?.content).toBe(
      'Original response continued',
    )
  })

  it('editMessage maps 409 to an Agent-is-running notification', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession()]
    editMock.mockRejectedValueOnce(new ApiRequestError(409, 'active run', 'conflict'))
    const notifications = useNotificationStore()
    const spy = vi.spyOn(notifications, 'error')

    await store.editMessage('session-1', 'msg-1', 'edited')

    expect(spy).toHaveBeenCalledWith(
      'Agent is running — stop it before editing this message.',
      'active run',
    )
    expect(partsMock).not.toHaveBeenCalled()
  })

  it('stops a running turn before the edit, whose text comes back when that fails', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.messagesBySession['session-1'] = [makeMessage()]
    const returned = () => useUnsentMessageStore().takeBack(editOf('session-1', 'msg-1')).text
    abortMock.mockRejectedValueOnce(new ApiRequestError(502, 'The server answered with error 502.'))

    await store.editMessage('session-1', 'msg-1', 'edited')
    expect(editMock).not.toHaveBeenCalled()
    expect(store.messagesBySession['session-1'][0]?.content).toBe('original prompt')
    expect(returned()).toBe('edited')

    abortMock.mockResolvedValueOnce(makeSession({ status: 'idle' }))
    editMock.mockImplementationOnce(() => {
      expect(store.sessions[0]?.status).toBe('idle')
      return Promise.resolve(makeSession({ status: 'busy' }))
    })
    await store.editMessage('session-1', 'msg-1', 'edited')
    expect(editMock).toHaveBeenCalledTimes(1)
    expect(returned()).toBe('')
  })
})

it('blocks message editing and forks while a workspace is capturing', async () => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  const { useWorkspaceStore } = await import('@/stores/workspaces')
  const workspaces = useWorkspaceStore()
  const harness = useHarnessStore()
  harness.sessions = [{ id: 's', workspace_id: 'w' }] as HarnessSession[]
  void workspaces.captureImage('w', () => new Promise(() => undefined))
  await harness.editMessage('s', 'm', 'blocked')
  expect(useUnsentMessageStore().takeBack(editOf('s', 'm')).text).toBe('blocked')
  expect(await harness.forkSession('s', 'm')).toBeNull()
  expect(editMock).not.toHaveBeenCalled()
  expect(forkMock).not.toHaveBeenCalled()
})
