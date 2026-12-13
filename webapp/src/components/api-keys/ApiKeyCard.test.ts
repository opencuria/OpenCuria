import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ApiKeyCard from './ApiKeyCard.vue'
import type { ApiKey } from '@opencuria/client/types/credentials'
import { nth } from '@/components/queries.fixtures'

const stores = vi.hoisted(() => ({
  keys: {
    availablePermissions: ['workspaces:read', 'workspaces:create'].map((value) => ({
      value,
      label: value,
      description: '',
      group: 'Workspaces',
    })),
    fetchAvailablePermissions: vi.fn(),
    updateKeyPermissions: vi.fn(),
  },
}))
vi.mock('@/stores/apiKeys', () => ({ useApiKeyStore: () => stores.keys }))
vi.mock('vue-sonner', () => ({ toast: { error: vi.fn() } }))

const apiKey: ApiKey = {
  id: 'key-1',
  name: 'Integration',
  key_prefix: 'kai_test',
  is_active: true,
  permissions: ['workspaces:read', 'workspaces:create'],
  created_at: '2026-01-01',
  last_used_at: null,
  expires_at: null,
}
enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())
beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers()
  vi.clearAllMocks()
  stores.keys.updateKeyPermissions.mockResolvedValue(true)
})
async function autosave() {
  await vi.advanceTimersByTimeAsync(500)
  await flushPromises()
}

describe('API key permission autosave', () => {
  it('saves restricted permissions without closing and requires explicit full access', async () => {
    const wrapper = mount(ApiKeyCard, { props: { apiKey } })
    await wrapper.get('button:not([title])').trigger('click')
    await nth(wrapper.findAll('[role="checkbox"]'), 0).trigger('click')
    await autosave()
    expect(stores.keys.updateKeyPermissions).toHaveBeenCalledExactlyOnceWith(
      'key-1',
      ['workspaces:create'],
      { silent: true },
    )
    expect(nth(wrapper.findAll('[role="checkbox"]'), 1).attributes('disabled')).toBeDefined()
    await wrapper.get('[role="switch"]').trigger('click')
    await autosave()
    expect(stores.keys.updateKeyPermissions).toHaveBeenLastCalledWith('key-1', [], { silent: true })
    expect(wrapper.text()).not.toMatch(/Saving|Save Changes/)
  })

  it('retains failed edits for retry and never edits revoked keys', async () => {
    stores.keys.updateKeyPermissions.mockResolvedValueOnce(false)
    const wrapper = mount(ApiKeyCard, { props: { apiKey } })
    await wrapper.get('button:not([title])').trigger('click')
    await nth(wrapper.findAll('[role="checkbox"]'), 0).trigger('click')
    await autosave()
    expect(wrapper.text()).toContain('Changes not saved')
    await wrapper.get('[role="status"] button').trigger('click')
    await flushPromises()
    expect(stores.keys.updateKeyPermissions).toHaveBeenCalledTimes(2)
    const revoked = mount(ApiKeyCard, { props: { apiKey: { ...apiKey, is_active: false } } })
    expect(revoked.find('[role="switch"]').exists()).toBe(false)
  })
})
