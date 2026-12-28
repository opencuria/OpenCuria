import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { ApiRequestError } from '@opencuria/client/api'
import {
  abortHarnessSession,
  listHarnessParts,
  sendHarnessMessage,
  steerHarnessSession,
  withdrawHarnessSteer,
} from '@/services/harness.api'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { emptyTimeline } from '@/stores/harness.fixtures'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { present } from '@/components/queries.fixtures'

const notifyError = vi.hoisted(() => vi.fn())

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listHarnessParts: vi.fn(),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    sendHarnessMessage: vi.fn(),
    abortHarnessSession: vi.fn(),
    steerHarnessSession: vi.fn(),
    withdrawHarnessSteer: vi.fn(),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
  }
})

vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({ error: notifyError, success: vi.fn(), info: vi.fn() }),
}))

const partsMock = vi.mocked(listHarnessParts)
const sendMock = vi.mocked(sendHarnessMessage)
const abortMock = vi.mocked(abortHarnessSession)
const steerMock = vi.mocked(steerHarnessSession)
const withdrawMock = vi.mocked(withdrawHarnessSteer)

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'm',
    status: 'busy',
    ...overrides,
  })
}

function makeSteer(id: string, content = `Steer ${id}`) {
  return {
    ...{ id, content, skill_ids: [], client_message_ids: [`m-${id}`] },
    created_at: '2026-10-16T10:00:00Z',
  }
}

/** What the composer of the chat takes back. */
function returned(): string {
  return useUnsentMessageStore().takeBack('session-1').text
}

function makeAssistant(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'assistant-1',
    session_id: 'session-1',
    role: 'assistant',
    content: '',
    parts: [],
    ...overrides,
  }
}

function ready() {
  const store = useHarnessStore()
  store.sessions = [makeSession()]
  store.setActiveSession('session-1')
  return store
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  partsMock.mockResolvedValue({ ...emptyTimeline, session: makeSession(), messages: [] })
})

describe('harness store steering: queue snapshots', () => {
  it('hydrates the queue from the parts response', async () => {
    const store = ready()
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
      steers: [makeSteer('a')],
    })
    await store.fetchParts('session-1')
    expect(store.activeQueuedSteers.map((steer) => steer.id)).toEqual(['a'])

    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
      steers: [],
    })
    await store.fetchParts('session-1')
    expect(store.activeQueuedSteers).toEqual([])
  })
})

describe('harness store steering: delivery', () => {
  it('creates a completed steer part from a part_updated delta, once', () => {
    const store = ready()
    const opts = { messageId: 'assistant-1', partId: 'steer-part', partPosition: 3 }
    store.handlePartUpdated(
      'session-1',
      { text: 'Working' },
      { messageId: 'assistant-1', partId: 't1' },
    )

    store.handlePartUpdated('session-1', { steer: 'Use pnpm', steer_id: 's1' }, opts)
    store.handlePartUpdated('session-1', { steer: 'Use pnpm', steer_id: 's1' }, opts)

    const parts = present(
      present(store.messagesBySession['session-1']).find((m) => m.id === 'assistant-1'),
    ).parts
    expect(parts.filter((part) => part.type === 'steer')).toHaveLength(1)
    expect(parts.find((part) => part.id === 't1')?.state).toBe('completed')
  })
})

describe('harness store steering: a server that takes long', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('shows the steer until the server answers, then in the queue', async () => {
    let answer!: (steer: ReturnType<typeof makeSteer>) => void
    steerMock.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const store = ready()
    const unsent = useUnsentMessageStore()
    const sent = store.steerSession('session-1', 'Use pnpm', { skillIds: ['sk'] })
    vi.advanceTimersByTime(999)
    expect(unsent.sending).toEqual({})
    vi.advanceTimersByTime(1)
    expect(unsent.sending['session-1']).toMatchObject([{ content: 'Use pnpm', skill_ids: ['sk'] }])

    answer(makeSteer('a'))
    await sent
    expect(unsent.sending).toEqual({})
    expect(store.activeQueuedSteers.map((steer) => steer.id)).toEqual(['a'])
  })

  it('takes away only the steer that failed', async () => {
    let refuse!: (cause: Error) => void
    steerMock.mockReturnValueOnce(new Promise(() => undefined))
    steerMock.mockReturnValueOnce(new Promise((_resolve, reject) => (refuse = reject)))
    const store = ready()
    const unsent = useUnsentMessageStore()
    void store.steerSession('session-1', 'first')
    const second = store.steerSession('session-1', 'second')
    vi.advanceTimersByTime(1000)
    expect(unsent.sending['session-1']).toHaveLength(2)

    refuse(new Error('No answer'))
    await expect(second).resolves.toBe(false)
    expect(unsent.sending['session-1']?.map((steer) => steer.content)).toEqual(['first'])
  })
})

