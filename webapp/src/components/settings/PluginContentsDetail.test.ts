import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Plugin } from '@opencuria/chat-core/plugins'
import { buildPluginMcpServer } from '@opencuria/chat-core/plugins.fixtures'

import { makePlugin, secretRequirement } from './PluginEditorDialog.fixtures'
import PluginContentsDetail from './PluginContentsDetail.vue'

function mountDetail(overrides: Partial<Plugin> = {}) {
  return mount(PluginContentsDetail, {
    props: { plugin: makePlugin(overrides) },
    global: {
      stubs: { CopyButton: { name: 'CopyButton', props: ['text'], template: '<button />' } },
    },
  })
}

describe('PluginContentsDetail', () => {
  it('lists skills by position and shows their instructions on demand', async () => {
    const skill = (id: string, name: string, position: number) => ({
      id,
      name,
      slug: id,
      description: `${name} help`,
      body: `${name} body`,
      position,
    })
    const wrapper = mountDetail({ skills: [skill('b', 'Second', 1), skill('a', 'First', 0)] })
    const triggers = wrapper.findAll('[data-slot="collapsible-trigger"]')
    expect(triggers.map((trigger) => trigger.text())).toEqual([
      'FirstFirst help',
      'SecondSecond help',
    ])
    expect(wrapper.text()).not.toContain('First body')
    await triggers[0]?.trigger('click')
    expect(wrapper.text()).toContain('First body')
    await triggers[0]?.trigger('click')
    expect(wrapper.text()).not.toContain('First body')
  })

  it('shows each MCP server with transport, endpoint, auth and variables', () => {
    const wrapper = mountDetail({
      skills: [],
      mcp_servers: [
        buildPluginMcpServer({
          id: 'm1',
          name: 'GitHub',
          transport: 'streamable_http',
          url: 'https://mcp.example.com',
          auth_type: 'oauth',
          headers: { 'X-Team': 'core' },
        }),
      ],
    })
    expect(wrapper.text()).toContain('GitHub')
    expect(wrapper.text()).toContain('OAuth')
    expect(wrapper.getComponent({ name: 'CopyButton' }).props('text')).toBe(
      'https://mcp.example.com',
    )
    expect(wrapper.text()).toContain('X-Team')
  })

  it('offers to add the credentials each workspace provides', async () => {
    const fixed = secretRequirement('token', 'svc-fixed', 'c1', 'Team key')
    const open = {
      ...secretRequirement('api', 'svc-open', null),
      required: false,
      description: 'For search',
    }
    const wrapper = mountDetail({ credential_requirements: [fixed, open] })
    expect(wrapper.get('[data-testid="plugin-credential-source-token"]').text()).toBe(
      'Uses “Team key”',
    )
    expect(wrapper.get('[data-testid="plugin-credential-source-api"]').text()).toBe(
      'Each workspace adds its own · For search',
    )
    expect(wrapper.text()).toContain('· optional')
    expect(wrapper.find('[data-testid="plugin-add-credential-svc-fixed"]').exists()).toBe(false)
    await wrapper.get('[data-testid="plugin-add-credential-svc-open"]').trigger('click')
    expect(wrapper.emitted('add-credential')).toEqual([['svc-open']])
  })

  it('says when the plugin is empty and how to fill it', () => {
    const empty = mountDetail({ skills: [], mcp_servers: [], credential_requirements: [] })
    expect(empty.text()).toBe('This plugin is empty. Edit it to add skills or MCP servers.')
    const readOnly = mountDetail({
      skills: [],
      mcp_servers: [],
      credential_requirements: [],
      editable: false,
    })
    expect(readOnly.text()).toBe('This plugin is empty.')
  })
})
