import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import * as skillsApi from '@/services/skills.api'
import { useSkillStore } from './skills'

vi.mock('@/services/skills.api', () => ({ listSkills: vi.fn() }))

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('skill store', () => {
  it('loads the selectable skills', async () => {
    const skill = {
      id: 's1',
      name: 'Review',
      description: '',
      plugin_id: 'p1',
      plugin_name: 'Tools',
      scope: 'personal' as const,
    }
    vi.mocked(skillsApi.listSkills).mockResolvedValueOnce([skill])
    const store = useSkillStore()
    const loading = store.fetchSkills()
    expect(store.loading).toBe(true)
    await loading
    expect(store.skills).toEqual([skill])
    expect(store.loading).toBe(false)
    expect(store.error).toBeNull()
  })

  it('keeps the last skills and explains a failed load', async () => {
    const store = useSkillStore()
    vi.mocked(skillsApi.listSkills).mockRejectedValueOnce(new Error('Forbidden'))
    await store.fetchSkills()
    expect(store.error).toBe('Forbidden')
    expect(store.loading).toBe(false)
    vi.mocked(skillsApi.listSkills).mockRejectedValueOnce(null)
    await store.fetchSkills()
    expect(store.error).toBe('Failed to load skills')
    expect(store.skills).toEqual([])
    vi.mocked(skillsApi.listSkills).mockResolvedValueOnce([])
    await store.fetchSkills()
    expect(store.error).toBeNull()
  })
})
