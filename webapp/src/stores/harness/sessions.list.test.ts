import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import type { HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import {
  createHarnessSession,
  deleteHarnessSession,
  listHarnessSessions,
  markHarnessSessionRead,
  patchHarnessSession,
} from '@/services/harness.api'
import { useHarnessStore } from '@/stores/harness'
import { buildNewChatDraft } from '@/stores/harness.fixtures'

vi.mock('@/services/harness.api', async () =>
  (await import('@/stores/harness.fixtures')).harnessApiModule({
    createHarnessSession: vi.fn(),
    deleteHarnessSession: vi.fn().mockResolvedValue(undefined),
    patchHarnessSession: vi.fn(),
  }),
)

const chat = (overrides: Partial<HarnessSession> = {}) =>
  buildHarnessSession({ id: 's-1', workspace_id: 'ws-1', status: 'busy', ...overrides })

/** A store with a list, and its next list, which the server has read already. */
async function openList(...rows: HarnessSession[]) {
  const store = useHarnessStore()
  vi.mocked(listHarnessSessions).mockResolvedValueOnce(rows)
  await store.fetchSessions('ws-1')
  let answer: (listed: HarnessSession[]) => void = () => undefined
  vi.mocked(listHarnessSessions).mockReturnValueOnce(
    new Promise((resolve) => {
      answer = resolve
    }),
  )
  const refreshed = store.fetchSessions('ws-1')
  return {
    store,
    /** The server's answer to the running request arrives. */
    arrive: async (...listed: HarnessSession[]) => {
      answer(listed)
      await refreshed
    },
    row: (id = 's-1') => store.sessions.find((session) => session.id === id),
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('a session list older than what happened since', () => {
  it('leaves an ended run ended', async () => {
    const { store, arrive, row } = await openList(chat())
    store.handleSessionStatus('s-1', 'idle')
    store.handleSessionSummary('s-1', 'Fixed the tests')
    await arrive(chat({ title: 'Renamed elsewhere' }))
    expect(row()).toMatchObject({
      ...{ status: 'idle', unread: true, summary: 'Fixed the tests' },
      title: 'Renamed elsewhere',
    })
  })

  it('leaves a started run running', async () => {
    const { store, arrive, row } = await openList(chat({ status: 'idle', unread: true }))
    store.handleSessionStatus('s-1', 'busy', { reasoning_effort: 'high' })
    await arrive(chat({ status: 'idle', unread: true, summary: 'Before', reasoning_effort: 'low' }))
    expect(row()).toMatchObject({
      ...{ status: 'busy', unread: false, summary: '', reasoning_effort: 'high' },
    })
  })

  it('leaves the run of a chat it brings first as it is', async () => {
    const { store, arrive, row } = await openList()
    store.handleSessionStatus('s-1', 'idle')
    store.handleSessionStatus('s-2', 'busy')
    await arrive(chat(), chat({ id: 's-2', status: 'idle', summary: 'Before' }))
    expect(row()).toMatchObject({ status: 'idle', unread: true })
    expect(row('s-2')).toMatchObject({ status: 'busy', summary: '' })
  })

  it('keeps a chat that was created or renamed here', async () => {
    const { store, arrive } = await openList(chat())
    vi.mocked(patchHarnessSession).mockResolvedValueOnce(chat({ title: 'Renamed here' }))
    await store.renameSession('s-1', 'Renamed here')
    vi.mocked(createHarnessSession).mockResolvedValueOnce(chat({ id: 's-2', title: 'New' }))
    store.composerChat = newChatOf('ws-1')
    await store.createSession(buildNewChatDraft())
    store.handleSessionStatus('s-2', 'idle')
    await arrive(chat({ title: 'Old' }))
    expect(store.sessions.map(({ title, status }) => [title, status])).toEqual([
      ['New', 'idle'],
      ['Renamed here', 'busy'],
    ])
    expect(store.activeSessionId).toBe('s-2')
  })

  it('does not bring a deleted chat back', async () => {
    const { store, arrive } = await openList(chat(), chat({ id: 's-2' }))
    await store.removeSession('s-1')
    expect(deleteHarnessSession).toHaveBeenCalledWith('s-1')
    store.handleSessionStatus('s-1', 'idle')
    await arrive(chat(), chat({ id: 's-2' }))
    expect(store.sessions.map(({ id }) => id)).toEqual(['s-2'])
  })

  it.each([
    ['stays read', () => Promise.resolve(), false],
    ['is unread again when the server refuses it', () => Promise.reject(new Error('no')), true],
  ])('a chat read meanwhile %s', async (_name, persist, unread) => {
    const { store, arrive, row } = await openList(chat({ status: 'idle', unread: true }))
    let settle: () => void = () => undefined
    vi.mocked(markHarnessSessionRead).mockReturnValueOnce(
      new Promise<void>((resolve) => {
        settle = resolve
      }).then(persist),
    )
    const read = store.markSessionRead('s-1')
    await arrive(chat({ status: 'idle', unread: true }))
    expect(row()?.unread).toBe(false)
    settle()
    await read
    expect(row()?.unread).toBe(unread)
  })
})

describe('after an interruption', () => {
  it('is asked for again, once, although one is on its way', async () => {
    const { store, arrive, row } = await openList(chat({ status: 'idle' }))
    store.handleSessionStatus('s-1', 'busy')
    vi.mocked(listHarnessSessions).mockResolvedValueOnce([
      chat({ status: 'idle', summary: 'Ended meanwhile' }),
    ])
    const refreshes = [store.fetchSessions('ws-1', true), store.fetchSessions('ws-1', true)]
    await arrive(chat({ status: 'idle' }))
    await expect(Promise.all(refreshes)).resolves.toEqual([true, true])
    expect(row()).toMatchObject({ status: 'idle', summary: 'Ended meanwhile' })
    expect(listHarnessSessions).toHaveBeenCalledTimes(3)
  })

  it('is not asked for once another workspace is open', async () => {
    const { store, arrive } = await openList(chat())
    const refreshed = store.fetchSessions('ws-1', true)
    vi.mocked(listHarnessSessions).mockResolvedValueOnce([
      chat({ id: 's-9', workspace_id: 'ws-2' }),
    ])
    await store.fetchSessions('ws-2')
    await arrive(chat())
    await refreshed
    expect(store.sessions.map(({ id }) => id)).toEqual(['s-9'])
    expect(listHarnessSessions).toHaveBeenCalledTimes(3)
  })
})

it('a session list asked for later is taken as it is', async () => {
  const { store, arrive, row } = await openList(chat())
  store.handleSessionStatus('s-1', 'idle')
  await arrive(chat())
  vi.mocked(listHarnessSessions).mockResolvedValueOnce([chat({ title: 'Now' })])
  await store.fetchSessions('ws-1')
  expect(row()).toMatchObject({ title: 'Now', status: 'busy', unread: false })
  vi.mocked(listHarnessSessions).mockResolvedValueOnce([])
  await store.fetchSessions('ws-1')
  expect(store.sessions).toEqual([])
})
