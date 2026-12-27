import { beforeEach, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'

import { listSkills } from '@/services/skills.api'
import { mountComposable } from './composableHost.fixtures'
import { useSelectableSkills } from './useSelectableSkills'

const reconnects = new Set<() => void>()
vi.mock('@/services/socket', () => ({
  onReconnect: (callback: () => void) => {
    reconnects.add(callback)
    return () => reconnects.delete(callback)
  },
}))
vi.mock('@/services/skills.api', () => ({ listSkills: vi.fn() }))

const REVIEW: SelectableSkill = {
  id: 'k1',
  name: 'Review',
  description: '',
  plugin_id: 'p1',
  plugin_name: 'Tools',
  scope: 'personal',
}

beforeEach(() => {
  setActivePinia(createPinia())
})

it('offers the skills again after an outage and stops with its page', async () => {
  vi.mocked(listSkills).mockRejectedValueOnce(new Error('No answer'))
  const { result: skills, wrapper } = mountComposable(useSelectableSkills)
  await flushPromises()
  expect(skills.value).toEqual([])

  vi.mocked(listSkills).mockResolvedValueOnce([REVIEW])
  for (const reconnect of reconnects) reconnect()
  await flushPromises()
  expect(skills.value).toEqual([REVIEW])

  wrapper.unmount()
  expect(reconnects.size).toBe(0)
})
