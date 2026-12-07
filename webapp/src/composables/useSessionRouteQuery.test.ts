import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { composableHost } from './composableHost.fixtures'
import { useSessionRouteQuery } from './useSessionRouteQuery'

const harness = reactive({
  sessions: [] as HarnessSession[],
  setActiveSession: vi.fn(),
  fetchSessions: vi.fn(() => Promise.resolve()),
})
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))

async function setup(path: string, workspaceId = 'ws-1') {
  const router: Router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/workspaces/:id', component: { template: '<div />' } }],
  })
  await router.push(path)
  let result!: ReturnType<typeof useSessionRouteQuery>
  mount(
    composableHost(() => {
      result = useSessionRouteQuery(() => workspaceId)
    }),
    { global: { plugins: [router] } },
  )
  await flushPromises()
  return { router, result }
}

beforeEach(() => {
  vi.clearAllMocks()
  harness.fetchSessions.mockReset()
  harness.fetchSessions.mockResolvedValue(undefined)
  harness.sessions = [buildHarnessSession({ id: 's1' })]
})

describe('useSessionRouteQuery', () => {
  it('opens the chat named in the query', async () => {
    await setup('/workspaces/ws-1?session=s1')
    expect(harness.fetchSessions).not.toHaveBeenCalled()
    expect(harness.setActiveSession).toHaveBeenCalledWith('s1')
  })

  it('loads the sessions first when the chat is newer than the list', async () => {
    harness.fetchSessions.mockImplementationOnce(() => {
      harness.sessions = [...harness.sessions, buildHarnessSession({ id: 's2' })]
      return Promise.resolve()
    })
    await setup('/workspaces/ws-1?session=s2')
    expect(harness.fetchSessions).toHaveBeenCalledWith('ws-1')
    expect(harness.setActiveSession).toHaveBeenCalledWith('s2')
  })

  it('ignores a chat this workspace does not have', async () => {
    await setup('/workspaces/ws-1?session=elsewhere')
    expect(harness.setActiveSession).not.toHaveBeenCalled()
  })

  it('writes the open chat into the query and drops it for a new chat', async () => {
    const { router, result } = await setup('/workspaces/ws-1?tab=files')
    result.syncSessionQuery('s1')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ tab: 'files', session: 's1' })
    result.syncSessionQuery(null)
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ tab: 'files' })
  })

  it('keeps the query while the sessions are still unknown', async () => {
    harness.sessions = []
    const { router, result } = await setup('/workspaces/ws-1?session=s1')
    result.syncSessionQuery(null)
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ session: 's1' })
  })
})
