import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import WorkspacePluginSetups from './WorkspacePluginSetups.vue'
import * as pluginsApi from '@/services/plugins.api'
import type { WorkspacePluginSetup } from '@opencuria/chat-core/plugins'

vi.mock('@/services/plugins.api', () => ({
  workspaceSetups: vi.fn(),
  rerunWorkspaceSetup: vi.fn(),
}))
const setupsMock = vi.mocked(pluginsApi.workspaceSetups)
const rerunMock = vi.mocked(pluginsApi.rerunWorkspaceSetup)

function setup(overrides: Partial<WorkspacePluginSetup> = {}): WorkspacePluginSetup {
  return {
    plugin_id: 'p-docs',
    plugin_name: 'Documents',
    icon_url: null,
    status: 'ready',
    current: true,
    log: 'Documents are ready.',
    exit_code: 0,
    started_at: null,
    finished_at: null,
    ...overrides,
  }
}

const mounted: ReturnType<typeof mount>[] = []
function mountSetups() {
  const wrapper = mount(WorkspacePluginSetups, { props: { workspaceId: 'ws-1' } })
  mounted.push(wrapper)
  return wrapper
}

describe('WorkspacePluginSetups', () => {
  beforeEach(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    vi.clearAllMocks()
  })
  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => {
      wrapper.unmount()
    })
  })

  it('shows each plugin with its state and output', async () => {
    setupsMock.mockResolvedValue([
      setup(),
      setup({ plugin_id: 'p-fail', plugin_name: 'Broken', status: 'failed', log: 'exit 3' }),
      setup({ plugin_id: 'p-run', plugin_name: 'Busy', status: 'running', log: '' }),
    ])
    const wrapper = mountSetups()
    await flushPromises()

    expect(setupsMock).toHaveBeenCalledWith('ws-1')
    const text = wrapper.text()
    expect(text).toContain('Documents')
    expect(text).toContain('Ready')
    expect(text).toContain('Setup failed')
    expect(text).toContain('Setting up…')
    expect(
      wrapper.get('[data-testid="workspace-plugin-setup-rerun-p-run"]').attributes('disabled'),
    ).toBeDefined()
    await wrapper.get('[data-testid="workspace-plugin-setup-log-p-fail"]').trigger('click')
    expect(wrapper.text()).toContain('exit 3')
  })

  it('sets a plugin up again and shows a refusal', async () => {
    setupsMock.mockResolvedValue([setup()])
    rerunMock
      .mockResolvedValueOnce([setup({ status: 'pending' })])
      .mockRejectedValueOnce(new Error('No setup here'))
    const wrapper = mountSetups()
    await flushPromises()

    await wrapper.get('[data-testid="workspace-plugin-setup-rerun-p-docs"]').trigger('click')
    await flushPromises()
    expect(rerunMock).toHaveBeenCalledWith('ws-1', 'p-docs')
    expect(wrapper.text()).toContain('Waiting to set up')

    await wrapper.get('[data-testid="workspace-plugin-setup-rerun-p-docs"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('No setup here')
  })

  it('renders nothing without setups or when they cannot be read', async () => {
    setupsMock.mockRejectedValue(new Error('Forbidden'))
    const wrapper = mountSetups()
    await flushPromises()

    expect(wrapper.find('[data-testid="workspace-plugin-setups"]').exists()).toBe(false)
  })
})
