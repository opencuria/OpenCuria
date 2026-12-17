import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  server,
  secretRequirement,
  makePlugin,
  mountEditor,
  save,
  created,
  updated,
  mcp,
  addCommandServer,
  addVariable,
  selectTab,
  resetEditorMocks,
} from './PluginEditorDialog.fixtures'
import { authMock, pluginStoreMock } from './PluginEditorDialog.stores.fixtures'
import { buildMcpToolPolicy } from '@opencuria/chat-core/plugins.fixtures'
import { nth, present } from '@/components/queries.fixtures'
import type { RegistryImport } from '@opencuria/chat-core/plugins'
import { flushPromises } from '@vue/test-utils'

vi.mock(
  'vue-sonner',
  async () => (await import('@/components/chat/composerModules.fixtures')).sonnerModule,
)
vi.mock('@/stores/plugins', () => import('./PluginEditorDialog.stores.fixtures'))
vi.mock('@/stores/auth', () => import('./PluginEditorDialog.stores.fixtures'))
vi.mock('@/stores/credentials', () => import('./PluginEditorDialog.stores.fixtures'))

beforeEach(resetEditorMocks)

const registryEntry: RegistryImport = {
  name: 'Linear',
  description: 'Issues and projects.',
  registry_name: 'app.linear/linear',
  registry_version: '1.0.2',
  website_url: 'https://linear.app',
  repository_url: '',
  icon: 'c'.repeat(64),
  icon_url: null,
  mcp_config: {
    mcpServers: { linear: { type: 'http', url: 'https://mcp.linear.app/mcp' } },
  },
  settings: [],
  auth: 'oauth',
  oauth_service_id: null,
}
const RegistryStub = {
  name: 'PluginRegistryImport',
  emits: ['imported', 'cancel'],
  template: '<div data-testid="registry-stub" />',
}

