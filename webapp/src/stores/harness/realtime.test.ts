import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import { listHarnessParts, listHarnessSessions, getHarnessPart } from '@/services/harness.api'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { emptyTimeline } from '@/stores/harness.fixtures'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { present } from '@/components/queries.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    getHarnessPart: vi.fn(),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    sendHarnessMessage: vi.fn(),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
  }
})

vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => ({ error: vi.fn(), success: vi.fn(), info: vi.fn() }),
}))

const partsMock = vi.mocked(listHarnessParts)
const sessionsMock = vi.mocked(listHarnessSessions)
const partDetailMock = vi.mocked(getHarnessPart)

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'm',
    ...overrides,
  })
}

function makeMessage(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'msg-1',
    session_id: 'session-1',
    role: 'user',
    content: 'hello',
    parts: [],
    ...overrides,
  }
}

describe('harness store realtime reliability', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    partsMock.mockResolvedValue({ ...emptyTimeline, session: makeSession(), messages: [] })
    sessionsMock.mockResolvedValue([])
  })

  it('reconstructs assistant content from timeline text parts and lazily loads one detail', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'idle' })]
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession(),
      messages: [
        {
          ...makeMessage({ id: 'assistant-1', role: 'assistant', content: '', position: 1 }),
          parts: [
            {
              id: 'text-1',
              session_id: 'session-1',
              type: 'text',
              state: 'completed',
              title: '',
              output: 'Answer',
              detail_loaded: true,
            },
            {
              id: 'tool-1',
              session_id: 'session-1',
              type: 'tool',
              state: 'completed',
              title: 'Read file',
              tool: 'read',
              output: '',
              display: { tool: 'read' },
              detail_loaded: false,
            },
            {
              id: 'patch-1',
              session_id: 'session-1',
              type: 'patch',
              state: 'completed',
              title: '/a.ts',
              output: '',
              display: {
                path: '/a.ts',
                preview: [{ type: 'add', oldNo: null, newNo: 1, content: 'new' }],
                additions: 1,
                deletions: 0,
              },
              detail_loaded: false,
            },
          ],
        },
      ],
    })
    store.setActiveSession('session-1')
    await store.fetchParts('session-1')
    expect(store.messagesBySession['session-1']?.[0]?.content).toBe('Answer')
    const tool = present(
      store.messagesBySession['session-1']?.[0]?.parts.find((part) => part.id === 'tool-1'),
    )
    partDetailMock.mockResolvedValueOnce({
      id: 'tool-1',
      session_id: 'session-1',
      type: 'tool',
      state: 'completed',
      title: 'Read file',
      tool: 'read',
      input: { tool: 'read', arguments: '{}' },
      output: 'full output',
      meta: {},
      detail_loaded: true,
    })
    const first = store.fetchPartDetail('session-1', 'tool-1')
    const second = store.fetchPartDetail('session-1', 'tool-1')
    await Promise.all([first, second])
    expect(partDetailMock).toHaveBeenCalledTimes(1)
    expect(tool.output).toBe('full output')
    expect(
      store.messagesBySession['session-1']?.[0]?.parts.find((part) => part.id === 'patch-1')
        ?.output,
    ).toBe('')
  })

  it('does not write lazy detail after switching active sessions', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ id: 'session-1' }), makeSession({ id: 'session-2' })]
    store.setActiveSession('session-1')
    store.messagesBySession['session-1'] = [
      makeMessage({
        role: 'assistant',
        parts: [
          {
            id: 'p1',
            session_id: 'session-1',
            type: 'tool',
            state: 'completed',
            title: 'tool',
            output: '',
            detail_loaded: false,
          },
        ],
      }),
    ]
    let finish!: (part: Awaited<ReturnType<typeof getHarnessPart>>) => void
    partDetailMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve
        }),
    )
    const request = store.fetchPartDetail('session-1', 'p1')
    store.setActiveSession('session-2')
    finish({ id: 'p1', output: 'stale details' } as Awaited<ReturnType<typeof getHarnessPart>>)
    await request
    expect(store.messagesBySession['session-1'][0]?.parts[0]?.output).toBe('')
  })

  it('routes a fresh turn by message_id instead of the previous answer', () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.messagesBySession['session-1'] = [
      makeMessage({ id: 'user-1', content: 'first', position: 0 }),
      makeMessage({
        id: 'assistant-old',
        role: 'assistant',
        content: 'old answer',
        parts: [
          {
            id: 'part-old',
            session_id: 'session-1',
            type: 'text',
            state: 'running',
            title: '',
            output: 'old answer',
          },
        ],
        position: 1,
      }),
      makeMessage({ id: 'user-2', content: 'follow up', position: 2 }),
    ]

    store.handlePartUpdated(
      'session-1',
      { text: 'new' },
      { messageId: 'assistant-new', partId: 'text-new' },
    )

    expect(
      store.messagesBySession['session-1'].find((m) => m.id === 'assistant-old')?.content,
    ).toBe('old answer')
    expect(
      store.messagesBySession['session-1'].find((m) => m.id === 'assistant-new')?.content,
    ).toBe('new')
  })

  it('drops late stale events for a completed turn (latest turn untouched)', () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.messagesBySession['session-1'] = [
      makeMessage({ id: 'user-1', content: 'first' }),
      makeMessage({
        id: 'assistant-old',
        role: 'assistant',
        content: 'old',
        parts: [],
        completed_at: '2026-03-29T10:00:00.000Z',
      }),
      makeMessage({ id: 'user-2', content: 'second' }),
      makeMessage({ id: 'assistant-new', role: 'assistant', content: '', parts: [] }),
    ]

    store.handlePartUpdated(
      'session-1',
      { text: 'stale' },
      { messageId: 'assistant-old', partId: 'text-old' },
    )

    expect(
      store.messagesBySession['session-1'].find((m) => m.id === 'assistant-old')?.content,
    ).toBe('old')
    expect(
      store.messagesBySession['session-1'].find((m) => m.id === 'assistant-new')?.content,
    ).toBe('')
  })

  it('routes subtask events by message_id and drops them once that turn completed', () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.messagesBySession['session-1'] = [
      makeMessage({ id: 'assistant-1', role: 'assistant' }),
      makeMessage({ id: 'user-2', content: 'steer' }),
    ]
    const turn = () => present(store.messagesBySession['session-1']?.[0])
    const subtask = { message_id: 'assistant-1', subtask_id: 'task-1' }

    store.handleSubtaskStarted('session-1', {
      ...subtask,
      agent: 'explore',
      description: 'Look around',
      part_id: 'part-1',
    })
    expect(turn().parts).toMatchObject([{ title: 'Look around', state: 'running' }])
    store.handleSubtaskFinished('session-1', { ...subtask, status: 'completed', summary: 'Found' })
    expect(turn().parts).toMatchObject([{ state: 'completed', output: 'Found' }])

    turn().completed_at = '2026-03-29T10:00:00.000Z'
    store.handleSubtaskFinished('session-1', { ...subtask, status: 'failed', summary: 'Late' })
    expect(turn().parts).toMatchObject([{ state: 'completed', output: 'Found' }])
  })

  it('preserves streamed data when a busy fetch races ahead (fetch race)', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.messagesBySession['session-1'] = [
      makeMessage({ id: 'user-1', content: 'hi', position: 0 }),
      makeMessage({
        id: 'assistant-1',
        role: 'assistant',
        content: 'Hello world streamed',
        parts: [
          {
            id: 'text-1',
            session_id: 'session-1',
            type: 'text',
            state: 'running',
            title: '',
            output: 'Hello world streamed',
          },
        ],
        position: 1,
      }),
    ]
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession({ status: 'busy' }),
      messages: [
        makeMessage({ id: 'user-1', content: 'hi', position: 0 }),
        makeMessage({
          id: 'assistant-1',
          role: 'assistant',
          content: 'Hello',
          parts: [
            {
              id: 'text-1',
              session_id: 'session-1',
              type: 'text',
              state: 'running',
              title: '',
              output: 'Hello',
            },
          ],
          position: 1,
        }),
      ],
    })

    await store.fetchParts('session-1', false)

    const assistant = store.messagesBySession['session-1'].find((m) => m.id === 'assistant-1')
    expect(assistant?.content).toBe('Hello world streamed')
  })
})

