import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { editOf, newChatOf } from '@opencuria/chat-core/unsentMessages'
import { ApiRequestError } from '@opencuria/client/api'

import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import {
  createHarnessSession,
  editHarnessMessage,
  listHarnessParts,
  scheduleHarnessMessage,
  sendHarnessMessage,
} from '@/services/harness.api'
import { present } from '@/components/queries.fixtures'
import { buildNewChatDraft, emptyTimeline } from '@/stores/harness.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    createHarnessSession: vi.fn(),
    editHarnessMessage: vi.fn(),
    listHarnessParts: vi.fn(),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    scheduleHarnessMessage: vi.fn(),
    sendHarnessMessage: vi.fn(),
  }
})

const notifyError = vi.fn()
vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({ error: notifyError, success: vi.fn(), info: vi.fn() }),
}))

const createMock = vi.mocked(createHarnessSession)
const editMock = vi.mocked(editHarnessMessage)
const partsMock = vi.mocked(listHarnessParts)
const sendMock = vi.mocked(sendHarnessMessage)

const LOST = new ApiRequestError(502, 'The server answered with error 502.')
const KEPT = 'The server did not answer. Your text is kept; try again.'

function session(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({ workspace_id: 'ws-1', title: 'Chat', model: 'm', ...overrides })
}

function row(id: string, content: string, position: number): HarnessMessage {
  return { id, session_id: 'session-1', role: 'user', content, parts: [], position }
}

/** The server's copy of the message that was sent last. */
function copyOf(id: string, content: string, position: number): HarnessMessage {
  const sentAs = sendMock.mock.lastCall?.[1].client_message_id
  return { ...row(id, content, position), client_message_ids: [present(sentAs)] }
}

/** What the composer of `chat` takes back. */
function returned(chat: string): string {
  return useUnsentMessageStore().takeBack(chat).text
}

/** The server's transcript from now on. */
function serverHas(...messages: HarnessMessage[]): void {
  partsMock.mockResolvedValue({ ...emptyTimeline, session: session(), messages })
}

function contents(): string[] {
  return (useHarnessStore().messagesBySession['session-1'] ?? []).map(({ content }) => content)
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  serverHas()
  useHarnessStore().sessions = [session()]
})

describe('messages without an answer', () => {
  it('keep their text and are the same message when sent again', async () => {
    const store = useHarnessStore()
    sendMock.mockRejectedValueOnce(LOST)
    await expect(store.sendMessage('session-1', 'Go')).resolves.toBe(false)
    expect(notifyError).toHaveBeenCalledWith('Prompt failed', KEPT)
    expect(contents()).toEqual([])
    expect(returned('session-1')).toBe('Go')

    sendMock.mockResolvedValueOnce(session())
    serverHas(row('u1', 'Go', 0))
    const sending = store.sendMessage('session-1', 'Go')
    expect(contents()).toEqual(['Go'])
    await expect(sending).resolves.toBe(true)
    expect(contents()).toEqual(['Go'])
    const [first, second] = sendMock.mock.calls.map(([, input]) => input.client_message_id)
    expect(first).toEqual(expect.any(String))
    expect(second).toBe(first)
  })

  it('leave the composer once the chat shows them; the same words are new then', async () => {
    const store = useHarnessStore()
    sendMock.mockRejectedValueOnce(LOST)
    await store.sendMessage('session-1', 'Go')
    expect(returned('session-1')).toBe('Go')
    // The transcript was read again meanwhile, e.g. on a reconnect.
    const first = copyOf('u1', 'Go', 0)
    serverHas(first)
    await store.fetchParts('session-1')
    expect(useUnsentMessageStore().takeBack('session-1')).toEqual({
      text: '',
      skillIds: [],
      arrived: ['Go'],
    })

    sendMock.mockImplementationOnce(() => {
      serverHas(first, copyOf('u2', 'Go', 1))
      return Promise.resolve(session())
    })
    const sending = store.sendMessage('session-1', 'Go')
    expect(contents()).toEqual(['Go', 'Go'])
    await sending
    expect(contents()).toEqual(['Go', 'Go'])
    const [once, again] = sendMock.mock.calls.map(([, input]) => input.client_message_id)
    expect(again).not.toBe(once)
  })

  it('count as sent when their copy arrives before the last try fails', async () => {
    const store = useHarnessStore()
    sendMock.mockImplementationOnce(async () => {
      serverHas(copyOf('u1', 'Go', 0))
      await store.fetchParts('session-1')
      throw LOST
    })
    await expect(store.sendMessage('session-1', 'Go')).resolves.toBe(true)
    expect(contents()).toEqual(['Go'])
    expect(notifyError).not.toHaveBeenCalled()
    expect(returned('session-1')).toBe('')
  })
})

describe('new chats, edits and scheduled messages without an answer', () => {
  it('open the same chat when a new chat is sent again', async () => {
    const store = useHarnessStore()
    store.sessions = []
    const draft = buildNewChatDraft({ prompt: 'Build it' })
    createMock.mockRejectedValueOnce(LOST)
    await expect(store.createSession(draft)).resolves.toBeNull()
    expect(notifyError).toHaveBeenCalledWith('Prompt failed', KEPT)
    expect(returned(newChatOf('ws-1'))).toBe('Build it')

    // The chat exists since the first try and is listed already.
    store.sessions = [session()]
    createMock.mockResolvedValueOnce(session({ status: 'busy' }))
    serverHas(row('u1', 'Build it', 0))
    await store.createSession(draft)
    expect(store.sessions.map(({ id, status }) => [id, status])).toEqual([['session-1', 'busy']])
    expect(contents()).toEqual(['Build it'])
    const ids = createMock.mock.calls.map(([, input]) => input.client_message_id)
    expect(ids[1]).toBe(ids[0])
  })

  it('keep the text of an edit for the next one of the same message', async () => {
    const store = useHarnessStore()
    store.messagesBySession['session-1'] = [row('u1', 'Go', 0)]
    editMock.mockRejectedValueOnce(LOST)
    await store.editMessage('session-1', 'u1', 'Go on')
    expect(notifyError).toHaveBeenCalledWith('Edit failed', KEPT)
    expect(contents()).toEqual(['Go'])
    expect(returned(editOf('session-1', 'u1'))).toBe('Go on')

    editMock.mockResolvedValueOnce(session())
    await store.editMessage('session-1', 'u1', 'Go on')
    const ids = editMock.mock.calls.map(([, , input]) => input.client_message_id)
    expect(ids).toEqual([expect.any(String), ids[0]])
  })

  it('keep the text of a scheduled message', async () => {
    vi.mocked(scheduleHarnessMessage).mockRejectedValueOnce(LOST)
    await expect(useHarnessStore().scheduleMessage('session-1', 'Later', new Date())).resolves.toBe(
      false,
    )
    expect(notifyError).toHaveBeenCalledWith('Scheduling failed', KEPT)
    expect(returned('session-1')).toBe('Later')
  })
})