describe('harness store steering: steerSession', () => {
  it('queues the message and adds it to the tray when the snapshot has not landed yet', async () => {
    const store = ready()
    steerMock.mockResolvedValueOnce(makeSteer('a', 'Use pnpm'))

    await expect(
      store.steerSession('session-1', 'Use pnpm', { model: 'm2', skillIds: ['sk'] }),
    ).resolves.toBe(true)

    expect(steerMock).toHaveBeenCalledWith('session-1', {
      prompt: 'Use pnpm',
      client_message_id: expect.any(String) as string,
      skill_ids: ['sk'],
    })
    expect(store.activeQueuedSteers).toEqual([makeSteer('a', 'Use pnpm')])
    expect(sendMock).not.toHaveBeenCalled()
  })

  it('does not resurrect a steer that was delivered or discarded before the response', async () => {
    const store = ready()
    steerMock.mockImplementationOnce(() => {
      store.handleSteerQueue('session-1', [makeSteer('a')])
      store.handleSteerQueue('session-1', [])
      return Promise.resolve(makeSteer('a'))
    })
    await store.steerSession('session-1', 'x')
    expect(store.activeQueuedSteers).toEqual([])

    store.messagesBySession['session-1'] = [
      makeAssistant({
        parts: [
          {
            id: 'p',
            session_id: 'session-1',
            type: 'steer',
            state: 'completed',
            title: '',
            output: 'y',
            meta: { steer_id: 'b' },
          },
        ],
      }),
    ]
    steerMock.mockResolvedValueOnce(makeSteer('b', 'y'))
    await store.steerSession('session-1', 'y')
    expect(store.activeQueuedSteers).toEqual([])
  })

  it('falls back to a normal message with the run options when the run just ended', async () => {
    const store = ready()
    steerMock.mockRejectedValueOnce(new ApiRequestError(409, 'No active run', 'no_active_run'))
    sendMock.mockResolvedValueOnce(makeSession({ status: 'busy' }))

    const accepted = await store.steerSession('session-1', 'Use pnpm', {
      mode: 'plan',
      model: 'm2',
      skillIds: ['sk'],
      reasoningEffort: 'high',
    })

    expect(accepted).toBe(true)
    // Still the same message: the server counts it once.
    expect(sendMock).toHaveBeenCalledWith('session-1', {
      prompt: 'Use pnpm',
      client_message_id: steerMock.mock.lastCall?.[1].client_message_id,
      mode: 'plan',
      model: 'm2',
      skill_ids: ['sk'],
      reasoning_effort: 'high',
    })
    expect(notifyError).not.toHaveBeenCalled()
    expect(store.activeQueuedSteers).toEqual([])
  })

  it('knows a steer that a try without an answer already brought into the chat', async () => {
    const store = ready()
    steerMock.mockRejectedValueOnce(
      new ApiRequestError(409, 'The message was sent.', 'message_already_sent'),
    )

    await expect(store.steerSession('session-1', 'Use pnpm')).resolves.toBe(true)

    expect(partsMock).toHaveBeenCalledTimes(1)
    expect(sendMock).not.toHaveBeenCalled()
    expect(notifyError).not.toHaveBeenCalled()
    expect(returned()).toBe('')
  })
})

describe('harness store steering: a steer the server refused', () => {
  it('goes through when it is sent again, although the server keeps its answer', async () => {
    const store = ready()
    const refused = new Set<string | null | undefined>()
    steerMock.mockImplementation((_sessionId, { prompt, client_message_id: id }) => {
      if (refused.size > 0 && !refused.has(id)) return Promise.resolve(makeSteer('a', prompt))
      refused.add(id)
      return Promise.reject(
        new ApiRequestError(400, 'Skill not found or not accessible', 'validation_error'),
      )
    })

    await expect(
      store.steerSession('session-1', 'Use pnpm', { skillIds: ['deleted'] }),
    ).resolves.toBe(false)
    expect(returned()).toBe('Use pnpm')
    await expect(store.steerSession('session-1', 'Use pnpm')).resolves.toBe(true)
    expect(store.activeQueuedSteers.map((steer) => steer.content)).toEqual(['Use pnpm'])
  })
})

/** The chat as the server shows it from now on. */
function serverHas(chat: Partial<Awaited<ReturnType<typeof listHarnessParts>>>): void {
  partsMock.mockResolvedValue({
    ...emptyTimeline,
    session: makeSession({ status: 'idle' }),
    messages: [],
    ...chat,
  })
}

/** A run that took the steer before it ended. */
function answerWithSteer(id: string, content: string): HarnessMessage {
  return makeAssistant({
    parts: [
      {
        ...{ id: `part-${id}`, session_id: 'session-1', type: 'steer', state: 'completed' },
        ...{ title: '', output: content, meta: { steer_id: id } },
      },
    ],
  })
}

