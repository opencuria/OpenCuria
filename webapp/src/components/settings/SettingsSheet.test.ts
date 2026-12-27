import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import SettingsSheet from './SettingsSheet.vue'
import { OPEN_SETTINGS_EVENT } from '../../lib/settingsTabs'
import * as harnessApi from '@/services/harness.api'
import * as providerCatalog from '@/services/providerCatalog'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import { present } from '@/components/queries.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    getProviderConfig: vi.fn(),
    getSubagentConfig: vi.fn(() => Promise.resolve({ max_depth: 2 })),
    saveProviderConfig: vi.fn(),
  }
})

vi.mock('@/services/organizations.api', () => ({
  getOrganization: vi.fn(() =>
    Promise.resolve({
      id: 'org-1',
      name: 'Acme',
      slug: 'acme',
      role: 'admin',
      workspace_auto_stop_timeout_minutes: null,
      created_at: '2026-01-01T00:00:00.000Z',
    }),
  ),
  updateOrganizationWorkspacePolicy: vi.fn((id: string) =>
    Promise.resolve({
      id,
      name: 'Acme',
      slug: 'acme',
      role: 'admin',
      workspace_auto_stop_timeout_minutes: null,
      created_at: '2026-01-01T00:00:00.000Z',
    }),
  ),
}))

vi.mock('@/services/licensing.api', () => ({
  getWindowsLicensing: vi.fn(() =>
    Promise.resolve({
      mode: 'per_device',
      kms_host: '',
      user_license_seats: 0,
      max_running: null,
      product_keys: [],
      members: [],
      usage: { windows_workspaces: 0, running: 0, device_key: 0, user: 0, unlicensed: 0 },
    }),
  ),
  updateWindowsLicensing: vi.fn(),
  addWindowsProductKey: vi.fn(),
  updateWindowsProductKey: vi.fn(),
  deleteWindowsProductKey: vi.fn(),
  setWindowsUserLicensed: vi.fn(),
}))

vi.mock('@/services/api', () => ({
  getApiClient: () => ({
    request: vi.fn(() => Promise.resolve([])),
    get: vi.fn(() => Promise.resolve([])),
  }),
  get: vi.fn(() => Promise.resolve([])),
  post: vi.fn(() => Promise.resolve({})),
  patch: vi.fn(() => Promise.resolve({})),
  del: vi.fn(() => Promise.resolve({})),
}))

const authMock = {
  activeOrganizationId: 'org-1',
  activeOrganization: { id: 'org-1', name: 'Acme', role: 'admin' },
  isAdmin: true,
  isInstanceAdmin: false,
  user: { id: 1, email: 'admin@example.com', first_name: 'Ada', last_name: '' },
}

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => authMock,
}))

vi.mock('@/stores/plugins', () => ({
  usePluginStore: () => ({
    plugins: [],
    availablePlugins: [],
    loading: false,
    error: null,
    lastError: null,
    loadedOrgId: 'org-1',
    togglingIds: [],
    reload: vi.fn(),
    fetchPlugins: vi.fn(),
    createPlugin: vi.fn(),
    updatePlugin: vi.fn(),
    deletePlugin: vi.fn(),
    toggleActivation: vi.fn(),
  }),
}))
vi.mock('@/stores/credentials', () => ({
  useCredentialStore: () => ({
    credentials: [],
    services: [],
    loading: false,
    error: null,
    fetchCredentials: vi.fn(),
    fetchServices: vi.fn(),
  }),
}))

vi.mock('@/stores/apiKeys', () => ({
  useApiKeyStore: () => ({
    keys: [],
    loading: false,
    error: null,
    availablePermissions: [],
    fetchKeys: vi.fn(),
    fetchAvailablePermissions: vi.fn(),
  }),
}))

vi.mock('@/stores/images', () => ({
  useImageStore: () => ({
    capturedImages: [],
    loading: false,
    error: null,
    fetchCapturedImages: vi.fn(),
  }),
}))

vi.mock('@/stores/runners', () => ({
  useRunnerStore: () => ({
    runners: [],
    loading: false,
    error: null,
    fetchRunners: vi.fn(),
  }),
}))

// An update replaced the files of the open tab: this tab's code is gone.
vi.mock('./CredentialServicesTab.vue', () =>
  Promise.reject(new TypeError('Importing a module script failed.')),
)

