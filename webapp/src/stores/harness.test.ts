import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { listHarnessParts, listHarnessSessions } from '@/services/harness.api'
import { useHarnessStore } from '@/stores/harness'
import { emptyTimeline } from './harness.fixtures'

vi.mock('@/services/harness.api', async () =>
  (await import('@/stores/harness.fixtures')).harnessApiModule(),
)

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('harness store', () => {
  it('lists, opens and loads a chat through its composed parts', async () => {
    const session = buildHarnessSession({ id: 's1', workspace_id: 'ws-1', title: 'Chat' })
    vi.mocked(listHarnessSessions).mockResolvedValue([session])
    vi.mocked(listHarnessParts).mockResolvedValue({
      ...emptyTimeline,
      session,
      messages: [{ id: 'm1', session_id: 's1', role: 'user', content: 'hi', parts: [] }],
    })
    const store = useHarnessStore()
    await store.fetchSessions('ws-1')
    expect(store.sessions.map((item) => item.id)).toEqual(['s1'])
    store.setActiveSession('s1')
    await store.fetchParts('s1')
    expect(store.activeSession?.id).toBe('s1')
    expect(store.activeMessages.map((message) => message.id)).toEqual(['m1'])
  })

  it('forgets every session, transcript and selection on reset', async () => {
    const session = buildHarnessSession({ id: 's1', workspace_id: 'ws-1' })
    vi.mocked(listHarnessSessions).mockResolvedValue([session])
    const store = useHarnessStore()
    await store.fetchSessions('ws-1')
    store.setActiveSession('s1')
    store.setViewingSession('s1')
    store.setComposerModel('acme/think')
    store.agentConfigs = [
      {
        agent: 'build',
        mode: 'primary',
        description: '',
        model: 'm',
        effort: '',
        inherit_model: false,
        effort_strategy: 'fixed',
      },
    ]
    store.reset()
    expect(store.sessions).toEqual([])
    expect(store.activeSessionId).toBeNull()
    expect(store.viewingSessionId).toBeNull()
    expect(store.agentConfigs).toEqual([])
    expect(store.composerDirty).toBe(false)
    expect(store.loading).toBe(false)
    expect(store.error).toBeNull()
  })

  it('drops a session list that arrives after a reset', async () => {
    let answer!: (sessions: ReturnType<typeof buildHarnessSession>[]) => void
    vi.mocked(listHarnessSessions).mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const store = useHarnessStore()
    const pending = store.fetchSessions('ws-1')
    store.reset()
    answer([buildHarnessSession({ id: 'late', workspace_id: 'ws-1' })])
    await pending
    expect(store.sessions).toEqual([])
  })
})
