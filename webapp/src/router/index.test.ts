import { beforeEach, describe, expect, it, vi } from 'vitest'

const auth = vi.hoisted(() => ({
  initialized: true,
  isAuthenticated: false,
  hasOrganizations: false,
  activeOrganizationId: null as string | null,
  initialize: vi.fn(),
}))

vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

const page = vi.hoisted(() => ({ default: { template: '<div />' } }))
vi.mock('@/views/LoginView.vue', () => page)
vi.mock('@/views/SsoCallbackView.vue', () => page)
vi.mock('@/views/CreateOrganizationView.vue', () => page)
vi.mock('@/components/layout/AppLayout.vue', () => page)
vi.mock('@/views/ChatHomeView.vue', () => page)
vi.mock('@/views/WorkspacesView.vue', () => page)
vi.mock('@/views/ScheduledTasksView.vue', () => page)
vi.mock('@/views/WorkspaceDetailView.vue', () => page)

const { default: router } = await import('./index')

/** The path a navigation to `path` ends on. */
async function land(path: string): Promise<string> {
  await router.push(path)
  return router.currentRoute.value.fullPath
}

describe('router guard', () => {
  beforeEach(async () => {
    Object.assign(auth, {
      initialized: true,
      isAuthenticated: false,
      hasOrganizations: false,
      activeOrganizationId: null,
    })
    auth.initialize.mockReset()
    // Leave every case on a page no rule redirects.
    await router.push('/login')
  })

  it('initializes the session once before the first decision', async () => {
    auth.initialized = false
    auth.initialize.mockImplementation(() => {
      auth.initialized = true
    })
    expect(await land('/workspaces')).toBe('/login')
    expect(auth.initialize).toHaveBeenCalledOnce()
  })

  it('sends signed-out users to the login page and lets them see guest pages', async () => {
    expect(await land('/workspaces/ws-1')).toBe('/login')
    expect(await land('/create-organization')).toBe('/login')
    expect(await land('/sso/callback')).toBe('/sso/callback')
  })

  it('sends signed-in users away from guest pages', async () => {
    auth.isAuthenticated = true
    expect(await land('/sso/callback')).toBe('/create-organization')
    auth.hasOrganizations = true
    expect(await land('/sso/callback')).toBe('/')
  })

  it('asks for an organization before the app unless one was active before', async () => {
    auth.isAuthenticated = true
    expect(await land('/workspaces')).toBe('/create-organization')
    auth.activeOrganizationId = 'org-1'
    expect(await land('/workspaces')).toBe('/workspaces')
  })

  it('keeps users with organizations out of the organization setup', async () => {
    auth.isAuthenticated = true
    auth.hasOrganizations = true
    expect(await land('/create-organization')).toBe('/')
    expect(await land('/scheduled-tasks')).toBe('/scheduled-tasks')
  })
})
