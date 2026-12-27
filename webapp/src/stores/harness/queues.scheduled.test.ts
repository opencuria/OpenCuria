import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { ApiRequestError } from '@opencuria/client/api'
import {
  listHarnessParts,
  rescheduleHarnessMessage,
  scheduleHarnessMessage,
  sendHarnessScheduledMessage,
  withdrawHarnessScheduledMessage,
} from '@/services/harness.api'
import type { HarnessScheduledMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { emptyTimeline } from '@/stores/harness.fixtures'
import { buildHarnessSession, buildScheduledMessage } from '@opencuria/chat-core/harness.fixtures'

const notifyError = vi.hoisted(() => vi.fn())

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listHarnessParts: vi.fn(),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    scheduleHarnessMessage: vi.fn(),
    rescheduleHarnessMessage: vi.fn(),
    withdrawHarnessScheduledMessage: vi.fn(),
    sendHarnessScheduledMessage: vi.fn(),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
  }
})

vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({ error: notifyError, success: vi.fn(), info: vi.fn() }),
}))

const partsMock = vi.mocked(listHarnessParts)
const scheduleMock = vi.mocked(scheduleHarnessMessage)
const rescheduleMock = vi.mocked(rescheduleHarnessMessage)
const withdrawMock = vi.mocked(withdrawHarnessScheduledMessage)
const sendNowMock = vi.mocked(sendHarnessScheduledMessage)

const SEND_AT = new Date('2026-11-17T08:00:00Z')

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'm',
    ...overrides,
  })
}

function makeScheduled(id: string, overrides: Partial<HarnessScheduledMessage> = {}) {
  return buildScheduledMessage({
    id,
    content: `Later ${id}`,
    send_at: '2026-11-17T08:00:00+00:00',
    created_at: '2026-11-16T10:00:00+00:00',
    ...overrides,
  })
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

describe('harness store scheduled messages: snapshots', () => {
  it('replaces the list per snapshot, keeps lists per session and drops empty ones', () => {
    const store = ready()

    store.handleScheduledMessages('session-1', [makeScheduled('a'), makeScheduled('b')])
    store.handleScheduledMessages('session-2', [makeScheduled('x')])
    expect(store.activeScheduledMessages.map((message) => message.id)).toEqual(['a', 'b'])
    expect(store.scheduledMessages['session-2']).toHaveLength(1)

    store.handleScheduledMessages('session-1', [makeScheduled('b', { status: 'sending' })])
    expect(store.activeScheduledMessages).toEqual([makeScheduled('b', { status: 'sending' })])

    store.handleScheduledMessages('session-1', [])
    expect(store.activeScheduledMessages).toEqual([])
    expect('session-1' in store.scheduledMessages).toBe(false)
  })

  it('hydrates from the timeline', async () => {
    const store = ready()
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
      scheduled_messages: [makeScheduled('a')],
    })
    await store.fetchParts('session-1')
    expect(store.activeScheduledMessages.map((message) => message.id)).toEqual(['a'])

    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
      scheduled_messages: [],
    })
    await store.fetchParts('session-1')
    expect(store.activeScheduledMessages).toEqual([])
  })
})

describe('harness store scheduled messages: scheduleMessage', () => {
  it('schedules with the run options and adds the message when no snapshot landed yet', async () => {
    const store = ready()
    scheduleMock.mockResolvedValueOnce(makeScheduled('a', { content: 'Use pnpm' }))

    const accepted = await store.scheduleMessage('session-1', 'Use pnpm', SEND_AT, {
      mode: 'plan',
      model: 'm2',
      skillIds: ['sk'],
      reasoningEffort: 'high',
    })

    expect(accepted).toBe(true)
    expect(scheduleMock).toHaveBeenCalledWith('session-1', {
      prompt: 'Use pnpm',
      client_message_id: expect.any(String) as string,
      send_at: '2026-11-17T08:00:00.000Z',
      mode: 'plan',
      model: 'm2',
      reasoning_effort: 'high',
      skill_ids: ['sk'],
    })
    expect(store.activeScheduledMessages).toEqual([makeScheduled('a', { content: 'Use pnpm' })])
  })

  it('neither duplicates nor resurrects a message a newer snapshot already covered', async () => {
    const store = ready()
    scheduleMock.mockImplementationOnce(() => {
      store.handleScheduledMessages('session-1', [makeScheduled('a')])
      return Promise.resolve(makeScheduled('a'))
    })
    await store.scheduleMessage('session-1', 'x', SEND_AT)
    expect(store.activeScheduledMessages).toHaveLength(1)

    scheduleMock.mockImplementationOnce(() => {
      // Scheduled and sent before the response arrived.
      store.handleScheduledMessages('session-1', [])
      return Promise.resolve(makeScheduled('b'))
    })
    await store.scheduleMessage('session-1', 'y', SEND_AT)
    expect(store.activeScheduledMessages).toEqual([])
  })

  it('reports a failure and resolves false so the composer keeps the text', async () => {
    const store = ready()
    scheduleMock.mockRejectedValueOnce(
      new ApiRequestError(400, 'send_at must be in the future', 'validation_error'),
    )

    await expect(store.scheduleMessage('session-1', 'x', SEND_AT)).resolves.toBe(false)

    expect(notifyError).toHaveBeenCalledWith('Scheduling failed', 'send_at must be in the future')
    expect(store.activeScheduledMessages).toEqual([])
  })
})