const LOST = new ApiRequestError(502, 'The server answered with error 502.')

describe('harness store steering: withdrawSteer', () => {
  function queued() {
    const store = ready()
    store.handleSteerQueue('session-1', [makeSteer('a', 'first'), makeSteer('b', 'second')])
    return store
  }

  it('removes the entry and gives its text back to the composer', async () => {
    const store = queued()
    withdrawMock.mockResolvedValueOnce(makeSteer('a', 'first'))

    await expect(store.withdrawSteer('session-1', 'a')).resolves.toBe(true)

    expect(withdrawMock).toHaveBeenCalledWith('session-1', 'a')
    expect(store.activeQueuedSteers.map((steer) => steer.id)).toEqual(['b'])
    expect(returned()).toBe('first')
  })

  it.each([
    ['was taken out by a request without an answer', { steers: [] }, 'first'],
    ['was taken by the run', { messages: [answerWithSteer('a', 'first')] }, ''],
    ['still waits', { steers: [makeSteer('a', 'first')] }, ''],
  ])('asks the chat about a steer that %s', async (_name, chat, text) => {
    const store = queued()
    withdrawMock.mockRejectedValueOnce(LOST)
    serverHas(chat)

    await expect(store.withdrawSteer('session-1', 'a')).resolves.toBe(false)
    await vi.waitFor(() => {
      expect(partsMock).toHaveBeenCalled()
    })
    await flushPromises()

    expect(notifyError).toHaveBeenCalledWith('Withdraw failed', expect.any(String))
    expect(returned()).toBe(text)
  })

  it('gives the text back when the chat was loaded with it meanwhile', async () => {
    const store = queued()
    let answer!: (steer: ReturnType<typeof makeSteer>) => void
    withdrawMock.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const withdrawing = store.withdrawSteer('session-1', 'a')

    // Reconnected: the request is repeated while the message still waits.
    serverHas({ steers: [makeSteer('a', 'first')] })
    await store.fetchParts('session-1')
    answer(makeSteer('a', 'first'))

    await expect(withdrawing).resolves.toBe(true)
    expect(store.activeQueuedSteers).toEqual([])
    expect(returned()).toBe('first')
  })

  it('keeps the entry the server does not let go', async () => {
    const store = queued()
    withdrawMock.mockRejectedValueOnce(new ApiRequestError(409, 'Workspace is busy', 'conflict'))

    await expect(store.withdrawSteer('session-1', 'a')).resolves.toBe(false)

    expect(store.activeQueuedSteers).toHaveLength(2)
    expect(partsMock).not.toHaveBeenCalled()
    expect(returned()).toBe('')
  })
})

describe('harness store steering: abortSession', () => {
  it('reports a pending stop immediately and sends only one request per session', async () => {
    const store = ready()
    let finish!: (session: HarnessSession) => void
    abortMock.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve
      }),
    )

    const stopping = store.abortSession('session-1')
    expect(store.stoppingSessionIds).toEqual(['session-1'])
    await store.abortSession('session-1')
    expect(abortMock).toHaveBeenCalledTimes(1)
    expect(store.sessions[0]?.status).toBe('busy')

    finish(makeSession({ status: 'idle' }))
    await stopping
    expect(store.stoppingSessionIds).toEqual([])
  })

  it('gives back the steers the run did not take, and only those', async () => {
    const store = ready()
    store.handleSteerQueue('session-1', [makeSteer('a', 'first'), makeSteer('b', 'second')])
    abortMock.mockResolvedValueOnce(makeSession({ status: 'idle' }))
    serverHas({ messages: [answerWithSteer('a', 'first')] })

    await store.abortSession('session-1')
    await flushPromises()

    expect(store.activeQueuedSteers).toEqual([])
    expect(store.sessions[0]?.status).toBe('idle')
    expect(returned()).toBe('second')
  })

  it('gives the texts back when the run stopped but the answer got lost', async () => {
    const store = ready()
    store.handleSteerQueue('session-1', [makeSteer('a', 'first'), makeSteer('b', 'second')])
    abortMock.mockRejectedValueOnce(LOST)
    serverHas({})

    await store.abortSession('session-1')
    await flushPromises()

    expect(notifyError).toHaveBeenCalledWith('Abort failed', expect.any(String))
    expect(store.activeQueuedSteers).toEqual([])
    expect(returned()).toBe('first\n\nsecond')
  })

  it('keeps the texts while the server is away and returns them once it answers', async () => {
    const store = ready()
    store.handleSteerQueue('session-1', [makeSteer('a', 'first')])
    abortMock.mockRejectedValueOnce(LOST)
    partsMock.mockRejectedValueOnce(LOST)

    await store.abortSession('session-1')
    await flushPromises()
    expect(returned()).toBe('')

    serverHas({})
    await store.fetchParts('session-1')
    expect(returned()).toBe('first')
  })

  it('leaves the queue alone when the server refuses, and stops at the next try', async () => {
    const store = ready()
    store.handleSteerQueue('session-1', [makeSteer('a')])
    abortMock.mockRejectedValueOnce(new ApiRequestError(409, 'Workspace is busy', 'conflict'))

    await store.abortSession('session-1')
    await flushPromises()

    expect(notifyError).toHaveBeenCalledWith('Abort failed', 'Workspace is busy')
    expect(store.activeQueuedSteers).toHaveLength(1)
    expect(store.stoppingSessionIds).toEqual([])
    expect(partsMock).not.toHaveBeenCalled()
    expect(returned()).toBe('')

    abortMock.mockResolvedValueOnce(makeSession({ status: 'idle' }))
    serverHas({})
    await store.abortSession('session-1')
    await flushPromises()
    expect(abortMock).toHaveBeenCalledTimes(2)
    expect(returned()).toBe('Steer a')
  })
})

