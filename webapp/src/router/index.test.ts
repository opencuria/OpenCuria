import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const auth = vi.hoisted(() => ({
  initialized: true,
  isAuthenticated: false,
  hasOrganizations: false,
  activeOrganizationId: null as string | null,
  initialize: vi.fn(),
}))

vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

const notifications = vi.hoisted(() => ({ add: vi.fn(), error: vi.fn() }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => notifications }))

const page = vi.hoisted(() => ({ default: { template: '<div />' } }))
vi.mock('@/views/LoginView.vue', () => page)
vi.mock('@/views/SsoCallbackView.vue', () => page)
vi.mock('@/views/CreateOrganizationView.vue', () => page)
vi.mock('@/components/layout/AppLayout.vue', () => page)
vi.mock('@/views/ChatHomeView.vue', () => page)
vi.mock('@/views/WorkspacesView.vue', () => page)
vi.mock('@/views/ScheduledTasksView.vue', () => page)
vi.mock('@/views/WorkspaceDetailView.vue', () => page)
vi.mock('@/views/PreviewEntryView.vue', () => page)
vi.mock('@/views/ForgotPasswordView.vue', () => page)
vi.mock('@/views/ResetPasswordView.vue', () => page)
vi.mock('@/views/InvitationView.vue', () => page)

const { router } = await import('./index')

/** The path a navigation to `path` ends on. */
async function land(path: string): Promise<string> {
  await router.push(path)
  return router.currentRoute.value.fullPath
}

/** Whether the page marks an otherwise unhandled rejection with `reason` as handled. */
function rejectionHandled(reason: unknown): boolean {
  const event = Object.assign(new Event('unhandledrejection', { cancelable: true }), { reason })
  window.dispatchEvent(event)
  return event.defaultPrevented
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
    expect(await land('/forgot-password')).toBe('/forgot-password')
    expect(await land('/reset-password/tok')).toBe('/reset-password/tok')
  })

  it('opens invitations signed in or out, with or without an organization', async () => {
    expect(await land('/invite/tok')).toBe('/invite/tok')
    Object.assign(auth, { isAuthenticated: true })
    expect(await land('/invite/tok')).toBe('/invite/tok')
    expect(await land('/reset-password/tok')).toBe('/create-organization')
    Object.assign(auth, { hasOrganizations: true })
    expect(await land('/invite/tok')).toBe('/invite/tok')
    expect(await land('/forgot-password')).toBe('/')
  })

  it('keeps the way back of a preview that asks for a login', async () => {
    await router.push('/preview/k3x7?path=%2Ftodos')
    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query['next']).toBe('/preview/k3x7?path=%2Ftodos')
    // Signed in, the preview's entry page opens on its own (outside the layout).
    Object.assign(auth, { isAuthenticated: true, hasOrganizations: true })
    expect(await land('/preview/k3x7?path=%2Ftodos')).toBe('/preview/k3x7?path=%2Ftodos')
    expect(router.currentRoute.value.matched.map((route) => route.name)).toEqual(['preview-entry'])
  })

  it('keeps the way back of an app that asks to connect', async () => {
    await router.push('/oauth/authorize?request=r1')
    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query['next']).toBe('/oauth/authorize?request=r1')
    // Signed in, the consent page needs no organization.
    Object.assign(auth, { isAuthenticated: true })
    expect(await land('/oauth/authorize?request=r1')).toBe('/oauth/authorize?request=r1')
    expect(router.currentRoute.value.matched.map((route) => route.name)).toEqual([
      'oauth-authorize',
    ])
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
    expect(await land('/workspaces/ws-1')).toBe('/workspaces/ws-1')
  })

  it('keeps users with organizations out of the organization setup', async () => {
    auth.isAuthenticated = true
    auth.hasOrganizations = true
    expect(await land('/create-organization')).toBe('/')
    expect(await land('/scheduled-tasks')).toBe('/scheduled-tasks')
  })
})

