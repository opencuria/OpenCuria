import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, type VueWrapper } from '@vue/test-utils'

import { Select, SelectItem } from '@/components/ui/select'
import type { PluginRequirementForm } from '@opencuria/chat-core/pluginForms'
import PluginRequirementEditor from './PluginRequirementEditor.vue'
import {
  credential,
  makePlugin,
  mountEditor,
  save,
  created,
  updated,
  mcp,
  addCommandServer,
  choose,
  addRequirement,
  offeredCredentials,
  chooseSource,
  addVariable,
  selectTab,
  menuStubs,
  resetEditorMocks,
} from './PluginEditorDialog.fixtures'
import {
  authMock,
  credentialStoreMock,
  pluginStoreMock,
} from './PluginEditorDialog.stores.fixtures'
import { present } from '@/components/queries.fixtures'

vi.mock(
  'vue-sonner',
  async () => (await import('@/components/chat/composerModules.fixtures')).sonnerModule,
)
vi.mock('@/stores/plugins', () => import('./PluginEditorDialog.stores.fixtures'))
vi.mock('@/stores/auth', () => import('./PluginEditorDialog.stores.fixtures'))
vi.mock('@/stores/credentials', () => import('./PluginEditorDialog.stores.fixtures'))

beforeEach(resetEditorMocks)

