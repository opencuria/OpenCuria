import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive } from 'vue'
import type { ApiKey } from '@opencuria/client/types/credentials'

import ApiKeysPanel from './ApiKeysPanel.vue'

const store = reactive({
  keys: [] as ApiKey[],
  loading: false,
  error: null as string | null,
  fetchKeys: vi.fn(),
})
vi.mock('@/stores/apiKeys', () => ({ useApiKeyStore: () => store }))

const KEY: ApiKey = {
  id: 'key-1',
  name: 'CI',
  key_prefix: 'kai_ab',
  is_active: true,
  created_at: '2026-01-01T00:00:00Z',
  last_used_at: null,
  expires_at: null,
  permissions: [],
}

const RevokeStub = {
  name: 'RevokeApiKeyDialog',
  props: ['apiKey'],
  emits: ['close'],
  template: '<div />',
}
const stubs = {
  CreateApiKeyDialog: true,
  LoadingSpinner: { template: '<span data-testid="spinner" />' },
  ApiKeyCard: {
    props: ['apiKey'],
    emits: ['revoke'],
    template: '<button class="key" @click="$emit(\'revoke\', apiKey)">{{ apiKey.name }}</button>',
  },
  RevokeApiKeyDialog: RevokeStub,
}

beforeEach(() => {
  Object.assign(store, { keys: [], loading: false, error: null })
  store.fetchKeys.mockClear()
})

describe('ApiKeysPanel', () => {
  it('loads the keys and lists them', () => {
    store.keys = [KEY]
    const wrapper = mount(ApiKeysPanel, { global: { stubs } })
    expect(store.fetchKeys).toHaveBeenCalledOnce()
    expect(wrapper.get('.key').text()).toBe('CI')
  })

  it('shows loading, error and empty states', () => {
    store.loading = true
    expect(
      mount(ApiKeysPanel, { global: { stubs } }).find('[data-testid="spinner"]').exists(),
    ).toBe(true)
    store.loading = false
    store.error = 'Forbidden'
    expect(mount(ApiKeysPanel, { global: { stubs } }).text()).toContain('Forbidden')
    store.error = null
    expect(mount(ApiKeysPanel, { global: { stubs } }).text()).toContain('No API keys yet')
  })

  it('keeps showing the keys while they refresh', () => {
    store.keys = [KEY]
    store.loading = true
    const wrapper = mount(ApiKeysPanel, { global: { stubs } })
    expect(wrapper.find('[data-testid="spinner"]').exists()).toBe(false)
    expect(wrapper.find('.key').exists()).toBe(true)
  })

  it('asks before revoking a key and forgets it on close', async () => {
    store.keys = [KEY]
    const wrapper = mount(ApiKeysPanel, { global: { stubs } })
    expect(wrapper.getComponent(RevokeStub).props('apiKey')).toBeNull()
    await wrapper.get('.key').trigger('click')
    expect(wrapper.getComponent(RevokeStub).props('apiKey')).toEqual(KEY)
    wrapper.getComponent(RevokeStub).vm.$emit('close')
    await wrapper.vm.$nextTick()
    expect(wrapper.getComponent(RevokeStub).props('apiKey')).toBeNull()
  })
})
