import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ConnectedAppsPanel from './ConnectedAppsPanel.vue'
import { listConnectedApps, revokeConnectedApp } from '@/services/connectedApps.api'
import { documentElement } from '@/components/queries.fixtures'

vi.mock('@/services/connectedApps.api', () => ({
  listConnectedApps: vi.fn(),
  revokeConnectedApp: vi.fn(),
}))
const toast = vi.hoisted(() => ({ error: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast }))
enableAutoUnmount(afterEach)

const MCP_URL = 'https://opencuria.example.com/api/v1/mcp'
const HOUR = 3_600_000

function connected(): Awaited<ReturnType<typeof listConnectedApps>> {
  return {
    mcp_url: MCP_URL,
    apps: [
      {
        id: 'code',
        name: 'Claude Code',
        host: 'claude.ai',
        created_at: new Date(Date.now() - 48 * HOUR).toISOString(),
        last_used_at: new Date(Date.now() - 3 * HOUR).toISOString(),
      },
      {
        id: 'web',
        name: 'Claude',
        host: null,
        created_at: new Date(Date.now() - HOUR).toISOString(),
        last_used_at: null,
      },
    ],
  }
}

async function mountPanel() {
  const wrapper = mount(ConnectedAppsPanel, { attachTo: document.body })
  await flushPromises()
  return wrapper
}

describe('ConnectedAppsPanel', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(listConnectedApps).mockResolvedValue(connected())
    vi.mocked(revokeConnectedApp).mockResolvedValue()
  })

  it('shows the MCP URL with its setup and the connected apps', async () => {
    const wrapper = await mountPanel()
    expect(wrapper.get('[data-testid="connected-apps-mcp-url"]').text()).toBe(MCP_URL)
    expect(wrapper.text()).toContain(`claude mcp add --transport http opencuria ${MCP_URL}`)
    const code = wrapper.get('[data-testid="connected-app-code"]').text()
    expect(code).toContain('Claude Code')
    expect(code).toContain('claude.ai')
    expect(code).toContain('last used 3h ago')
    expect(wrapper.get('[data-testid="connected-app-web"]').text()).toContain('not used yet')
  })

  it('disconnects an app after asking', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="connected-app-disconnect-code"]').trigger('click')
    await flushPromises()
    expect(revokeConnectedApp).not.toHaveBeenCalled()
    documentElement('[data-testid="connected-app-disconnect-confirm"]').click()
    await flushPromises()
    expect(revokeConnectedApp).toHaveBeenCalledWith('code')
    expect(wrapper.find('[data-testid="connected-app-code"]').exists()).toBe(false)
  })

  it('reports a failed disconnect and keeps the app', async () => {
    vi.mocked(revokeConnectedApp).mockRejectedValue(new Error('offline'))
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="connected-app-disconnect-web"]').trigger('click')
    await flushPromises()
    documentElement('[data-testid="connected-app-disconnect-confirm"]').click()
    await flushPromises()
    expect(toast.error).toHaveBeenCalled()
    expect(wrapper.find('[data-testid="connected-app-web"]').exists()).toBe(true)
  })

  it('shows an empty list and load failures', async () => {
    vi.mocked(listConnectedApps).mockResolvedValueOnce({ mcp_url: MCP_URL, apps: [] })
    const empty = await mountPanel()
    expect(empty.get('[data-testid="connected-apps-empty"]').text()).toContain('No apps connected')
    vi.mocked(listConnectedApps).mockRejectedValueOnce(new Error('Server down'))
    const failed = await mountPanel()
    expect(failed.text()).toContain('Server down')
  })
})
