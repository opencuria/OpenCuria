import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'

import CoreCapabilitiesSection from './CoreCapabilitiesSection.vue'
import * as pluginsApi from '@/services/plugins.api'
import type { CorePlugin } from '@opencuria/chat-core/plugins'

vi.mock('@/services/plugins.api', () => ({
  listCorePlugins: vi.fn(),
  setCorePlugin: vi.fn(),
}))
const auth = reactive({ activeOrganizationId: 'org-1' })
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

const listMock = vi.mocked(pluginsApi.listCorePlugins)
const setMock = vi.mocked(pluginsApi.setCorePlugin)

const capabilities: CorePlugin[] = [
  { id: 'apps', name: 'Apps', description: 'Send apps to the phone.', enabled: true },
  { id: 'cua', name: 'Computer Use', description: 'Operate the desktop.', enabled: false },
]

enableAutoUnmount(afterEach)

describe('CoreCapabilitiesSection', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    auth.activeOrganizationId = 'org-1'
    listMock.mockResolvedValue(capabilities)
  })

  it('lists the core capabilities with their state', async () => {
    const wrapper = mount(CoreCapabilitiesSection)
    await flushPromises()

    expect(wrapper.text()).toContain('Core capabilities')
    expect(wrapper.text()).toContain('Operate the desktop.')
    expect(wrapper.get('[data-testid="core-toggle-apps"]').attributes('aria-label')).toBe(
      'Switch off Apps',
    )
    expect(wrapper.get('[data-testid="core-toggle-cua"]').attributes('aria-label')).toBe(
      'Switch on Computer Use',
    )
  })

  it('switches a capability and shows a failure', async () => {
    setMock.mockResolvedValueOnce({
      id: 'apps',
      name: 'Apps',
      description: 'Send apps to the phone.',
      enabled: false,
    })
    const wrapper = mount(CoreCapabilitiesSection)
    await flushPromises()

    await wrapper.get('[data-testid="core-toggle-apps"]').trigger('click')
    await flushPromises()
    expect(setMock).toHaveBeenCalledWith('apps', false)
    expect(wrapper.get('[data-testid="core-toggle-apps"]').attributes('aria-label')).toBe(
      'Switch on Apps',
    )

    setMock.mockRejectedValueOnce(new Error('nope'))
    await wrapper.get('[data-testid="core-toggle-cua"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('Failed to update Computer Use')
  })

  it('reloads for another organization and shows load failures', async () => {
    const wrapper = mount(CoreCapabilitiesSection)
    await flushPromises()
    listMock.mockRejectedValueOnce(new Error('Admin role required'))
    auth.activeOrganizationId = 'org-2'
    await flushPromises()

    expect(listMock).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('Admin role required')
  })
})