describe('session model from a run status', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it.for([
    { chat: 'a chat stored without a model', stored: '', after: '' },
    { chat: 'a chat with a chosen model', stored: 'chosen/model', after: 'run/model' },
  ])('keeps $chat on its model setting', ({ stored, after }) => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ model: stored, status: 'idle' })]
    store.messagesBySession['session-1'] = [
      makeMessage({ id: 'answer', role: 'assistant', content: '', position: 1 }),
    ]
    const run = { model: 'run/model', reasoning_effort: '', message_id: 'answer' }
    store.handleSessionStatus('session-1', 'busy', run)
    store.handleSessionStatus('session-1', 'idle', run)
    // The event names the model the run used: a chat without one keeps
    // following its agent's default.
    expect(store.sessions[0]?.model).toBe(after)
    expect(store.messagesBySession['session-1'][0]?.model).toBe('run/model')
  })
})

describe('session summaries', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('keeps the summary of a settled run only, never over a newer running one', () => {
    const store = useHarnessStore()
    store.sessions = [
      buildHarnessSession({ id: 'idle', status: 'idle', summary: '' }),
      buildHarnessSession({ id: 'busy', status: 'busy', summary: 'old' }),
    ]
    store.handleSessionSummary('idle', 'Fixed the tests')
    store.handleSessionSummary('busy', 'Stale summary')
    store.handleSessionSummary('missing', 'Nobody')
    expect(store.sessions.map((session) => session.summary)).toEqual(['Fixed the tests', 'old'])
  })
})

