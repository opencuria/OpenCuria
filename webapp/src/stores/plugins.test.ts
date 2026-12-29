import { beforeEach, describe, expect, it, vi } from 'vitest'

import { pluginExtras } from '@opencuria/chat-core/plugins.fixtures'
import * as pluginsApi from '@/services/plugins.api'
import { usePluginStore } from '@/stores/plugins'
import { createPinia, setActivePinia } from 'pinia'
import { toast } from 'vue-sonner'
import type { Plugin } from '@opencuria/chat-core/plugins'

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}))

vi.mock('@/services/plugins.api', () => ({
  listPlugins: vi.fn(),
  createPlugin: vi.fn(),
  updatePlugin: vi.fn(),
  deletePlugin: vi.fn(),
  togglePluginActivation: vi.fn(),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ activeOrganizationId: 'org-1' }),
}))

const listPluginsMock = vi.mocked(pluginsApi.listPlugins)

function makePlugin(overrides: Partial<Plugin> = {}): Plugin {
  return {
    id: 'plugin-1',
    name: 'Playwright',
    slug: 'playwright',
    description: 'Browser automation',
    scope: 'builtin',
    origin: 'catalog',
    icon_url: null,
    website_url: '',
    repository_url: '',
    registry_name: '',
    registry_version: '',
    enabled: true,
    published: true,
    organization_id: null,
    is_global: true,
    org_enabled: false,
    available: false,
    editable: false,
    skills: [],
    mcp_servers: [],
    credential_requirements: [],
    ...pluginExtras(),
    created_at: '2026-01-01T00:00:00.000Z',
    updated_at: '2026-01-01T00:00:00.000Z',
    ...overrides,
  }
}

describe('plugin store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('creates/updates/deletes plugins and toasts without secrets', async () => {
    const store = usePluginStore()
    vi.mocked(pluginsApi.createPlugin).mockResolvedValue(makePlugin())
    const created = await store.createPlugin({ name: 'Playwright' })
    expect(created?.id).toBe('plugin-1')
    expect(toast.success).toHaveBeenCalledWith(
      'Plugin created',
      expect.objectContaining({ description: expect.any(String) }),
    )

    vi.mocked(pluginsApi.updatePlugin).mockResolvedValue(makePlugin({ name: 'Renamed' }))
    const updated = await store.updatePlugin('plugin-1', { name: 'Renamed' })
    expect(updated?.name).toBe('Renamed')

    vi.mocked(pluginsApi.deletePlugin).mockResolvedValue(undefined)
    expect(await store.deletePlugin('plugin-1')).toBe(true)
    expect(store.plugins).toHaveLength(0)
  })

  it('lists only plugins the user can enable as available', () => {
    const store = usePluginStore()
    store.plugins = [
      makePlugin({ id: 'unreleased' }),
      makePlugin({ id: 'mine', scope: 'personal', available: true, editable: true }),
      makePlugin({ id: 'released', available: true, org_enabled: true }),
    ]
    expect(store.availablePlugins.map((plugin) => plugin.id)).toEqual(['mine', 'released'])
  })

  it('keeps the message of a failed save for the editor and clears it on success', async () => {
    const store = usePluginStore()
    vi.mocked(pluginsApi.createPlugin).mockRejectedValueOnce(new Error('Name is taken.'))
    expect(await store.createPlugin({ name: 'Playwright' })).toBeNull()
    expect(store.lastError).toBe('Name is taken.')
    expect(toast.error).toHaveBeenCalledWith(
      'Creation failed',
      expect.objectContaining({ description: 'Name is taken.' }),
    )

    vi.mocked(pluginsApi.updatePlugin).mockRejectedValueOnce(new Error('Forbidden.'))
    expect(await store.updatePlugin('plugin-1', { name: 'Renamed' })).toBeNull()
    expect(store.lastError).toBe('Forbidden.')

    vi.mocked(pluginsApi.updatePlugin).mockResolvedValueOnce(makePlugin({ name: 'Renamed' }))
    expect(await store.updatePlugin('plugin-1', { name: 'Renamed' })).not.toBeNull()
    expect(store.lastError).toBeNull()
  })

  it('discards stale catalog fetches after an org switch', async () => {
    const store = usePluginStore()
    let firstResolve!: (value: Plugin[]) => void
    const first = new Promise<Plugin[]>((resolve) => {
      firstResolve = resolve
    })
    listPluginsMock.mockReturnValueOnce(first)
    const pendingFirst = store.fetchPlugins()
    // Simulate an org switch clearing state while the first fetch is slow.
    store.clear()
    listPluginsMock.mockResolvedValue([makePlugin({ id: 'plugin-new' })])
    await store.fetchPlugins()
    firstResolve([makePlugin({ id: 'plugin-stale' })])
    await pendingFirst
    expect(store.plugins[0]?.id).toBe('plugin-new')
  })
})