describe('failed navigation', () => {
  beforeEach(async () => {
    Object.assign(auth, { initialized: true, isAuthenticated: false })
    auth.initialize.mockReset()
    notifications.add.mockReset()
    notifications.error.mockReset()
    await router.push('/login')
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('offers to load a page anew whose code did not load', async () => {
    const failure = new TypeError('Failed to fetch dynamically imported module: /assets/Page.js')
    router.addRoute({ path: '/unloadable', component: () => Promise.reject(failure) })

    await expect(router.push('/unloadable?tab=git')).rejects.toBe(failure)

    expect(router.currentRoute.value.fullPath).toBe('/login')
    expect(notifications.add).toHaveBeenCalledOnce()
    const [type, title, details] = notifications.add.mock.calls[0] ?? []
    expect([type, title, details?.message, details?.duration]).toEqual([
      'error',
      'Could not open the page',
      'Its code did not load. Check your connection and reload.',
      15000,
    ])
    const assign = vi.fn()
    vi.stubGlobal('location', { assign })
    expect(details?.action?.label).toBe('Reload')
    details?.action?.onClick()
    expect(assign).toHaveBeenCalledWith('/unloadable?tab=git')
    expect(notifications.error).not.toHaveBeenCalled()
    // The notice handles the rejection; the page does not report it again.
    expect(rejectionHandled(failure)).toBe(true)
    expect(rejectionHandled(new TypeError(failure.message))).toBe(false)
  })

  it.for([
    ['an error', new Error('session lookup failed'), true],
    ['a thrown value', 'session lookup failed', false],
  ] as const)('reports %s of a guard without a reload', async ([, failure, remembered]) => {
    auth.initialized = false
    auth.initialize.mockRejectedValue(failure)

    await expect(router.push('/workspaces')).rejects.toBe(failure)

    expect(router.currentRoute.value.fullPath).toBe('/login')
    expect(notifications.error).toHaveBeenCalledWith('Could not open the page', 'Please try again.')
    expect(notifications.add).not.toHaveBeenCalled()
    // Only error objects can be remembered; the notice handles their rejection.
    expect(rejectionHandled(failure)).toBe(remembered)
  })
})

describe('preloading the opened page', () => {
  type Page = typeof page

  /** A fresh router opened at `path`, whose `route` page is `component`. */
  async function openedAt(
    path: string,
    route: string,
    component: Page['default'] | (() => Promise<Page>),
  ) {
    vi.resetModules()
    window.history.replaceState({}, '', path)
    const opened = await import('./index')
    const record = opened.router.getRoutes().find(({ name }) => name === route)
    if (!record) throw new Error(`No route ${route}`)
    record.components = { default: component }
    return opened
  }

  it("loads the opened page's code without navigating", async () => {
    const load = vi.fn(() => Promise.resolve(page))
    const opened = await openedAt('/workspaces/ws-1?session=s-1', 'workspace-detail', load)
    opened.preloadOpenedPage()
    expect(load).toHaveBeenCalledOnce()
    expect(opened.router.currentRoute.value.matched).toEqual([])
  })

  it('leaves a page alone that is already loaded', async () => {
    const opened = await openedAt('/workspaces', 'workspaces', page.default)
    expect(() => {
      opened.preloadOpenedPage()
    }).not.toThrow()
  })

  it('keeps the notice while no page is there at all', async () => {
    Object.assign(auth, { initialized: true, isAuthenticated: true, hasOrganizations: true })
    const load = () => Promise.reject(new Error('Importing a module script failed'))
    const { router: opened } = await openedAt('/workspaces', 'workspaces', load)
    notifications.add.mockClear()
    await expect(opened.push('/workspaces')).rejects.toThrow('Importing a module script failed')
    expect(notifications.add).toHaveBeenCalledOnce()
    expect(notifications.add.mock.calls[0]?.[2]?.duration).toBe(Infinity)
  })

  it('leaves a page that does not load to the navigation', async () => {
    const load = vi.fn(() => Promise.reject(new Error('Importing a module script failed')))
    const unhandled = vi.fn()
    process.on('unhandledRejection', unhandled)
    try {
      const opened = await openedAt('/workspaces', 'workspaces', load)
      notifications.add.mockClear()
      opened.preloadOpenedPage()
      await new Promise((resolve) => setTimeout(resolve, 0))
      expect(load).toHaveBeenCalledOnce()
      expect(unhandled).not.toHaveBeenCalled()
      expect(notifications.add).not.toHaveBeenCalled()
    } finally {
      process.off('unhandledRejection', unhandled)
    }
  })
})
