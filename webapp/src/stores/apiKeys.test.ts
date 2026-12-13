import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { toast } from 'vue-sonner'
import type { ApiKey } from '@opencuria/client/types/credentials'

import * as authApi from '@/services/auth.api'
import { useApiKeyStore } from './apiKeys'

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
vi.mock('@/services/auth.api', () => ({
  listApiKeys: vi.fn(),
  listApiKeyPermissions: vi.fn(),
  createApiKey: vi.fn(),
  updateApiKey: vi.fn(),
  deleteApiKey: vi.fn(),
}))

function apiKey(overrides: Partial<ApiKey> = {}): ApiKey {
  return {
    id: 'k1',
    name: 'CI',
    key_prefix: 'oc_123',
    permissions: ['skills:read'],
    is_active: true,
    created_at: '2026-01-01T00:00:00Z',
    expires_at: null,
    last_used_at: null,
    ...overrides,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('API key store', () => {
  it('loads the keys and reports a failed load', async () => {
    const store = useApiKeyStore()
    vi.mocked(authApi.listApiKeys).mockResolvedValueOnce([apiKey()])
    const loading = store.fetchKeys()
    expect(store.loading).toBe(true)
    await loading
    expect(store.keys).toEqual([apiKey()])
    expect(store.loading).toBe(false)

    vi.mocked(authApi.listApiKeys).mockRejectedValueOnce(new Error('Forbidden'))
    await store.fetchKeys()
    expect(store.error).toBe('Forbidden')
    vi.mocked(authApi.listApiKeys).mockRejectedValueOnce('down')
    await store.fetchKeys()
    expect(store.error).toBe('Failed to load API keys')
  })

  it('lists permissions and stays quiet when they cannot load', async () => {
    const store = useApiKeyStore()
    const permission = {
      value: 'skills:read',
      label: 'Read skills',
      group: 'Skills',
      description: '',
    }
    vi.mocked(authApi.listApiKeyPermissions).mockResolvedValueOnce([permission])
    await store.fetchAvailablePermissions()
    expect(store.availablePermissions).toEqual([permission])
    vi.mocked(authApi.listApiKeyPermissions).mockRejectedValueOnce(new Error('offline'))
    await store.fetchAvailablePermissions()
    expect(store.availablePermissions).toEqual([permission])
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('creates a key, reloads the list and returns the secret once', async () => {
    const store = useApiKeyStore()
    const created = { ...apiKey({ id: 'k2' }), key: 'oc_secret' }
    vi.mocked(authApi.createApiKey).mockResolvedValueOnce(created)
    vi.mocked(authApi.listApiKeys).mockResolvedValueOnce([apiKey({ id: 'k2' })])
    await expect(store.createKey({ name: 'CI', permissions: [] })).resolves.toEqual(created)
    expect(store.keys.map((key) => key.id)).toEqual(['k2'])

    vi.mocked(authApi.createApiKey).mockRejectedValueOnce(new Error('Name taken'))
    await expect(store.createKey({ name: 'CI', permissions: [] })).resolves.toBeNull()
    expect(toast.error).toHaveBeenCalledWith(
      'Creation failed',
      expect.objectContaining({ description: 'Name taken' }),
    )
  })

  it('updates permissions in place, silently on request', async () => {
    const store = useApiKeyStore()
    vi.mocked(authApi.listApiKeys).mockResolvedValueOnce([apiKey(), apiKey({ id: 'k2' })])
    await store.fetchKeys()
    vi.mocked(authApi.updateApiKey).mockResolvedValue(apiKey({ permissions: [] }))
    await expect(store.updateKeyPermissions('k1', [])).resolves.toBe(true)
    expect(store.keys[0]?.permissions).toEqual([])
    expect(store.keys[1]?.id).toBe('k2')
    expect(toast.success).toHaveBeenCalledWith('Permissions updated', expect.anything())

    vi.mocked(toast.success).mockClear()
    await store.updateKeyPermissions('k1', [], { silent: true })
    expect(toast.success).not.toHaveBeenCalled()
    vi.mocked(authApi.updateApiKey).mockRejectedValue(new Error('Gone'))
    await expect(store.updateKeyPermissions('k1', [], { silent: true })).resolves.toBe(false)
    expect(toast.error).not.toHaveBeenCalled()
    await expect(store.updateKeyPermissions('k1', [])).resolves.toBe(false)
    expect(toast.error).toHaveBeenCalledWith(
      'Update failed',
      expect.objectContaining({ description: 'Gone' }),
    )
  })

  it('revokes a key and reloads, or reports why it could not', async () => {
    const store = useApiKeyStore()
    vi.mocked(authApi.deleteApiKey).mockResolvedValueOnce(undefined)
    vi.mocked(authApi.listApiKeys).mockResolvedValueOnce([])
    await expect(store.revokeKey('k1')).resolves.toBe(true)
    expect(authApi.deleteApiKey).toHaveBeenCalledWith('k1')
    expect(authApi.listApiKeys).toHaveBeenCalledOnce()
    vi.mocked(authApi.deleteApiKey).mockRejectedValueOnce(new Error('Not yours'))
    await expect(store.revokeKey('k1')).resolves.toBe(false)
    expect(toast.error).toHaveBeenCalledWith(
      'Revocation failed',
      expect.objectContaining({ description: 'Not yours' }),
    )
  })
})
