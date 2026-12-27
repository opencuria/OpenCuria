import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { composableHost } from './composableHost.fixtures'
import { useSessionRouteQuery } from './useSessionRouteQuery'

enableAutoUnmount(afterEach)

const harness = reactive({
  sessions: [] as HarnessSession[],
  activeSessionId: null as string | null,
  setActiveSession: (id: string | null) => {
    harness.activeSessionId = id
  },
  /** Whether the server listed the chats. */
  fetchSessions: vi.fn<(workspaceId: string) => Promise<boolean>>(),
})
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))
const info = vi.fn()
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => ({ info }) }))

/** The server lists these chats from now on. */
function serverLists(...ids: string[]): void {
  harness.fetchSessions.mockImplementation(() => {
    harness.sessions = ids.map((id) => buildHarnessSession({ id }))
    return Promise.resolve(true)
  })
}

async function setup(path: string) {
  const router: Router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/workspaces/:id', component: { template: '<div />' } }],
  })
  await router.push(path)
  let result!: ReturnType<typeof useSessionRouteQuery>
  mount(
    composableHost(() => {
      result = useSessionRouteQuery(() => String(router.currentRoute.value.params['id']))
    }),
    { global: { plugins: [router] } },
  )
  await flushPromises()
  return { result, query: () => router.currentRoute.value.query, router }
}

beforeEach(() => {
  vi.useFakeTimers()
  harness.fetchSessions.mockReset()
  harness.activeSessionId = null
  harness.sessions = [buildHarnessSession({ id: 's1' })]
  serverLists('s1')
})
afterEach(() => {
  vi.useRealTimers()
})

describe('the chat the route names', () => {
  it('opens at once when it is listed', async () => {
    const { result } = await setup('/workspaces/ws-1?session=s1')
    expect(harness.activeSessionId).toBe('s1')
    expect(result.awaited.value).toBeNull()
    expect(harness.fetchSessions).not.toHaveBeenCalled()
  })

  it('opens once the server lists it, also with a list somebody else asked for', async () => {
    harness.fetchSessions.mockReturnValue(new Promise(() => undefined))
    const { result } = await setup('/workspaces/ws-1?session=s2')
    expect(harness.fetchSessions).toHaveBeenCalledWith('ws-1')
    expect(result.awaited.value).toBe('s2')
    expect(harness.activeSessionId).toBeNull()

    harness.sessions = [buildHarnessSession({ id: 's2' })]
    await flushPromises()
    expect(harness.activeSessionId).toBe('s2')
    expect(result.awaited.value).toBeNull()
  })

  it('opens when a first list was on its way before the chat existed', async () => {
    serverLists('s1', 's2')
    harness.fetchSessions.mockResolvedValueOnce(true)
    await setup('/workspaces/ws-1?session=s2')
    expect(harness.fetchSessions).toHaveBeenCalledTimes(2)
    expect(harness.activeSessionId).toBe('s2')
  })

  it('waits while the server is away and opens when it answers', async () => {
    harness.fetchSessions.mockResolvedValue(false)
    const { result, query } = await setup('/workspaces/ws-1?session=s2')
    expect(result.awaited.value).toBe('s2')
    expect(result.loadFailed.value).toBe(true)

    serverLists('s2')
    await vi.advanceTimersByTimeAsync(5_000)
    expect(harness.activeSessionId).toBe('s2')
    expect(result.loadFailed.value).toBe(false)
    expect(query()).toEqual({ session: 's2' })
    harness.fetchSessions.mockClear()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(harness.fetchSessions).not.toHaveBeenCalled()
  })

  it('leaves the route when the workspace does not have it', async () => {
    const { result, query } = await setup('/workspaces/ws-1?session=elsewhere&tab=files')
    await flushPromises()
    expect(info).toHaveBeenCalledWith('This chat is no longer available.')
    expect(harness.activeSessionId).toBeNull()
    expect(query()).toEqual({ tab: 'files' })
    expect(result.awaited.value).toBeNull()
  })

  it('takes the place of the chat that was open', async () => {
    const { router } = await setup('/workspaces/ws-1?session=s1')
    harness.fetchSessions.mockResolvedValue(false)
    await router.push('/workspaces/ws-1?session=s2')
    await flushPromises()
    expect(harness.activeSessionId).toBeNull()
    expect(router.currentRoute.value.query).toEqual({ session: 's2' })
  })

  it('is not waited for any more when the route goes on', async () => {
    harness.fetchSessions.mockResolvedValue(false)
    const { result, router } = await setup('/workspaces/ws-1?session=s2')
    await router.push('/workspaces/ws-2?session=s3')
    serverLists('s2', 's3')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(5_000)
    expect(harness.fetchSessions).toHaveBeenLastCalledWith('ws-2')
    expect(harness.activeSessionId).toBe('s3')

    await router.push('/workspaces/ws-2')
    await flushPromises()
    expect(result.awaited.value).toBeNull()
  })
})

describe('the open chat', () => {
  it('is named in the route, which a new chat leaves', async () => {
    const { query } = await setup('/workspaces/ws-1?tab=files')
    harness.setActiveSession('s1')
    await flushPromises()
    expect(query()).toEqual({ tab: 'files', session: 's1' })
    harness.setActiveSession(null)
    await flushPromises()
    expect(query()).toEqual({ tab: 'files' })
  })

  it('leaves the route alone when that names the next chat already', async () => {
    const { query, router } = await setup('/workspaces/ws-1?session=s1')
    harness.fetchSessions.mockReturnValue(new Promise(() => undefined))
    await router.push('/workspaces/ws-2?session=s9')
    harness.setActiveSession(null)
    await flushPromises()
    expect(query()).toEqual({ session: 's9' })
  })
})