describe('idle snapshot reconciliation', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    partsMock.mockResolvedValue({ ...emptyTimeline, session: makeSession(), messages: [] })
  })

  it('requests a post-idle snapshot after an older busy fetch finishes', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    let finishBusy: (value: Awaited<ReturnType<typeof listHarnessParts>>) => void = () => undefined
    partsMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishBusy = resolve
        }),
    )
    const busy = store.fetchParts('session-1')
    store.handleSessionStatus('session-1', 'idle', { message_id: 'answer-id' })
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession({ status: 'idle' }),
      messages: [
        makeMessage({ id: 'answer-id', role: 'assistant', content: 'final', position: 1 }),
      ],
    })
    const settled = store.refreshPartsAfterIdle('session-1')
    expect(partsMock).toHaveBeenCalledTimes(1)
    finishBusy({ ...emptyTimeline, session: makeSession({ status: 'busy' }), messages: [] })
    await busy
    await settled
    expect(partsMock).toHaveBeenCalledTimes(2)
    expect(store.messagesBySession['session-1']?.[0]?.content).toBe('final')
  })

  it('loads the text of an answer that got lost on the way, once', async () => {
    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    const answer = (output: string) =>
      makeMessage({
        id: 'assistant-1',
        role: 'assistant',
        content: '',
        position: 1,
        parts: [
          {
            id: 'text-1',
            session_id: 'session-1',
            type: 'text',
            state: 'running',
            title: '',
            output,
          },
        ],
      })
    const receive = (text: string, textOffset: number) => {
      store.handlePartUpdated(
        'session-1',
        { text },
        { messageId: 'assistant-1', partId: 'text-1', textOffset },
      )
    }
    const shown = () => store.messagesBySession['session-1']?.[0]?.parts[0]?.output
    store.messagesBySession['session-1'] = [answer('one ')]
    partsMock.mockResolvedValueOnce({
      ...emptyTimeline,
      session: makeSession({ status: 'busy' }),
      messages: [answer('one two three ')],
    })

    receive('three ', 8)
    receive('four', 14)
    expect(shown()).toBe('one three four')
    await vi.waitFor(() => {
      expect(shown()).toBe('one two three four')
    })
    receive('four', 14)
    receive('!', 18)
    expect(shown()).toBe('one two three four!')
    expect(partsMock).toHaveBeenCalledTimes(1)
  })
})
