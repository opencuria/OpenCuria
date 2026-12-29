import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import PluginRegistryImport from './PluginRegistryImport.vue'
import * as pluginsApi from '@/services/plugins.api'
import type { RegistryImport, RegistryServer } from '@opencuria/chat-core/plugins'

vi.mock('@/services/plugins.api', () => ({
  searchRegistry: vi.fn(),
  importFromRegistry: vi.fn(),
}))
const searchMock = vi.mocked(pluginsApi.searchRegistry)
const importMock = vi.mocked(pluginsApi.importFromRegistry)

const linear: RegistryServer = {
  name: 'app.linear/linear',
  version: '1.0.2',
  title: 'Linear',
  description: 'Issues and projects.',
  website_url: 'https://linear.app',
  repository_url: '',
  remote: true,
  integration_id: 'p-linear',
}
const acme: RegistryServer = {
  ...linear,
  name: 'app.acme/acme',
  title: 'Acme',
  description: '',
  integration_id: null,
}
const imported = { name: 'Linear', registry_name: 'app.linear/linear' } as RegistryImport

async function typeQuery(wrapper: ReturnType<typeof mount>, text: string): Promise<void> {
  await wrapper.get('[data-testid="plugin-registry-search"]').setValue(text)
  await vi.advanceTimersByTimeAsync(300)
  await flushPromises()
}

describe('PluginRegistryImport', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('searches after a pause and fills the editor with the chosen entry', async () => {
    searchMock.mockResolvedValue([linear, acme])
    importMock.mockResolvedValue(imported)
    const wrapper = mount(PluginRegistryImport)

    await typeQuery(wrapper, 'a')
    expect(searchMock).not.toHaveBeenCalled()
    await typeQuery(wrapper, ' linear ')
    expect(searchMock).toHaveBeenCalledWith('linear', expect.any(AbortSignal))
    const row = wrapper.get('[data-testid="plugin-registry-result-app.linear/linear"]')
    expect(row.text()).toContain('Integration')
    expect(row.text()).toContain('app.linear/linear · 1.0.2')
    expect(
      wrapper.get('[data-testid="plugin-registry-result-app.acme/acme"]').text(),
    ).not.toContain('Integration')

    await wrapper.get('[data-testid="plugin-registry-use-app.linear/linear"]').trigger('click')
    await flushPromises()
    expect(importMock).toHaveBeenCalledWith('app.linear/linear', '1.0.2')
    expect(wrapper.emitted('imported')).toEqual([[imported]])
  })

  it('says when nothing matches and when the registry fails', async () => {
    searchMock.mockResolvedValueOnce([])
    const wrapper = mount(PluginRegistryImport)
    await typeQuery(wrapper, 'nothing')
    expect(wrapper.text()).toContain('No servers found.')

    searchMock.mockRejectedValueOnce(new Error('The MCP Registry is unreachable'))
    await typeQuery(wrapper, 'other')
    expect(wrapper.get('[role="alert"]').text()).toBe('The MCP Registry is unreachable')

    searchMock.mockResolvedValueOnce([acme])
    importMock.mockRejectedValueOnce('boom')
    await typeQuery(wrapper, 'acme')
    await wrapper.get('[data-testid="plugin-registry-use-app.acme/acme"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('Acme could not be imported.')
    expect(wrapper.emitted('imported')).toBeUndefined()

    await typeQuery(wrapper, '')
    expect(wrapper.text()).not.toContain('No servers found.')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Cancel')
      ?.trigger('click')
    expect(wrapper.emitted('cancel')).toHaveLength(1)
    wrapper.unmount()
  })
})
