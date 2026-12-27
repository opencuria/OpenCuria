import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { ApiRequestError } from '@opencuria/client/api'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { useHarnessStore } from '@/stores/harness'
import { emptyTimeline } from '@/stores/harness.fixtures'
import { listHarnessParts, listHarnessTodos } from '@/services/harness.api'

const { error } = vi.hoisted(() => ({ error: vi.fn() }))

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return { ...actual, listHarnessParts: vi.fn(), listHarnessTodos: vi.fn() }
})

vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => ({ error }) }))

const session = buildHarnessSession({ id: 's-1', workspace_id: 'ws-1' })
const AWAY = new ApiRequestError(502, 'The server answered with error 502.')

/** The open chat `s-1`, its transcript loaded once. */
async function openChat() {
  const store = useHarnessStore()
  store.sessions = [session]
  store.activeSessionId = 's-1'
  await store.fetchParts('s-1')
  return store
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(listHarnessParts).mockResolvedValue({
    ...emptyTimeline,
    session,
    messages: [{ id: 'm-1', session_id: 's-1', role: 'user', content: 'Hi', parts: [] }],
  })
})

describe('an open chat while the server is away', () => {
  it('keeps its messages without a word', async () => {
    const store = await openChat()
    vi.mocked(listHarnessParts).mockRejectedValueOnce(AWAY)
    await store.fetchParts('s-1')
    expect(store.activeMessages.map(({ content }) => content)).toEqual(['Hi'])
    expect(error).not.toHaveBeenCalled()
  })

  it('says in the chat why there is nothing to show, until it is asked for again', async () => {
    vi.mocked(listHarnessParts).mockRejectedValueOnce(AWAY)
    const store = await openChat()
    expect(store.loadErrors).toEqual({
      's-1': 'The server did not answer. Check your connection and try again.',
    })
    expect(error).not.toHaveBeenCalled()

    const again = store.fetchParts('s-1')
    expect(store.loadErrors).toEqual({})
    await again
    expect(store.activeMessages).toHaveLength(1)
  })

  it('tells the refusals of the server', async () => {
    const store = await openChat()
    vi.mocked(listHarnessParts).mockRejectedValueOnce(new ApiRequestError(403, 'No access'))
    await store.fetchParts('s-1')
    expect(error).toHaveBeenLastCalledWith('Failed to load messages', 'No access')
  })

  it('keeps its to-do list', async () => {
    const todo = {
      id: 't-1',
      order: 0,
      content: 'Run the tests',
      status: 'pending',
      priority: 'medium',
    } as const
    vi.mocked(listHarnessTodos).mockResolvedValueOnce([todo])
    const store = await openChat()
    await store.fetchTodos('s-1')
    vi.mocked(listHarnessTodos).mockRejectedValueOnce(AWAY)
    await store.fetchTodos('s-1')
    expect(store.todosBySession['s-1']).toEqual([todo])
  })
})