describe('harness store steering: a stop while the message is on its way', () => {
  /** A steer the server did not answer yet, and the answers to give it. */
  function steerOnItsWay(store: ReturnType<typeof ready>) {
    let answer!: (steer: ReturnType<typeof makeSteer>) => void
    let refuse!: (cause: Error) => void
    steerMock.mockReturnValueOnce(
      new Promise((resolve, reject) => {
        answer = resolve
        refuse = reject
      }),
    )
    return { sent: store.steerSession('session-1', 'Use pnpm'), answer, refuse }
  }

  it('starts no run with it when the stop was first', async () => {
    const store = ready()
    const { sent, refuse } = steerOnItsWay(store)
    abortMock.mockResolvedValueOnce(makeSession({ status: 'idle' }))
    await store.abortSession('session-1')
    refuse(new ApiRequestError(409, 'No active run', 'no_active_run'))

    await expect(sent).resolves.toBe(false)
    expect(sendMock).not.toHaveBeenCalled()
    expect(notifyError).not.toHaveBeenCalled()
    expect(returned()).toBe('Use pnpm')
  })

  it('gives it back when the stop dropped it from the queue', async () => {
    const store = ready()
    const { sent, answer } = steerOnItsWay(store)
    abortMock.mockResolvedValueOnce(makeSession({ status: 'idle' }))
    await store.abortSession('session-1')
    serverHas({})
    answer(makeSteer('a', 'Use pnpm'))

    await expect(sent).resolves.toBe(true)
    await flushPromises()
    expect(store.activeQueuedSteers).toEqual([])
    expect(returned()).toBe('Use pnpm')
  })

  it('leaves it with the run that took it before the stop', async () => {
    const store = ready()
    const { sent, answer } = steerOnItsWay(store)
    abortMock.mockResolvedValueOnce(makeSession({ status: 'idle' }))
    await store.abortSession('session-1')
    serverHas({ messages: [answerWithSteer('a', 'Use pnpm')] })
    answer(makeSteer('a', 'Use pnpm'))

    await sent
    await flushPromises()
    expect(returned()).toBe('')
  })

  it('still says why another failure kept it from the server', async () => {
    const store = ready()
    const { sent, refuse } = steerOnItsWay(store)
    abortMock.mockResolvedValueOnce(makeSession({ status: 'idle' }))
    await store.abortSession('session-1')
    refuse(new ApiRequestError(400, 'Prompt too long', 'validation'))

    await sent
    expect(notifyError).toHaveBeenCalledWith('Steer failed', 'Prompt too long')
    expect(returned()).toBe('Use pnpm')
  })
})

describe('harness store steering: ensureUserTurnLoaded', () => {
  it('skips known messages, unknown sessions and runs this client started itself', async () => {
    const store = ready()
    store.messagesBySession['session-1'] = [
      makeAssistant({ id: 'user-2', role: 'user', content: 'x' }),
    ]
    await store.ensureUserTurnLoaded('session-1', 'user-2')
    await store.ensureUserTurnLoaded('session-unknown', 'user-9')
    expect(partsMock).not.toHaveBeenCalled()

    let resolveSend: (session: HarnessSession) => void = () => undefined
    sendMock.mockReturnValueOnce(new Promise((resolve) => (resolveSend = resolve)))
    const sending = store.sendMessage('session-1', 'hello')
    await store.ensureUserTurnLoaded('session-1', 'user-3')
    expect(partsMock).not.toHaveBeenCalled()
    resolveSend(makeSession())
    await sending
    expect(partsMock).toHaveBeenCalledTimes(1)
  })
})
