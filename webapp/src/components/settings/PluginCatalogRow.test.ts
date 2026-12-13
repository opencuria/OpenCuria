import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildPluginMcpServer } from '@opencuria/chat-core/plugins.fixtures'

import { makePlugin } from './PluginEditorDialog.fixtures'
import PluginCatalogRow from './PluginCatalogRow.vue'

describe('PluginCatalogRow', () => {
  it('shows name, note, description and contents and opens the plugin', async () => {
    const plugin = makePlugin({ mcp_servers: [buildPluginMcpServer(), buildPluginMcpServer()] })
    const wrapper = mount(PluginCatalogRow, { props: { plugin, note: 'Not released' } })
    const row = wrapper.get('[data-testid="plugin-open-plugin-1"]')
    expect(row.text()).toContain('Playwright')
    expect(row.text()).toContain('Not released')
    expect(row.text()).toContain('Browser automation')
    expect(row.text()).toContain('1 skill · 2 MCP servers')
    await row.trigger('click')
    expect(wrapper.emitted('open')).toEqual([[plugin]])
  })

  it('says Empty for a plugin without contents', () => {
    const wrapper = mount(PluginCatalogRow, {
      props: { plugin: makePlugin({ skills: [], description: '' }), note: '' },
    })
    expect(wrapper.text()).toContain('Empty')
    expect(wrapper.find('.text-muted-foreground.block').exists()).toBe(false)
  })
})
