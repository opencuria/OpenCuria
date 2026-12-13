import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import {
  emptyMcpForm,
  emptyRequirementForm,
  emptyVariableRow,
  type PluginMcpForm,
  type PluginRequirementForm,
} from '@opencuria/chat-core/pluginForms'

import { selectStubs } from '@/components/ui/stubs.fixtures'
import { service } from './PluginEditorDialog.fixtures'
import PluginMcpServerEditor from './PluginMcpServerEditor.vue'
import PluginVariableRow from './PluginVariableRow.vue'

const TabsStub = {
  name: 'Tabs',
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div><slot /></div>',
}
const OAUTH = service({
  id: 'svc-oauth',
  name: 'Linear',
  credential_type: 'mcp_oauth',
  oauth_server_url: 'https://mcp.linear.app/sse',
})
const OAUTH_REQUIREMENT: PluginRequirementForm = {
  ...emptyRequirementForm(),
  reqKey: 'linear',
  serviceId: 'svc-oauth',
  credentialType: 'mcp_oauth',
}

function mountEditor(
  server: Partial<PluginMcpForm> = {},
  requirements: PluginRequirementForm[] = [],
  errors: string[] = [],
) {
  const wrapper = mount(PluginMcpServerEditor, {
    props: {
      index: 0,
      errors,
      requirements,
      services: [OAUTH],
      credentials: [],
      open: true,
      modelValue: { ...emptyMcpForm(), uid: 'm1', ...server },
      'onUpdate:modelValue': (value: PluginMcpForm) => wrapper.setProps({ modelValue: value }),
    },
    global: {
      stubs: {
        ...selectStubs,
        Tabs: TabsStub,
        TabsList: { template: '<div><slot /></div>' },
        TabsTrigger: { template: '<button type="button"><slot /></button>' },
      },
    },
  })
  return wrapper
}

function server(wrapper: ReturnType<typeof mountEditor>): PluginMcpForm {
  return wrapper.props('modelValue')
}

describe('PluginMcpServerEditor', () => {
  it('runs a command with environment variables', async () => {
    const wrapper = mountEditor()
    expect(wrapper.text()).toContain('New MCP server')
    await wrapper.get('#mcp-name-m1').setValue('GitHub')
    await wrapper.get('[data-testid="plugin-mcp-command-0"]').setValue('npx -y github-mcp')
    expect(wrapper.text()).toContain('None. Mark API keys as secret')
    await wrapper.get('[data-testid="plugin-mcp-add-variable-0"]').trigger('click')
    expect(server(wrapper)).toMatchObject({ name: 'GitHub', commandLine: 'npx -y github-mcp' })
    expect(wrapper.getComponent(PluginVariableRow).props('label')).toBe('Variable')
  })

  it('switches to a URL server, which drops the command and its variables', async () => {
    const envRequirement = { ...emptyRequirementForm(), reqKey: 'token', serviceId: 'svc-env' }
    const wrapper = mountEditor(
      { commandLine: 'npx x', variables: [emptyVariableRow('LOG', 'debug')] },
      [envRequirement],
    )
    wrapper.getComponent(TabsStub).vm.$emit('update:modelValue', 'url')
    await wrapper.vm.$nextTick()
    expect(server(wrapper)).toMatchObject({ kind: 'url', commandLine: '', variables: [] })
    await wrapper.get('[data-testid="plugin-mcp-url-0"]').setValue('https://mcp.example.com')
    wrapper.getComponent(selectStubs.Select).vm.$emit('update:modelValue', 'sse')
    await wrapper.vm.$nextTick()
    expect(server(wrapper)).toMatchObject({ url: 'https://mcp.example.com', transport: 'sse' })
    expect(wrapper.text()).toContain('Add an Authorization header')
    expect(wrapper.text()).not.toContain('Sign-in')
  })

  it('signs in with OAuth through a required OAuth credential and its endpoint', async () => {
    const wrapper = mountEditor({ kind: 'url', url: 'https://old.example.com' }, [
      OAUTH_REQUIREMENT,
    ])
    const auth = wrapper.findAllComponents(selectStubs.Select)[1]
    auth?.vm.$emit('update:modelValue', 'oauth')
    await wrapper.vm.$nextTick()
    expect(server(wrapper).authType).toBe('oauth')
    expect(wrapper.get('[data-testid="plugin-mcp-url-0"]').attributes('disabled')).toBeDefined()
    const requirement = wrapper.findAllComponents(selectStubs.Select)[2]
    expect(requirement?.findAll('.option').map((option) => option.text())).toEqual(['linear'])
    requirement?.vm.$emit('update:modelValue', 'linear')
    await wrapper.vm.$nextTick()
    expect(server(wrapper)).toMatchObject({
      oauthRequirementKey: 'linear',
      url: 'https://mcp.linear.app/sse',
    })
    wrapper.findAllComponents(selectStubs.Select)[1]?.vm.$emit('update:modelValue', 'none')
    await wrapper.vm.$nextTick()
    expect(server(wrapper)).toMatchObject({ authType: 'none', oauthRequirementKey: '' })
  })

  it('edits and removes variables and shows errors', async () => {
    const variable = emptyVariableRow('LOG', 'debug')
    const wrapper = mountEditor({ variables: [variable] }, [], ['Command required'])
    wrapper
      .getComponent(PluginVariableRow)
      .vm.$emit('update:modelValue', { ...variable, value: 'info' })
    await wrapper.vm.$nextTick()
    expect(server(wrapper).variables[0]?.value).toBe('info')
    wrapper.getComponent(PluginVariableRow).vm.$emit('remove')
    await wrapper.vm.$nextTick()
    expect(server(wrapper).variables).toEqual([])
    expect(wrapper.text()).toContain('Command required')
    await wrapper.get('[data-testid="plugin-remove-mcp-0"]').trigger('click')
    expect(wrapper.emitted('remove')).toHaveLength(1)
  })
})
