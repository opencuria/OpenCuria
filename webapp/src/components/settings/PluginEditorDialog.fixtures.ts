import { expect, vi } from 'vitest'
import { flushPromises, mount, type DOMWrapper, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import PluginEditorDialog from './PluginEditorDialog.vue'
import {
  authMock,
  credentialStoreMock,
  pluginStoreMock,
} from './PluginEditorDialog.stores.fixtures'
import { Select } from '@/components/ui/select'
import type { Credential } from '@opencuria/client/types/credentials'
import type {
  CredentialService,
  Plugin,
  PluginCreateIn,
  PluginCredentialRequirement,
  PluginMcpServer,
  PluginUpdateIn,
} from '@opencuria/chat-core/plugins'
import { dialogStubs, dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'
import {
  buildPluginMcpServer,
  pluginExtras,
  buildPluginSkill,
} from '@opencuria/chat-core/plugins.fixtures'
import { nth, present } from '@/components/queries.fixtures'

/*
 * Builders and DOM helpers shared by the PluginEditorDialog tests. Test files
 * mock vue-sonner and the stores (PluginEditorDialog.stores.fixtures) themselves.
 */

export function service(overrides: Partial<CredentialService>): CredentialService {
  return {
    id: 'svc-1',
    name: 'Playwright Auth',
    slug: 'playwright-auth',
    description: '',
    credential_type: 'env',
    env_var_name: 'PLAYWRIGHT_TOKEN',
    target_path: '',
    label: '',
    organization_id: 'org-1',
    oauth_server_url: '',
    is_active: true,
    ...overrides,
  }
}

export function credential(overrides: Partial<Credential>): Credential {
  return buildCredential({
    id: 'cred-1',
    name: 'Work token',
    service_id: 'svc-1',
    service_name: 'Playwright Auth',
    service_slug: 'playwright-auth',
    env_var_name: 'PLAYWRIGHT_TOKEN',
    created_by_id: 1,
    created_at: '',
    updated_at: '',
    ...overrides,
  })
}

const editorDialogStubs = {
  ...dialogStubs,
  Dialog: { template: '<div><slot /></div>', props: ['open'] },
}

export function server(overrides: Partial<PluginMcpServer> = {}): PluginMcpServer {
  return buildPluginMcpServer({
    id: 'm-1',
    name: 'Acme',
    slug: 'acme',
    command: 'npx',
    args: ['-y', '@acme/mcp'],
    cwd: '/workspace',
    env: { LOG_LEVEL: 'debug' },
    ...overrides,
  })
}

function requirement(
  overrides: Partial<PluginCredentialRequirement> = {},
): PluginCredentialRequirement {
  return {
    id: 'r-1',
    key: 'api_key',
    description: '',
    required: true,
    service_id: 'svc-1',
    service_name: 'Playwright Auth',
    service_slug: 'playwright-auth',
    credential_type: 'env',
    credential_id: null,
    credential_name: '',
    credential_scope: '',
    ...overrides,
  }
}

/** The requirement behind a secret variable `{{credential.<key>}}`. */
export function secretRequirement(
  key: string,
  serviceId: string,
  credentialId: string | null,
  credentialName = '',
): PluginCredentialRequirement {
  return requirement({
    id: `r-${key}`,
    key,
    service_id: serviceId,
    service_name: `${key.toUpperCase()} (Playwright)`,
    service_slug: serviceId,
    credential_id: credentialId,
    credential_name: credentialName,
    credential_scope: credentialId ? 'personal' : '',
  })
}

export function makePlugin(overrides: Partial<Plugin> = {}): Plugin {
  return {
    id: 'plugin-1',
    name: 'Playwright',
    slug: 'playwright',
    description: 'Browser automation',
    origin: 'personal',
    scope: 'personal',
    icon_url: null,
    website_url: '',
    repository_url: '',
    registry_name: '',
    registry_version: '',
    enabled: true,
    published: true,
    organization_id: null,
    is_global: false,
    org_enabled: false,
    available: true,
    editable: true,
    skills: [
      buildPluginSkill({
        id: 's-1',
        name: 'Basics',
        slug: 'basics',
        description: 'Browser basics.',
        body: 'Use it.',
        position: 0,
      }),
    ],
    mcp_servers: [],
    credential_requirements: [requirement()],
    ...pluginExtras(),
    created_at: '2026-01-01T00:00:00.000Z',
    updated_at: '2026-01-01T00:00:00.000Z',
    ...overrides,
  }
}

/**
 * Renders the "Where X comes from" menus of secret variables inline, so a
 * test can pick an entry without opening a floating menu.
 */
export const menuStubs = {
  ...dropdownMenuStubs,
  DropdownMenu: { template: '<div data-stub="dropdown-menu"><slot /></div>' },
  DropdownMenuLabel: { template: '<div data-stub="dropdown-menu-label"><slot /></div>' },
  DropdownMenuItem: {
    emits: ['select'],
    template:
      '<button type="button" role="menuitem" @click="$emit(\'select\', $event)"><slot /></button>',
  },
}

export function mountEditor(plugin: Plugin | null, stubs: Record<string, object> = {}): VueWrapper {
  setActivePinia(createPinia())
  return mount(PluginEditorDialog, {
    props: { open: true, plugin },
    global: { stubs: { ...editorDialogStubs, ...stubs } },
  })
}

export async function save(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('#plugin-editor-form').trigger('submit')
  await flushPromises()
}

export function created(): PluginCreateIn {
  expect(pluginStoreMock.createPlugin).toHaveBeenCalledTimes(1)
  return nth(pluginStoreMock.createPlugin.mock.calls, 0)[0]
}

export function updated(): PluginUpdateIn {
  expect(pluginStoreMock.updatePlugin).toHaveBeenCalledTimes(1)
  return nth(pluginStoreMock.updatePlugin.mock.calls, 0)[1]
}

export function mcp(wrapper: VueWrapper, index = 0) {
  return wrapper.get(`[data-testid="plugin-mcp-${String(index)}"]`)
}

/** Adds the first MCP server as a command with a name and a command line. */
export async function addCommandServer(wrapper: VueWrapper, name: string, commandLine: string) {
  await wrapper.get('[data-testid="plugin-add-mcp"]').trigger('click')
  await mcp(wrapper).get('[id^="mcp-name-"]').setValue(name)
  await wrapper.get('[data-testid="plugin-mcp-command-0"]').setValue(commandLine)
}

export async function choose(wrapper: VueWrapper, testId: string, value: string): Promise<void> {
  const select = wrapper
    .findAllComponents(Select)
    .find((candidate) => candidate.find(`[data-testid="${testId}"]`).exists())
  expect(select, testId).toBeDefined()
  present(select).vm.$emit('update:modelValue', value)
  await flushPromises()
}

/** Opens Advanced and adds a per-user credential requirement. */
export async function addRequirement(wrapper: VueWrapper): Promise<void> {
  expect(wrapper.find('[data-testid="plugin-add-requirement"]').exists()).toBe(false)
  await wrapper.get('[data-testid="plugin-advanced"]').trigger('click')
  await wrapper.get('[data-testid="plugin-add-requirement"]').trigger('click')
}

/** The source menu of variable `index` (0-based) of the first server. */
function menuOf(wrapper: VueWrapper, index: number): Element {
  const menu = mcp(wrapper)
    .get(`[data-testid="plugin-variable-menu-${String(index)}"]`)
    .element.closest('[data-stub="dropdown-menu"]')
  expect(menu, `menu of variable ${String(index + 1)}`).toBeTruthy()
  return present(menu)
}

/** Entries of the source menu of variable `index`. */
function variableMenu(wrapper: VueWrapper, index: number) {
  const menu = menuOf(wrapper, index)
  return mcp(wrapper)
    .findAll('[role="menuitem"]')
    .filter((item) => item.element.closest('[data-stub="dropdown-menu"]') === menu)
}

/** What an entry is called: a credential's name without its service, or the entry text. */
function entryName(item: DOMWrapper<Element>): string {
  const innermost = item.findAll('span').find((span) => !span.find('span').exists())
  return (innermost ?? item).text()
}

/** Credentials the source menu of variable `index` offers under "Use a credential". */
export function offeredCredentials(wrapper: VueWrapper, index: number): string[] {
  const label = menuOf(wrapper, index).querySelector('[data-stub="dropdown-menu-label"]')
  if (!label) return []
  expect(label.textContent.trim()).toBe('Use a credential')
  return variableMenu(wrapper, index)
    .filter(
      (item) => label.compareDocumentPosition(item.element) & Node.DOCUMENT_POSITION_FOLLOWING,
    )
    .map(entryName)
}

export async function chooseSource(
  wrapper: VueWrapper,
  index: number,
  name: string,
): Promise<void> {
  const item = variableMenu(wrapper, index).find((entry) => entryName(entry) === name)
  expect(item, name).toBeDefined()
  await present(item).trigger('click')
}

/** Adds a variable to the first server and names it. */
export async function addVariable(wrapper: VueWrapper, name: string): Promise<void> {
  await wrapper.get('[data-testid="plugin-mcp-add-variable-0"]').trigger('click')
  const count = mcp(wrapper).findAll('[aria-label$=" name"][aria-label^="Variable "]').length
  await mcp(wrapper)
    .get(`[aria-label="Variable ${String(count)} name"]`)
    .setValue(name)
}

export async function selectTab(wrapper: VueWrapper, testId: string): Promise<void> {
  await wrapper.get(`[data-testid="${testId}"]`).trigger('mousedown')
  await flushPromises()
}

/** Restores the store doubles to an empty organization with two services. */
export function resetEditorMocks(): void {
  vi.clearAllMocks()
  authMock.isAdmin = false
  pluginStoreMock.lastError = null
  pluginStoreMock.createPlugin.mockImplementation((data: PluginCreateIn) =>
    Promise.resolve({
      ...makePlugin(),
      id: 'new',
      name: data.name,
    }),
  )
  pluginStoreMock.updatePlugin.mockImplementation(() => Promise.resolve(makePlugin()))
  credentialStoreMock.credentials = []
  credentialStoreMock.servicesLoaded = true
  credentialStoreMock.services = [
    service({}),
    service({
      id: 'oauth-service',
      name: 'Notion OAuth',
      slug: 'notion-oauth',
      credential_type: 'mcp_oauth',
      env_var_name: '',
      oauth_server_url: 'https://mcp.notion.com/mcp',
    }),
  ]
}
