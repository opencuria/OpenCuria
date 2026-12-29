import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useAuthStore } from '@/stores/auth'
import { getMe } from '@/services/auth.api'
import { saveRecentModel } from '@/services/harness.api'
import { clearRecentModels, recordRecentModelUsage, useRecentModels } from '@/services/recentModels'
import type { RecentModelEntry } from '@opencuria/chat-core/recentModels'
import type { Organization, User } from '@opencuria/client/types/account'

vi.mock('@/services/auth.api', async () => {
  const actual = await vi.importActual<typeof import('@/services/auth.api')>('@/services/auth.api')
  return { ...actual, getMe: vi.fn() }
})
vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return { ...actual, saveRecentModel: vi.fn() }
})

const user: User = {
  id: 17,
  email: 'user@example.com',
  first_name: 'Test',
  last_name: 'User',
  is_instance_admin: false,
  has_password: true,
}
const org: Organization = {
  id: 'org-a',
  name: 'Organization A',
  slug: 'org-a',
  role: 'admin',
  created_at: '2025-01-01T00:00:00Z',
}

function used(id: string): RecentModelEntry {
  return { id, effort: '', harnessId: 'native', mode: 'build' }
}

function recentIds(): string[] {
  return useRecentModels().entries.value.map((entry) => entry.id)
}

describe('auth recent models lifecycle', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    clearRecentModels()
    vi.mocked(saveRecentModel).mockResolvedValue({
      model: 'openrouter/kept',
      effort: '',
      harness_id: 'native',
      mode: 'build',
      last_used_at: '',
    })
  })

  it('forgets the recent models on logout', async () => {
    const auth = useAuthStore()
    auth.user = user
    recordRecentModelUsage(used('openrouter/private'))
    expect(recentIds()).toEqual(['openrouter/private'])

    await auth.logout()

    expect(recentIds()).toEqual([])
  })

  it('forgets the recent models when the signed-in user changes', async () => {
    const auth = useAuthStore()
    auth.user = user
    auth.activeOrganizationId = org.id
    recordRecentModelUsage(used('openrouter/private'))
    vi.mocked(getMe).mockResolvedValueOnce({ ...user, id: 18, organizations: [org] })

    await auth.fetchMe()

    expect(recentIds()).toEqual([])
  })

  it('keeps the recent models when the same user is refreshed', async () => {
    const auth = useAuthStore()
    auth.user = user
    auth.activeOrganizationId = org.id
    recordRecentModelUsage(used('openrouter/kept'))
    vi.mocked(getMe).mockResolvedValueOnce({ ...user, organizations: [org] })

    await auth.fetchMe()

    expect(recentIds()).toEqual(['openrouter/kept'])
  })
})
