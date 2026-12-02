import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useHarnessStore } from '@/stores/harness'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
  }
})

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    workspace_id: 'ws-1',
    title: 'Chat',
    model: 'acme/think',
    reasoning_effort: 'high',
    ...overrides,
  })
}

describe('harness store session lineage', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('returns root then child for a subagent session', () => {
    const store = useHarnessStore()
    store.sessions = [
      makeSession({ id: 'root', title: 'Root chat' }),
      makeSession({
        id: 'child',
        parent_id: 'root',
        title: 'Explore auth',
        agent_name: 'explore',
      }),
    ]
    store.setActiveSession('child')
    expect(store.activeSessionLineage.map((session) => session.id)).toEqual(['root', 'child'])
  })

  it('is cycle-safe', () => {
    const store = useHarnessStore()
    store.sessions = [
      makeSession({ id: 'a', parent_id: 'b' }),
      makeSession({ id: 'b', parent_id: 'a' }),
    ]
    store.setActiveSession('a')
    expect(store.activeSessionLineage.map((session) => session.id)).toEqual(['b', 'a'])
  })
})
