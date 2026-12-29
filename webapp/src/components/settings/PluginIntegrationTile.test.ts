import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import PluginIntegrationTile from './PluginIntegrationTile.vue'
import type { Plugin } from '@opencuria/chat-core/plugins'

const plugin = {
  id: 'notion',
  name: 'Notion',
  description: 'Search and update your workspace.',
  icon_url: null,
} as Plugin

describe('PluginIntegrationTile', () => {
  it('shows the integration and opens it', async () => {
    const wrapper = mount(PluginIntegrationTile, { props: { plugin, note: 'Not released' } })

    expect(wrapper.text()).toBe('NNotionNot releasedSearch and update your workspace.')
    await wrapper.trigger('click')
    expect(wrapper.emitted('open')).toEqual([[plugin]])
  })

  it('leaves out an empty note and description', () => {
    const wrapper = mount(PluginIntegrationTile, {
      props: { plugin: { ...plugin, description: '' }, note: '' },
    })
    expect(wrapper.text()).toBe('NNotion')
  })
})