vi.mock('@/services/workspaces.api', () => ({
  listImageDefinitions: vi.fn(() => Promise.resolve([])),
  listRunnerImageBuilds: vi.fn(() => Promise.resolve([])),
  createImageDefinition: vi.fn(),
  updateImageDefinition: vi.fn(),
  activateImageDefinition: vi.fn(),
  duplicateImageDefinition: vi.fn(),
  createRunnerImageBuild: vi.fn(),
  updateRunnerImageBuild: vi.fn(),
  getRunnerImageBuildLog: vi.fn(),
}))

const getProviderConfigMock = vi.mocked(harnessApi.getProviderConfig)

function mountSheet() {
  setActivePinia(createPinia())
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: { template: '<div />' } }],
  })
  const wrapper = mount(SettingsSheet, {
    attachTo: document.body,
    global: {
      plugins: [router],
      stubs: {
        ...dialogStubs,
        // create-*/edit-Dialoge rendern DialogTrigger ohne DialogRoot (gestubbt)
        DialogTrigger: { template: '<div><slot /></div>' },
        ScrollArea: { template: '<div><slot /></div>' },
        MembersPanel: { name: 'MembersPanel', template: '<div />' },
        InstancePanel: { name: 'InstancePanel', template: '<div />' },
        RunnersPanel: {
          name: 'RunnersPanel',
          props: ['runnerId', 'contextVersion'],
          emits: ['detail-change'],
          template: '<div />',
        },
        PluginsPanel: {
          name: 'PluginsPanel',
          props: ['initialPluginId', 'contextVersion'],
          emits: ['detail-change'],
          template: '<div />',
        },
      },
    },
  })
  mountedWrappers.push(wrapper)
  return wrapper
}

async function settleAsyncComponents(): Promise<void> {
  await vi.dynamicImportSettled()
  await flushPromises()
}

// Gestoppte Instanzen abmelden, damit `opencuria:open-settings`-Listener
// früherer Tests nicht in spätere Tests hineinfeuern.
const mountedWrappers: { unmount: () => void }[] = []

afterEach(() => {
  while (mountedWrappers.length) present(mountedWrappers.pop()).unmount()
  vi.unstubAllGlobals()
})

