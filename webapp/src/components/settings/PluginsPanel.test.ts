import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import PluginsPanel from './PluginsPanel.vue'
import DetailHeader from '@/components/common/DetailHeader.vue'
import type {
  Plugin,
  PluginCredentialRequirement,
  PluginMcpServer,
} from '@opencuria/chat-core/plugins'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import {
  buildPluginMcpServer,
  buildPluginSkill,
  pluginExtras,
} from '@opencuria/chat-core/plugins.fixtures'
import { nth, present } from '@/components/queries.fixtures'

const routerPush = vi.fn()
const routerReplace = vi.fn(() => Promise.resolve(undefined))
const routeState = reactive({ path: '/', query: {} })
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: routerPush, replace: routerReplace }),
  useRoute: () => routeState,
}))
const pluginStore = reactive({
  plugins: [] as Plugin[],
  loading: false,
  error: null as string | null,
  loadedOrgId: 'org-1',
  togglingIds: [] as string[],
  reload: vi.fn(),
  toggleActivation: vi.fn(() => Promise.resolve(true)),
  deletePlugin: vi.fn(() => Promise.resolve(true)),
})
vi.mock('@/stores/plugins', () => ({ usePluginStore: () => pluginStore }))
const auth = reactive({ isAdmin: false, activeOrganizationId: 'org-1' })
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/stores/credentials', () => ({
  useCredentialStore: () => ({ services: [], fetchServices: vi.fn() }),
}))
vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

function server(overrides: Partial<PluginMcpServer> = {}): PluginMcpServer {
  return buildPluginMcpServer({
    id: 'm-1',
    name: 'Notion MCP',
    slug: 'notion-mcp',
    transport: 'streamable_http',
    cwd: '/workspace',
    url: 'https://mcp.notion.test/mcp',
    auth_type: 'oauth',
    oauth_requirement_key: 'notion',
    ...overrides,
  })
}

function requirement(
  overrides: Partial<PluginCredentialRequirement> = {},
): PluginCredentialRequirement {
  return {
    id: 'r-1',
    key: 'notion',
    description: 'Authorize a Notion account.',
    required: true,
    service_id: 'svc-1',
    service_name: 'Notion OAuth',
    service_slug: 'notion-oauth',
    credential_type: 'mcp_oauth',
    credential_id: null,
    credential_name: '',
    credential_scope: '',
    ...overrides,
  }
}

function plugin(overrides: Partial<Plugin> = {}): Plugin {
  return {
    id: 'p-1',
    name: 'Notion tools',
    slug: 'notion-tools',
    description: 'Connect Notion to your workspace.',
    origin: 'catalog',
    scope: 'builtin',
    icon_url: null,
    website_url: '',
    repository_url: '',
    registry_name: '',
    registry_version: '',
    enabled: true,
    published: true,
    organization_id: null,
    is_global: true,
    org_enabled: true,
    available: true,
    editable: false,
    skills: [
      buildPluginSkill({
        id: 's-1',
        name: 'Search',
        slug: 'search',
        description: 'Find pages in Notion.',
        body: '# Search\nSafe text',
      }),
    ],
    mcp_servers: [server()],
    credential_requirements: [requirement()],
    ...pluginExtras(),
    created_at: '2026-01-01',
    updated_at: '2026-01-01',
    ...overrides,
  }
}

function personal(overrides: Partial<Plugin> = {}): Plugin {
  return plugin({
    id: 'mine',
    name: 'My tools',
    origin: 'personal',
    scope: 'personal',
    is_global: false,
    org_enabled: false,
    editable: true,
    credential_requirements: [],
    ...overrides,
  })
}

function shared(overrides: Partial<Plugin> = {}): Plugin {
  return plugin({
    id: 'team',
    name: 'Team tools',
    origin: 'organization',
    scope: 'organization',
    organization_id: 'org-1',
    is_global: false,
    ...overrides,
  })
}

const EditorStub = {
  name: 'PluginEditorDialog',
  props: ['open', 'plugin'],
  emits: ['saved', 'update:open'],
  template: '<div data-testid="editor-stub" />',
}

function mountPanel(): VueWrapper {
  setActivePinia(createPinia())
  return mount(PluginsPanel, {
    global: {
      stubs: {
        PluginEditorDialog: EditorStub,
        ...dialogStubs,
        Dialog: { props: ['open'], template: '<div v-if="open"><slot /></div>' },
      },
    },
  })
}