describe('harness store scheduled messages: rescheduleMessage', () => {
  it('moves the message to the new time', async () => {
    const store = ready()
    store.handleScheduledMessages('session-1', [
      makeScheduled('a', { status: 'failed', error: 'Workspace is not running' }),
    ])
    rescheduleMock.mockResolvedValueOnce(makeScheduled('a', { send_at: SEND_AT.toISOString() }))

    await expect(store.rescheduleMessage('session-1', 'a', SEND_AT)).resolves.toBe(true)

    expect(rescheduleMock).toHaveBeenCalledWith('session-1', 'a', '2026-11-17T08:00:00.000Z')
    expect(store.activeScheduledMessages).toEqual([
      makeScheduled('a', { send_at: SEND_AT.toISOString() }),
    ])
  })
})

describe('harness store scheduled messages: withdrawScheduledMessage', () => {
  it('removes the message and gives its text and skills back to the composer', async () => {
    const store = ready()
    const message = makeScheduled('a', { content: 'first', skill_ids: ['sk'] })
    store.handleScheduledMessages('session-1', [message, makeScheduled('b')])
    withdrawMock.mockResolvedValueOnce(message)

    await expect(store.withdrawScheduledMessage('session-1', 'a')).resolves.toBe(true)

    expect(withdrawMock).toHaveBeenCalledWith('session-1', 'a')
    expect(store.activeScheduledMessages.map((message) => message.id)).toEqual(['b'])
    expect(useUnsentMessageStore().takeBack('session-1')).toEqual({
      text: 'first',
      skillIds: ['sk'],
      arrived: [],
    })
  })
})

describe('harness store scheduled messages: sendScheduledMessageNow', () => {
  it('sends as a user turn: updates the session, drops the message and loads the turn', async () => {
    const store = ready()
    store.handleScheduledMessages('session-1', [makeScheduled('a'), makeScheduled('b')])
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession({ status: 'busy' }),
      messages: [],
      scheduled_messages: [makeScheduled('b')],
    })
    let resolveSend: (session: HarnessSession) => void = () => undefined
    sendNowMock.mockReturnValueOnce(new Promise((resolve) => (resolveSend = resolve)))

    const sending = store.sendScheduledMessageNow('session-1', 'a')
    // The busy event of this turn must not trigger a second transcript load.
    await store.ensureUserTurnLoaded('session-1', 'user-2')
    expect(partsMock).not.toHaveBeenCalled()
    resolveSend(makeSession({ status: 'busy' }))

    await expect(sending).resolves.toBe(true)
    expect(sendNowMock).toHaveBeenCalledWith('session-1', 'a')
    expect(store.sessions[0]?.status).toBe('busy')
    expect(store.activeScheduledMessages.map((message) => message.id)).toEqual(['b'])
    expect(partsMock).toHaveBeenCalledTimes(1)
  })

  it('reports a refused delivery and leaves the failed message to the server snapshot', async () => {
    const store = ready()
    store.handleScheduledMessages('session-1', [makeScheduled('a')])
    sendNowMock.mockImplementationOnce(() => {
      store.handleScheduledMessages('session-1', [
        makeScheduled('a', { status: 'failed', error: 'Workspace is not running' }),
      ])
      return Promise.reject(
        new ApiRequestError(503, 'Workspace is not running', 'service_unavailable'),
      )
    })

    await expect(store.sendScheduledMessageNow('session-1', 'a')).resolves.toBe(false)

    expect(notifyError).toHaveBeenCalledWith('Sending failed', 'Workspace is not running')
    expect(store.activeScheduledMessages).toEqual([
      makeScheduled('a', { status: 'failed', error: 'Workspace is not running' }),
    ])
  })
})