describe('PluginEditorDialog credentials', () => {
  /** The requirement the dialog hands to its first requirement editor. */
  function firstRequirement(wrapper: VueWrapper): PluginRequirementForm {
    return wrapper.findComponent(PluginRequirementEditor).props('modelValue')
  }

  it('links a secret variable to an existing credential and sends its service', async () => {
    credentialStoreMock.credentials = [
      credential({
        id: 'cred-gh',
        name: 'Work GitHub',
        service_id: 'svc-gh',
        service_name: 'GitHub',
      }),
      credential({
        id: 'cred-ssh',
        name: 'Deploy key',
        service_id: 'svc-ssh',
        service_name: 'SSH',
        credential_type: 'ssh_key',
      }),
      credential({
        id: 'cred-notion',
        name: 'Notion sign-in',
        service_id: 'oauth-service',
        service_name: 'Notion OAuth',
        credential_type: 'mcp_oauth',
      }),
    ]
    const wrapper = mountEditor(null, menuStubs)
    expect(credentialStoreMock.fetchCredentials).toHaveBeenCalled()
    await wrapper.get('[data-testid="plugin-name"]').setValue('GitHub tools')
    await addCommandServer(wrapper, 'GitHub', 'npx -y @modelcontextprotocol/server-github')
    await addVariable(wrapper, 'GITHUB_TOKEN')
    expect(
      mcp(wrapper).get('[data-testid="plugin-variable-menu-0"]').attributes('aria-label'),
    ).toBe('Where GITHUB_TOKEN comes from')
    // Only credentials that hold a value can fill a variable.
    expect(offeredCredentials(wrapper, 0)).toEqual(['Work GitHub'])

    await chooseSource(wrapper, 0, 'Work GitHub')
    const row = mcp(wrapper)
    expect(row.find('[aria-label="Variable 1 secret value"]').exists()).toBe(false)
    expect(row.get('[data-testid="plugin-variable-source-0"]').text()).toBe('Work GitHub')
    await save(wrapper)

    const payload = created()
    expect(payload.mcp_servers?.[0]?.env).toEqual({
      GITHUB_TOKEN: '{{credential.github_token}}',
    })
    // The plugin uses the credential as it is: no value, no new service.
    expect(payload.credential_requirements).toEqual([
      { key: 'github_token', required: true, service_id: 'svc-gh', credential_id: 'cred-gh' },
    ])
  })

  it('leaves a secret variable to each workspace without sending a value', async () => {
    credentialStoreMock.credentials = [credential({ id: 'cred-gh', name: 'Work GitHub' })]
    const wrapper = mountEditor(null, menuStubs)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Acme')
    await addCommandServer(wrapper, 'Acme', 'npx -y @acme/mcp')
    await addVariable(wrapper, 'API_TOKEN')
    await mcp(wrapper).get('[aria-label="Variable 1 secret value"]').setValue('typed-first')

    await chooseSource(wrapper, 0, 'Each workspace adds its own')
    expect(mcp(wrapper).find('[aria-label="Variable 1 secret value"]').exists()).toBe(false)
    expect(mcp(wrapper).get('[data-testid="plugin-variable-source-0"]').text()).toBe(
      'Each workspace adds its own',
    )
    await save(wrapper)

    const payload = created()
    expect(payload.mcp_servers?.[0]?.env).toEqual({ API_TOKEN: '{{credential.api_token}}' })
    expect(payload.credential_requirements).toEqual([
      {
        key: 'api_token',
        required: true,
        new_service: { name: 'API_TOKEN (Acme)', env_var_name: 'API_TOKEN' },
        credential_id: null,
      },
    ])
    expect(JSON.stringify(payload)).not.toContain('typed-first')
  })

  it('offers organization plugins only organization credentials', async () => {
    authMock.isAdmin = true
    credentialStoreMock.credentials = [
      credential({ id: 'mine', name: 'My GitHub', scope: 'personal' }),
      credential({ id: 'team', name: 'Team GitHub', scope: 'organization' }),
    ]
    const wrapper = mountEditor(null, menuStubs)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Team tools')
    await addCommandServer(wrapper, 'GitHub', 'npx -y @modelcontextprotocol/server-github')
    await addVariable(wrapper, 'GITHUB_TOKEN')
    expect(offeredCredentials(wrapper, 0)).toEqual(['My GitHub', 'Team GitHub'])

    await selectTab(wrapper, 'plugin-scope-organization')
    expect(offeredCredentials(wrapper, 0)).toEqual(['Team GitHub'])
  })

  it('drops a personal credential when a new plugin is shared with the organization', async () => {
    authMock.isAdmin = true
    credentialStoreMock.credentials = [
      credential({ id: 'mine', name: 'My GitHub', scope: 'personal' }),
      credential({ id: 'team', name: 'Team GitHub', scope: 'organization' }),
    ]
    const wrapper = mountEditor(null, menuStubs)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Team tools')
    await addCommandServer(wrapper, 'GitHub', 'npx -y @modelcontextprotocol/server-github')
    await addVariable(wrapper, 'GITHUB_TOKEN')
    await chooseSource(wrapper, 0, 'My GitHub')
    expect(mcp(wrapper).get('[data-testid="plugin-variable-source-0"]').text()).toBe('My GitHub')

    await selectTab(wrapper, 'plugin-scope-organization')
    // The secret asks for a value again instead of failing on save.
    expect(mcp(wrapper).find('[data-testid="plugin-variable-source-0"]').exists()).toBe(false)
    expect(mcp(wrapper).find('[aria-label="Variable 1 secret value"]').exists()).toBe(true)
  })

  it('lets a further credential always use one credential of its service', async () => {
    credentialStoreMock.credentials = [
      credential({ id: 'cred-pw', name: 'Work Playwright' }),
      credential({
        id: 'cred-gh',
        name: 'Work GitHub',
        service_id: 'svc-gh',
        service_name: 'GitHub',
      }),
    ]
    const wrapper = mountEditor(makePlugin())
    await flushPromises()
    const select = present(
      wrapper
        .findAllComponents(Select)
        .find((entry) => entry.find('[data-testid="plugin-requirement-credential-0"]').exists()),
    )
    expect(select.props('modelValue')).not.toBe('cred-pw')
    // Only credentials of the requirement's service are offered.
    expect(select.findAllComponents(SelectItem).map((item) => item.text())).toEqual([
      'Each workspace adds its own',
      'Always use “Work Playwright”',
    ])

    await choose(wrapper, 'plugin-requirement-credential-0', 'cred-pw')
    await save(wrapper)
    expect(updated().credential_requirements).toEqual([
      {
        key: 'api_key',
        description: '',
        required: true,
        service_id: 'svc-1',
        credential_id: 'cred-pw',
      },
    ])
  })

  it('signs in to a URL server with a per-user OAuth credential', async () => {
    const wrapper = mountEditor(null)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Notion')
    await wrapper.get('[data-testid="plugin-add-mcp"]').trigger('click')
    await mcp(wrapper).get('[id^="mcp-name-"]').setValue('Notion')
    await selectTab(wrapper, 'plugin-mcp-kind-url-0')
    // Sign-in needs an OAuth credential first.
    expect(wrapper.find('[data-testid="plugin-mcp-auth-0"]').exists()).toBe(false)

    await addRequirement(wrapper)
    await choose(wrapper, 'plugin-requirement-service-0', 'oauth-service')
    expect(firstRequirement(wrapper)).toMatchObject({
      serviceId: 'oauth-service',
      credentialType: 'mcp_oauth',
      reqKey: 'notion_oauth',
    })

    await choose(wrapper, 'plugin-mcp-auth-0', 'oauth')
    await choose(wrapper, 'plugin-mcp-oauth-requirement-0', 'notion_oauth')
    const url = wrapper.get('[data-testid="plugin-mcp-url-0"]')
    expect((url.element as HTMLInputElement).value).toBe('https://mcp.notion.com/mcp')
    expect(url.attributes('disabled')).toBeDefined()

    await save(wrapper)
    expect(created()).toMatchObject({
      mcp_servers: [
        {
          name: 'Notion',
          transport: 'streamable_http',
          url: 'https://mcp.notion.com/mcp',
          auth_type: 'oauth',
          oauth_requirement_key: 'notion_oauth',
        },
      ],
      credential_requirements: [
        { key: 'notion_oauth', required: true, service_id: 'oauth-service' },
      ],
    })
  })

  it('keeps a typed requirement key and rejects an unknown service on save', async () => {
    const wrapper = mountEditor(null)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Demo')
    expect(wrapper.find('[data-testid="plugin-requirement-0"]').exists()).toBe(false)
    await addRequirement(wrapper)
    const requirement = wrapper.get('[data-testid="plugin-requirement-0"]')
    await requirement.get('[aria-label="Key"]').setValue('token')

    await choose(wrapper, 'plugin-requirement-service-0', 'svc-1')
    expect(firstRequirement(wrapper)).toMatchObject({
      serviceId: 'svc-1',
      credentialType: 'env',
      reqKey: 'token',
    })

    await choose(wrapper, 'plugin-requirement-service-0', 'missing')
    expect(firstRequirement(wrapper)).toMatchObject({
      serviceId: 'missing',
      reqKey: 'token',
    })
    await save(wrapper)
    expect(pluginStoreMock.createPlugin).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="plugin-requirement-0"]').text()).toContain(
      'The credential service is not available here.',
    )
  })
})