async function openDetail(wrapper: VueWrapper, id: string): Promise<void> {
  await wrapper.get(`[data-testid="plugin-open-${id}"]`).trigger('click')
  await flushPromises()
}

function catalogSections(wrapper: VueWrapper) {
  return wrapper.get('[data-testid="plugin-catalog"]').findAll('section')
}

describe('PluginsPanel catalog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    auth.isAdmin = false
    pluginStore.plugins = []
    pluginStore.loading = false
    pluginStore.loadedOrgId = 'org-1'
    pluginStore.error = null
    pluginStore.togglingIds = []
    routeState.path = '/'
    routeState.query = {}
  })

  it('lets members create plugins and invites them to when they have none', async () => {
    pluginStore.plugins = [plugin()]
    const wrapper = mountPanel()
    await flushPromises()
    expect(nth(catalogSections(wrapper), 0).text()).toContain('Integrations')
    const own = wrapper.get('[data-testid="plugin-section-personal"]')
    expect(own.text()).toContain('No plugins of your own yet')
    expect(own.find('[data-testid="plugin-create-empty"]').exists()).toBe(true)

    const editor = wrapper.getComponent(EditorStub)
    expect(editor.props('open')).toBe(false)
    await wrapper.get('[data-testid="plugin-create"]').trigger('click')
    expect(editor.props()).toMatchObject({ open: true, plugin: null })
  })

  it('shows integrations as tiles with their logos before own plugins', async () => {
    pluginStore.plugins = [
      personal(),
      plugin({ icon_url: '/plugins/icons/abc/' }),
      plugin({ id: 'letter', name: 'linear' }),
    ]
    const wrapper = mountPanel()
    await flushPromises()

    const integrations = wrapper.get('[data-testid="plugin-integrations"]')
    expect(integrations.findAll('button').map((tile) => tile.text())).toEqual([
      'LlinearConnect Notion to your workspace.',
      'Notion toolsConnect Notion to your workspace.',
    ])
    expect(integrations.get('img').attributes('src')).toBe('/api/v1/plugins/icons/abc/')
    expect(catalogSections(wrapper).map((section) => section.attributes('data-testid'))).toEqual([
      'plugin-section-catalog',
      'plugin-section-personal',
    ])
  })

  it('groups integrations by category in list order', async () => {
    pluginStore.plugins = [
      plugin({ id: 'docs', name: 'Documents', category: 'documents' }),
      plugin({ id: 'loose', name: 'Loose' }),
      plugin({ id: 'sentry', name: 'Sentry', category: 'monitoring' }),
    ]
    const wrapper = mountPanel()
    await flushPromises()

    const groups = wrapper.findAll('[data-testid^="plugin-category-"]')
    expect(groups.map((group) => group.attributes('data-testid'))).toEqual([
      'plugin-category-documents',
      'plugin-category-monitoring',
      'plugin-category-other',
    ])
    expect(groups.map((group) => group.find('p').text())).toEqual([
      'Documents',
      'Monitoring',
      'Other',
    ])
  })

  it('marks unreleased shared plugins for admins only', async () => {
    pluginStore.plugins = [
      shared({ org_enabled: false, available: false }),
      plugin({ id: 'draft', name: 'Draft', published: false, org_enabled: false }),
      personal(),
    ]
    auth.isAdmin = true
    const admin = mountPanel()
    await flushPromises()
    expect(admin.get('[data-testid="plugin-open-team"]').text()).toContain('Not released')
    expect(admin.get('[data-testid="plugin-open-draft"]').text()).toContain('Unpublished')
    expect(admin.get('[data-testid="plugin-open-mine"]').text()).not.toMatch(
      /Not released|Unpublished/,
    )
    admin.unmount()

    auth.isAdmin = false
    const member = mountPanel()
    await flushPromises()
    expect(member.text()).not.toMatch(/Not released|Unpublished/)
  })
})

