import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { chatDrafts } from '@/lib/chatDrafts'
import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { createHarnessSession, listHarnessParts, sendHarnessMessage } from '@/services/harness.api'
import { messageRenderKey } from '@opencuria/chat-core/optimisticPrompts'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { buildNewChatDraft, emptyTimeline } from '@/stores/harness.fixtures'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { present } from '@/components/queries.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    createHarnessSession: vi.fn(),
    listHarnessParts: vi.fn(),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    sendHarnessMessage: vi.fn(),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
  }
})

const notifyError = vi.fn()
vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({ error: notifyError, success: vi.fn(), info: vi.fn() }),
}))

const createMock = vi.mocked(createHarnessSession)
const partsMock = vi.mocked(listHarnessParts)
const sendMock = vi.mocked(sendHarnessMessage)

function session(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'm',
    ...overrides,
  })
}

function row(id: string, role: 'user' | 'assistant', content: string, position: number) {
  return { id, session_id: 'session-1', role, content, parts: [], position } as HarnessMessage
}

type Store = ReturnType<typeof useHarnessStore>

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((yes, no) => {
    resolve = yes
    reject = no
  })
  return { promise, resolve, reject }
}

describe('harness store optimistic prompts', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('shows a sent prompt at once and keeps its row when the server copy arrives', async () => {
    const store = useHarnessStore()
    store.sessions = [session()]
    store.messagesBySession['session-1'] = [row('u1', 'user', 'hi', 0)]
    const accepted = deferred<HarnessSession>()
    sendMock.mockReturnValueOnce(accepted.promise)
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: session({ status: 'busy' }),
      messages: [
        row('u1', 'user', 'hi', 0),
        row('u2', 'user', 'next step', 1),
        row('a2', 'assistant', '', 2),
      ],
    })

    const sending = store.sendMessage('session-1', 'next step', { skillIds: ['skill-1'] })

    const shown = store.messagesBySession['session-1']
    expect(shown.map((message) => message.content)).toEqual(['hi', 'next step'])
    const prompt = present(shown[1])
    expect(prompt.id).toMatch(/^local-user-/)
    expect(prompt.skill_ids).toEqual(['skill-1'])

    accepted.resolve(session({ status: 'busy' }))
    await expect(sending).resolves.toBe(true)

    const rows = store.messagesBySession['session-1']
    expect(rows.map((message) => message.id)).toEqual(['u1', 'u2', 'a2'])
    expect(messageRenderKey(present(rows[1]))).toBe(prompt.id)
  })

  it('takes a rejected prompt back out of the transcript', async () => {
    const store = useHarnessStore()
    store.sessions = [session()]
    store.messagesBySession['session-1'] = [row('u1', 'user', 'hi', 0)]
    sendMock.mockRejectedValueOnce(new Error('Session is busy'))

    await expect(store.sendMessage('session-1', 'next step')).resolves.toBe(false)

    expect(store.messagesBySession['session-1'].map((message) => message.id)).toEqual(['u1'])
    expect(notifyError).toHaveBeenCalledWith('Prompt failed', 'Session is busy')
    expect(partsMock).not.toHaveBeenCalled()
  })

  it("shows a new chat's prompt while the chat is created and moves it into the chat", async () => {
    const store = useHarnessStore()
    store.composerChat = newChatOf('ws-1')
    const created = deferred<HarnessSession>()
    createMock.mockReturnValueOnce(created.promise)
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: session({ status: 'busy' }),
      messages: [row('u1', 'user', 'build it', 0), row('a1', 'assistant', '', 1)],
    })

    const creating = store.createSession(buildNewChatDraft({ prompt: 'build it', model: 'm' }))

    const pending = present(useUnsentMessageStore().firstPrompts['ws-1'])
    expect(pending.content).toBe('build it')
    expect(pending.id).toMatch(/^local-user-/)

    created.resolve(session({ status: 'busy' }))
    await expect(creating).resolves.toMatchObject({ id: 'session-1' })

    expect(useUnsentMessageStore().firstPrompts['ws-1']).toBeUndefined()
    expect(store.activeSessionId).toBe('session-1')
    expect(store.activeMessages.map((message) => message.id)).toEqual([pending.id])
    await store.fetchParts('session-1')
    const rows = present(store.messagesBySession['session-1'])
    expect(rows.map((message) => message.id)).toEqual(['u1', 'a1'])
    expect(messageRenderKey(present(rows[0]))).toBe(pending.id)
  })

  it('clears the pending prompt of a chat that could not be created', async () => {
    const store = useHarnessStore()
    createMock.mockRejectedValueOnce(new Error('No provider'))

    await expect(
      store.createSession(buildNewChatDraft({ prompt: 'build it', model: 'm' })),
    ).resolves.toBeNull()

    expect(useUnsentMessageStore().firstPrompts['ws-1']).toBeUndefined()
    expect(store.activeSessionId).toBeNull()
  })

  it('takes along what was typed while the chat was created', async () => {
    const store = useHarnessStore()
    store.composerChat = newChatOf('ws-1')
    const newChat = { workspaceId: 'ws-1', harnessId: 'claude' } as const
    createMock.mockImplementationOnce(() => {
      chatDrafts.save(newChat, 'and then this')
      return Promise.resolve(session({ harness_id: 'claude' }))
    })

    await store.createSession(buildNewChatDraft({ harnessId: 'claude' }))

    expect(chatDrafts.load(newChat)).toBe('')
    expect(chatDrafts.load({ ...newChat, sessionId: 'session-1' })).toBe('and then this')
  })

  it.each([
    ['another chat', 'session-2', 'session-2'],
    ['the new chat of another workspace', newChatOf('ws-2'), null],
    ['a page without a composer', null, null],
  ])('does not leave %s for a chat that is created late', async (_name, composer, active) => {
    const store = useHarnessStore()
    store.composerChat = newChatOf('ws-1')
    createMock.mockImplementationOnce(() => {
      store.setActiveSession(active)
      store.composerChat = composer
      return Promise.resolve(session())
    })

    await store.createSession(buildNewChatDraft())

    expect(store.activeSessionId).toBe(active)
    expect(store.sessions.map(({ id }) => id)).toEqual(['session-1'])
  })

  it.each([
    ['created', () => createMock, (store: Store) => store.createSession(buildNewChatDraft())],
    ['answered', () => sendMock, (store: Store) => store.sendMessage('session-1', 'next step')],
  ])('keeps a chat %s late out of the list of another workspace', async (_name, mock, request) => {
    const store = useHarnessStore()
    await store.fetchSessions('ws-1')
    mock().mockImplementationOnce(async () => {
      await store.fetchSessions('ws-2')
      return session()
    })

    await request(store)

    expect(store.sessions).toEqual([])
    expect(store.activeSessionId).toBeNull()
    expect(partsMock).not.toHaveBeenCalled()
  })
})