describe('SettingsSheet', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.clearAllMocks()
    authMock.isAdmin = true
    authMock.isInstanceAdmin = false
    vi.spyOn(providerCatalog, 'loadProviderModelsCached').mockResolvedValue([])
    getProviderConfigMock.mockResolvedValue({
      small_model: 'model-small',
      small_effort: '',
      speech_model: '',
      voice_cleanup_model: '',
    })
  })

  it('renders all nav items for admins', () => {
    const wrapper = mountSheet()
    for (const tab of [
      'account',
      'general',
      'members',
      'provider',
      'agents',
      'credentials',
      'plugins',
      'api-keys',
      'connected-apps',
      'images',
      'runners',
      'credential-services',
      'image-definitions',
      'windows',
    ]) {
      expect(wrapper.find(`[data-testid="settings-nav-${tab}"]`).exists()).toBe(true)
    }
    // Skills live inside plugins.
    expect(wrapper.find('[data-testid="settings-nav-skills"]').exists()).toBe(false)
  })

  it('shows members only the tabs they can change something in', () => {
    authMock.isAdmin = false
    const wrapper = mountSheet()
    for (const tab of [
      'general',
      'members',
      'agents',
      'runners',
      'credential-services',
      'image-definitions',
      'windows',
    ])
      expect(wrapper.find(`[data-testid="settings-nav-${tab}"]`).exists()).toBe(false)
    for (const tab of [
      'account',
      'provider',
      'credentials',
      'plugins',
      'api-keys',
      'connected-apps',
      'images',
    ])
      expect(wrapper.find(`[data-testid="settings-nav-${tab}"]`).exists()).toBe(true)
    expect(wrapper.find('[data-testid="settings-nav-notifications"]').exists()).toBe(false)
    authMock.isAdmin = true
  })

  it('never renders admin-only content for members, even through the tab model', async () => {
    authMock.isAdmin = false
    const wrapper = mountSheet()
    await wrapper.setProps({ open: true, tab: 'general' })
    await settleAsyncComponents()
    expect(wrapper.findComponent({ name: 'WorkspacePolicyTab' }).exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'AccountPanel' }).exists()).toBe(true)
    expect(wrapper.find('[data-testid="settings-sheet-title"]').text()).toBe('Account')
    for (const tab of [
      'agents',
      'members',
      'credential-services',
      'image-definitions',
      'windows',
    ] as const) {
      await wrapper.setProps({ tab })
      await settleAsyncComponents()
      expect(wrapper.findComponent({ name: 'AccountPanel' }).exists()).toBe(true)
      expect(wrapper.findComponent({ name: 'WindowsLicensingTab' }).exists()).toBe(false)
      expect(wrapper.findComponent({ name: 'MembersPanel' }).exists()).toBe(false)
    }
    authMock.isAdmin = true
  })

  it('shows admins the members of the organization', async () => {
    const wrapper = mountSheet()
    await wrapper.setProps({ open: true, tab: 'members' })
    await settleAsyncComponents()
    expect(wrapper.findComponent({ name: 'MembersPanel' }).exists()).toBe(true)
    expect(wrapper.find('[data-testid="settings-sheet-title"]').text()).toBe('Members')
  })

  it('shows the instance to instance admins only, whatever they are in the organization', async () => {
    authMock.isAdmin = false
    authMock.isInstanceAdmin = true
    const wrapper = mountSheet()
    expect(wrapper.find('[data-testid="settings-nav-instance"]').exists()).toBe(true)
    await wrapper.setProps({ open: true, tab: 'instance' })
    await settleAsyncComponents()
    expect(wrapper.findComponent({ name: 'InstancePanel' }).exists()).toBe(true)

    authMock.isAdmin = true
    authMock.isInstanceAdmin = false
    const organizationAdmin = mountSheet()
    expect(organizationAdmin.find('[data-testid="settings-nav-instance"]').exists()).toBe(false)
    await organizationAdmin.setProps({ open: true, tab: 'instance' })
    await settleAsyncComponents()
    expect(organizationAdmin.findComponent({ name: 'InstancePanel' }).exists()).toBe(false)
  })

  it('opens admin-only and unknown tabs as the first member tab for non-admins', async () => {
    authMock.isAdmin = false
    const wrapper = mountSheet()

    for (const tab of ['runners', 'general', 'members', 'image-definitions', 'windows', 'nope']) {
      window.dispatchEvent(new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { tab } }))
      await flushPromises()
      await wrapper.vm.$nextTick()
      expect(wrapper.find('[data-testid="settings-sheet-title"]').text()).toBe('Account')
    }
    authMock.isAdmin = true
  })

  it('opens General for admins by default', async () => {
    const wrapper = mountSheet()
    window.dispatchEvent(new CustomEvent(OPEN_SETTINGS_EVENT))
    await settleAsyncComponents()
    expect(wrapper.find('[data-testid="settings-sheet-title"]').text()).toBe('General')
  })

  it.for([true, false])('opens Account on request (admin: %s)', async (admin) => {
    authMock.isAdmin = admin
    const wrapper = mountSheet()
    window.dispatchEvent(new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { tab: 'account' } }))
    await settleAsyncComponents()
    expect(wrapper.find('[data-testid="settings-sheet-title"]').text()).toBe('Account')
    expect(wrapper.findComponent({ name: 'AccountPanel' }).exists()).toBe(true)
    authMock.isAdmin = true
  })

  it('shows a tab whose code did not load and reloads the page on that tab', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const warnings = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const wrapper = mountSheet()
    await wrapper.setProps({ open: true, tab: 'credential-services' })
    await settleAsyncComponents()

    expect(wrapper.find('[data-testid="settings-sheet-title"]').text()).toBe('Credential Services')
    expect(wrapper.text()).toContain('Could not load this view')
    expect(errors).toHaveBeenCalled()
    expect(warnings).toHaveBeenCalled()
    const assign = vi.fn()
    vi.stubGlobal('location', { href: 'https://app.test/workspaces?tab=git', assign })
    await wrapper.get('[data-testid="lazy-load-reload"]').trigger('click')
    expect(assign).toHaveBeenCalledWith(
      'https://app.test/workspaces?tab=git&settings=credential-services',
    )
  })
})