describe('PluginsPanel details', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    auth.isAdmin = false
    pluginStore.plugins = []
    pluginStore.loading = false
    pluginStore.loadedOrgId = 'org-1'
    pluginStore.error = null
    pluginStore.togglingIds = []
    routeState.path = '/'
    routeState.query = {}
  })

  it('expands skills as safe text and links required credentials to Settings', async () => {
    pluginStore.plugins = [plugin()]
    const wrapper = mountPanel()
    await openDetail(wrapper, 'p-1')
    expect(wrapper.text()).toContain('Find pages in Notion.')
    expect(wrapper.text()).toContain('https://mcp.notion.test/mcp')
    expect(wrapper.text()).toContain('Streamable HTTP')
    expect(wrapper.text()).toContain('OAuth')
    expect(wrapper.text()).not.toContain('mcp_oauth')

    // Without a credential of its own, each workspace attaches one.
    const credentials = wrapper.get('[aria-label="Credentials"]')
    expect(credentials.text()).toContain('Notion OAuth')
    expect(credentials.text()).not.toContain('optional')
    // Where the credential comes from, then what it is for.
    expect(wrapper.get('[data-testid="plugin-credential-source-notion"]').text()).toBe(
      'Each workspace adds its own · Authorize a Notion account.',
    )
    await wrapper.get('[data-testid="plugin-add-credential-svc-1"]').trigger('click')
    expect(routerPush).toHaveBeenCalledWith({
      path: '/',
      query: { settings: 'credentials', add_credential: 'svc-1' },
    })

    expect(wrapper.find('pre').exists()).toBe(false)
    await wrapper.get('button[aria-expanded="false"]').trigger('click')
    expect(wrapper.get('pre').text()).toContain('# Search')
    expect(wrapper.get('pre').element.innerHTML).not.toContain('<h1>')
  })

  it('shows command servers as a copyable command line and never shows values', async () => {
    pluginStore.plugins = [
      personal({
        mcp_servers: [
          server({
            name: 'Acme',
            transport: 'stdio',
            command: 'npx',
            args: ['-y', '@acme/mcp server'],
            env: { LOG_LEVEL: 'debug', API_TOKEN: '{{credential.api_token}}' },
            url: '',
            auth_type: 'none',
            oauth_requirement_key: '',
          }),
        ],
        credential_requirements: [
          requirement({
            key: 'api_token',
            description: '',
            service_id: 'svc-api',
            service_name: 'API_TOKEN (My tools)',
            service_slug: 'api-token-my-tools',
            credential_type: 'env',
            credential_id: 'cred-api',
            credential_name: 'My tools: API_TOKEN',
            credential_scope: 'personal',
          }),
        ],
      }),
    ]
    const wrapper = mountPanel()
    await openDetail(wrapper, 'mine')
    const servers = wrapper.get('[aria-label="MCP servers"]')
    expect(servers.text()).toContain("npx -y '@acme/mcp server'")
    expect(servers.text()).toContain('Command')
    expect(servers.text()).toContain('LOG_LEVEL')
    expect(servers.text()).toContain('API_TOKEN')
    expect(servers.text()).not.toContain('debug')
    expect(servers.text()).not.toContain('{{credential')
    // Only the secret variable is marked as coming from a credential.
    const secret = servers.get('[title="API_TOKEN comes from a credential"]')
    expect(secret.text()).toBe('API_TOKEN')
    expect(secret.find('svg.lucide-lock').exists()).toBe(true)
    const plain = present(
      servers.findAll('.font-mono').find((badge) => badge.text() === 'LOG_LEVEL'),
    )
    expect(plain.attributes('title')).toBeUndefined()
    expect(plain.find('svg').exists()).toBe(false)
  })

  it('shows the headers of URL servers by name and marks secret ones', async () => {
    pluginStore.plugins = [
      personal({
        mcp_servers: [
          server({
            auth_type: 'none',
            oauth_requirement_key: '',
            headers: { Authorization: '{{credential.authorization}}', 'X-Team': 'core' },
            // Environment variables of URL servers are not used.
            env: { IGNORED: 'x' },
          }),
        ],
      }),
    ]
    const wrapper = mountPanel()
    await openDetail(wrapper, 'mine')
    const servers = wrapper.get('[aria-label="MCP servers"]')
    expect(servers.text()).toContain('Authorization')
    expect(servers.text()).toContain('X-Team')
    expect(servers.text()).not.toContain('core')
    expect(servers.text()).not.toContain('IGNORED')
    expect(servers.find('[title="Authorization comes from a credential"]').exists()).toBe(true)
    expect(servers.find('[title="X-Team comes from a credential"]').exists()).toBe(false)
  })

  it('shows the release switch only to admins and only for shared plugins', async () => {
    pluginStore.plugins = [shared({ org_enabled: false, available: false }), personal()]
    const member = mountPanel()
    await openDetail(member, 'team')
    expect(member.find('[data-testid="plugin-toggle-team"]').exists()).toBe(false)
    expect(member.text()).not.toContain('Not released')
    member.unmount()

    auth.isAdmin = true
    const admin = mountPanel()
    await openDetail(admin, 'team')
    const header = admin.getComponent(DetailHeader)
    expect(header.text()).toContain('Not released')
    const toggle = admin.get('[data-testid="plugin-toggle-team"]')
    expect(toggle.attributes('aria-label')).toBe('Release Team tools')
    await toggle.trigger('click')
    await flushPromises()
    expect(pluginStore.toggleActivation).toHaveBeenCalledWith('team', true)

    await admin.get('[data-testid="detail-back"]').trigger('click')
    await openDetail(admin, 'mine')
    expect(admin.find('[data-testid="plugin-toggle-mine"]').exists()).toBe(false)
  })

  it('shows the logo, links and the registry source of a plugin', async () => {
    pluginStore.plugins = [
      plugin({ icon_url: '/plugins/icons/abc/', website_url: 'https://notion.test' }),
      personal({
        registry_name: 'app.acme/acme',
        registry_version: '1.0.0',
        repository_url: 'https://github.com/acme/acme',
      }),
    ]
    const wrapper = mountPanel()
    await openDetail(wrapper, 'p-1')
    const header = wrapper.getComponent(DetailHeader)
    expect(header.get('img').attributes('src')).toBe('/api/v1/plugins/icons/abc/')
    expect(header.text()).toContain('Integration')
    const website = wrapper.get('[data-testid="plugin-website"]')
    expect([website.text(), website.attributes('href'), website.attributes('rel')]).toEqual([
      'Website',
      'https://notion.test',
      'noopener noreferrer',
    ])
    expect(wrapper.find('[data-testid="plugin-registry-source"]').exists()).toBe(false)

    await wrapper.get('[data-testid="detail-back"]').trigger('click')
    await openDetail(wrapper, 'mine')
    expect(wrapper.get('[data-testid="plugin-website"]').text()).toBe('Source')
    expect(wrapper.get('[data-testid="plugin-registry-source"]').text()).toBe(
      'From the MCP Registry: app.acme/acme 1.0.0 · not reviewed by OpenCuria',
    )
    expect(wrapper.getComponent(DetailHeader).text()).toContain('Personal')
  })

  it('offers Edit and Delete only for plugins the user may change, regardless of role', async () => {
    pluginStore.plugins = [plugin(), shared(), personal()]
    auth.isAdmin = true
    const admin = mountPanel()
    await openDetail(admin, 'p-1')
    expect(admin.find('[data-testid="plugin-edit-detail"]').exists()).toBe(false)
    expect(admin.find('[data-testid="plugin-delete-detail"]').exists()).toBe(false)
    admin.unmount()

    auth.isAdmin = false
    const member = mountPanel()
    await openDetail(member, 'team')
    expect(member.find('[data-testid="plugin-edit-detail"]').exists()).toBe(false)
    expect(member.find('[data-testid="plugin-delete-detail"]').exists()).toBe(false)

    await member.get('[data-testid="detail-back"]').trigger('click')
    await openDetail(member, 'mine')
    await member.get('[data-testid="plugin-edit-detail"]').trigger('click')
    expect(member.getComponent(EditorStub).props()).toMatchObject({
      open: true,
      plugin: expect.objectContaining({ id: 'mine' }),
    })
    expect(member.find('[data-testid="plugin-delete-detail"]').exists()).toBe(true)
  })

  it('deletes after confirmation and returns to the catalog', async () => {
    pluginStore.plugins = [personal()]
    const wrapper = mountPanel()
    await openDetail(wrapper, 'mine')
    expect(wrapper.find('[data-testid="plugin-delete-confirm"]').exists()).toBe(false)
    await wrapper.get('[data-testid="plugin-delete-detail"]').trigger('click')
    expect(wrapper.text()).toContain('Delete My tools?')
    routerReplace.mockClear()
    await wrapper.get('[data-testid="plugin-delete-confirm"]').trigger('click')
    await flushPromises()
    expect(pluginStore.deletePlugin).toHaveBeenCalledWith('mine')
    expect(routerReplace).toHaveBeenCalledWith({ path: '/', query: {} })
    expect(wrapper.find('[data-testid="plugin-delete-confirm"]').exists()).toBe(false)
  })
})