describe('PluginEditorDialog', () => {
  it('fills a new plugin from the MCP Registry and flags it as not reviewed', async () => {
    const wrapper = mountEditor(null, { PluginRegistryImport: RegistryStub })
    await wrapper.get('[data-testid="plugin-import-registry"]').trigger('click')
    wrapper.getComponent(RegistryStub).vm.$emit('imported', registryEntry)
    await flushPromises()

    expect(wrapper.find('[data-testid="registry-stub"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="plugin-registry-notice"]').text()).toContain(
      'not reviewed by OpenCuria',
    )
    expect(wrapper.get('[data-testid="plugin-registry-notice"]').text()).toContain(
      'signs in with OAuth',
    )
    await save(wrapper)
    expect(created()).toMatchObject({
      name: 'Linear',
      description: 'Issues and projects.',
      icon: 'c'.repeat(64),
      registry_name: 'app.linear/linear',
      registry_version: '1.0.2',
      website_url: 'https://linear.app',
      mcp_servers: [{ transport: 'streamable_http', url: 'https://mcp.linear.app/mcp' }],
    })
  })

  it('switches between the registry search and pasting', async () => {
    const wrapper = mountEditor(null, { PluginRegistryImport: RegistryStub })
    await wrapper.get('[data-testid="plugin-import-registry"]').trigger('click')
    await wrapper.get('[data-testid="plugin-import-mcp"]').trigger('click')
    expect(wrapper.find('[data-testid="registry-stub"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="plugin-import-panel"]').exists()).toBe(true)
    await wrapper.get('[data-testid="plugin-import-registry"]').trigger('click')
    expect(wrapper.find('[data-testid="plugin-import-panel"]').exists()).toBe(false)
    wrapper.getComponent(RegistryStub).vm.$emit('cancel')
    await flushPromises()
    expect(wrapper.find('[data-testid="registry-stub"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="plugin-registry-notice"]').exists()).toBe(false)
  })

  it('keeps edits local until Save and discards cancelled drafts', async () => {
    vi.useFakeTimers()
    const wrapper = mountEditor(makePlugin())
    try {
      await wrapper.get('[data-testid="plugin-name"]').setValue('Draft name')
      await vi.advanceTimersByTimeAsync(1000)
      expect(pluginStoreMock.updatePlugin).not.toHaveBeenCalled()
      await present(wrapper.findAll('button').find((button) => button.text() === 'Cancel')).trigger(
        'click',
      )
      expect(wrapper.emitted('update:open')).toEqual([[false]])
      wrapper.unmount()
      expect(pluginStoreMock.updatePlugin).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('shows the backend failure and retains the edit for another Save attempt', async () => {
    pluginStoreMock.updatePlugin.mockImplementationOnce(() => {
      pluginStoreMock.lastError = 'A plugin with this name already exists.'
      return Promise.resolve(null)
    })
    const wrapper = mountEditor(makePlugin())
    await wrapper.get('[data-testid="plugin-name"]').setValue('Updated plugin')
    await save(wrapper)
    expect(wrapper.get('[data-testid="plugin-editor-error"]').text()).toBe(
      'A plugin with this name already exists.',
    )
    expect(wrapper.emitted('update:open')).toBeUndefined()
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect((wrapper.get('[data-testid="plugin-name"]').element as HTMLInputElement).value).toBe(
      'Updated plugin',
    )

    await save(wrapper)
    expect(pluginStoreMock.updatePlugin).toHaveBeenCalledTimes(2)
    expect(nth(pluginStoreMock.updatePlugin.mock.calls, 1)[1]).toMatchObject({
      name: 'Updated plugin',
    })
    expect(wrapper.emitted('update:open')).toEqual([[false]])
    expect(wrapper.emitted('saved')).toHaveLength(1)
  })

  it('stores secret variables as credential placeholders and sends their values as credentials', async () => {
    const wrapper = mountEditor(null)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Acme')
    await addCommandServer(wrapper, 'Acme', 'npx -y @acme/mcp')
    const server = mcp(wrapper)

    await addVariable(wrapper, 'API_TOKEN')
    // Names like API_TOKEN become secrets by default.
    expect(server.find('[aria-label="Variable 1 value"]').exists()).toBe(false)
    const secretValue = server.get('[aria-label="Variable 1 secret value"]')
    expect(secretValue.attributes('type')).toBe('password')
    expect(secretValue.attributes('placeholder')).toBe('Value')
    await secretValue.setValue('sk-live-123')

    await addVariable(wrapper, 'LOG_LEVEL')
    expect(server.find('[aria-label="Variable 2 secret value"]').exists()).toBe(false)
    const plainValue = server.get('[aria-label="Variable 2 value"]')
    expect(plainValue.attributes('type')).not.toBe('password')
    await plainValue.setValue('debug')

    await addVariable(wrapper, 'WORKSPACE_ID')
    await server.get('[aria-label="Variable 3 value"]').setValue('ws-9')
    const toggles = server.findAll('button[aria-pressed]')
    expect(toggles.map((toggle) => toggle.attributes('aria-pressed'))).toEqual([
      'true',
      'false',
      'false',
    ])
    // Making a plain variable secret keeps the typed value as the secret.
    await nth(toggles, 2).trigger('click')
    expect(server.get('[aria-label="WORKSPACE_ID is secret"]').attributes('aria-pressed')).toBe(
      'true',
    )
    expect(
      (server.get('[aria-label="Variable 3 secret value"]').element as HTMLInputElement).value,
    ).toBe('ws-9')

    await save(wrapper)
    const payload = created()
    expect(payload.mcp_servers?.[0]?.env).toEqual({
      API_TOKEN: '{{credential.api_token}}',
      LOG_LEVEL: 'debug',
      WORKSPACE_ID: '{{credential.workspace_id}}',
    })
    // Each secret becomes a new credential service of the plugin with its value.
    expect(payload.credential_requirements).toEqual([
      {
        key: 'api_token',
        required: true,
        new_service: { name: 'API_TOKEN (Acme)', env_var_name: 'API_TOKEN' },
        credential_id: null,
        value: 'sk-live-123',
      },
      {
        key: 'workspace_id',
        required: true,
        new_service: { name: 'WORKSPACE_ID (Acme)', env_var_name: 'WORKSPACE_ID' },
        credential_id: null,
        value: 'ws-9',
      },
    ])
    // Secret values never end up in the server configuration.
    expect(JSON.stringify(payload.mcp_servers)).not.toContain('sk-live-123')
    expect(JSON.stringify(payload.mcp_servers)).not.toContain('ws-9')
  })

  it('keeps a saved secret left empty, replaces a typed one and drops removed ones', async () => {
    const wrapper = mountEditor(
      makePlugin({
        mcp_servers: [
          server({
            env: {
              LOG_LEVEL: 'debug',
              API_TOKEN: '{{credential.api_token}}',
              OTHER_KEY: '{{credential.other_key}}',
              OLD_KEY: '{{credential.old_key}}',
              TEAM_TOKEN: '{{credential.team_token}}',
            },
          }),
        ],
        credential_requirements: [
          secretRequirement('api_token', 'svc-api', 'cred-api', 'Playwright: API_TOKEN'),
          secretRequirement('other_key', 'svc-other', 'cred-other', 'Playwright: OTHER_KEY'),
          secretRequirement('old_key', 'svc-old', 'cred-old', 'Playwright: OLD_KEY'),
          secretRequirement('team_token', 'svc-team', null),
        ],
      }),
    )
    // Requirements of secret variables belong to the variables, not to "More credentials".
    expect(wrapper.find('[data-testid="plugin-requirement-0"]').exists()).toBe(false)
    await wrapper.get('[data-testid="plugin-mcp-0"] button[aria-expanded="false"]').trigger('click')
    const row = mcp(wrapper)
    // Saved secrets never come back; the placeholder names their credential.
    const savedValue = row.get('[aria-label="Variable 2 secret value"]')
    expect((savedValue.element as HTMLInputElement).value).toBe('')
    expect(savedValue.attributes('type')).toBe('password')
    expect(savedValue.attributes('placeholder')).toBe('Saved · Playwright: API_TOKEN')
    // A secret without a credential of the plugin is left to each workspace.
    expect(row.find('[aria-label="Variable 5 secret value"]').exists()).toBe(false)
    expect(row.get('[data-testid="plugin-variable-source-4"]').text()).toBe(
      'Each workspace adds its own',
    )

    // Renaming a saved secret keeps its credential.
    await row.get('[aria-label="Variable 2 name"]').setValue('ACME_TOKEN')
    await row.get('[aria-label="Variable 3 secret value"]').setValue('rotated')
    await row.get('[aria-label="Remove OLD_KEY"]').trigger('click')
    await save(wrapper)

    expect(nth(pluginStoreMock.updatePlugin.mock.calls, 0)[0]).toBe('plugin-1')
    const payload = updated()
    expect(payload.mcp_servers?.[0]).toMatchObject({
      id: 'm-1',
      command: 'npx',
      args: ['-y', '@acme/mcp'],
    })
    expect(payload.mcp_servers?.[0]?.env).toEqual({
      LOG_LEVEL: 'debug',
      ACME_TOKEN: '{{credential.api_token}}',
      OTHER_KEY: '{{credential.other_key}}',
      TEAM_TOKEN: '{{credential.team_token}}',
    })
    expect(payload.credential_requirements).toEqual([
      // Left empty: no value, the saved credential stays.
      { key: 'api_token', required: true, service_id: 'svc-api', credential_id: 'cred-api' },
      {
        key: 'other_key',
        required: true,
        service_id: 'svc-other',
        credential_id: 'cred-other',
        value: 'rotated',
      },
      { key: 'team_token', required: true, service_id: 'svc-team', credential_id: null },
    ])
  })

  it('asks for the value of a new secret before saving', async () => {
    const wrapper = mountEditor(null)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Acme')
    await addCommandServer(wrapper, 'Acme', 'npx -y @acme/mcp')
    await wrapper.get('[data-testid="plugin-mcp-add-variable-0"]').trigger('click')
    await mcp(wrapper).get('[aria-label="Variable 1 name"]').setValue('API_TOKEN')
    await save(wrapper)
    expect(pluginStoreMock.createPlugin).not.toHaveBeenCalled()
    expect(mcp(wrapper).text()).toContain('Enter the secret value of "API_TOKEN".')
  })

  it('lets admins share a new plugin with the organization', async () => {
    authMock.isAdmin = true
    const wrapper = mountEditor(null)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Team tools')
    expect(wrapper.get('[data-testid="plugin-scope-personal"]').attributes('data-state')).toBe(
      'active',
    )
    await selectTab(wrapper, 'plugin-scope-organization')
    await save(wrapper)
    expect(created()).toMatchObject({ name: 'Team tools', scope: 'organization' })
  })

  it('never offers members the organization scope', async () => {
    const wrapper = mountEditor(null)
    expect(wrapper.text()).not.toContain('Who can use it')
    expect(wrapper.find('[data-testid="plugin-scope-organization"]').exists()).toBe(false)
    await wrapper.get('[data-testid="plugin-name"]').setValue('My tools')
    await save(wrapper)
    expect(created().scope).toBe('personal')
  })

  it('does not offer to move an existing plugin to another scope', async () => {
    authMock.isAdmin = true
    const wrapper = mountEditor(makePlugin())
    expect(wrapper.find('[data-testid="plugin-scope-organization"]').exists()).toBe(false)
    await save(wrapper)
    expect(updated()).not.toHaveProperty('scope')
  })

  it('round-trips an existing plugin and keeps ids and settings it does not edit', async () => {
    const wrapper = mountEditor(
      makePlugin({
        mcp_servers: [
          server({
            cwd: '/opt/acme',
            resources: { desktop: { activation: 'first_tool' } },
            tool_policy: buildMcpToolPolicy({ exposed_tools: ['browse'] }),
          }),
        ],
      }),
    )
    // Nothing is expanded for an existing plugin; requirements open Advanced.
    expect(wrapper.find('[id^="skill-name-"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="plugin-requirement-0"]').exists()).toBe(true)
    await save(wrapper)

    expect(updated()).toMatchObject({
      name: 'Playwright',
      description: 'Browser automation',
      skills: [
        { id: 's-1', name: 'Basics', description: 'Browser basics.', body: 'Use it.', position: 0 },
      ],
      mcp_servers: [
        {
          id: 'm-1',
          cwd: '/opt/acme',
          resources: { desktop: { activation: 'first_tool' } },
          tool_policy: { exposed_tools: ['browse'] },
        },
      ],
      credential_requirements: [
        {
          key: 'api_key',
          description: '',
          required: true,
          service_id: 'svc-1',
          credential_id: null,
        },
      ],
    })
  })
})
