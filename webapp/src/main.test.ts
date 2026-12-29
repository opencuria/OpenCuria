import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'

vi.mock('@/App.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/layout/AppLayout.vue', () => ({ default: { render: () => null } }))
vi.mock('@/views/ChatHomeView.vue', () => ({ default: { render: () => null } }))
vi.mock('@/views/LoginView.vue', () => ({ default: { render: () => null } }))
vi.mock('@/services/socket', () => ({ connect: vi.fn(), fenceWorkspaceTransitions: vi.fn() }))

function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input
  return input instanceof URL ? input.href : input.url
}

/** An access token that is valid for another hour. */
function signIn(): void {
  const payload = btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 }))
  writeStored(STORED.accessToken, `header.${payload}.signature`)
}

beforeEach(() => {
  window.history.replaceState(null, '', '/')
})

afterEach(async () => {
  await flushPromises()
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

it('restores an existing login through the configured backend after a reload', async () => {
  vi.resetModules()
  document.body.innerHTML = '<div id="app"></div>'
  signIn()
  let resolveConfig!: (value: Response) => void
  const configResponse = new Promise<Response>((resolve) => {
    resolveConfig = resolve
  })
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = requestUrl(input)
    if (url === '/config.json') return configResponse
    if (url === 'https://configured-backend.example/api/v1/auth/me/') {
      return new Response(
        JSON.stringify({
          id: 1,
          email: 'reload@example.test',
          first_name: '',
          last_name: '',
          organizations: [{ id: 'org-1', name: 'Reload', role: 'admin' }],
        }),
      )
    }
    throw new Error(`Unexpected request to ${url}`)
  })
  vi.stubGlobal('fetch', fetchMock)

  await import('./main')
  await flushPromises()
  try {
    expect(fetchMock.mock.calls.map(([url]) => requestUrl(url))).toEqual(['/config.json'])
  } finally {
    resolveConfig(
      new Response(
        JSON.stringify({
          apiBaseUrl: 'https://configured-backend.example/api/v1',
        }),
      ),
    )
  }
  await vi.waitFor(() => {
    expect(fetchMock.mock.calls.map(([url]) => requestUrl(url))).toEqual([
      '/config.json',
      'https://configured-backend.example/api/v1/auth/me/',
    ])
    expect(readStored(STORED.activeOrganization)).toBe('org-1')
  })
})

it.each([
  // The session check of the signed-in visitor starts and never ends here.
  { visitor: 'signed-in', signedIn: true, opened: '/' },
  { visitor: 'signed-out', signedIn: false, opened: '/login' },
])('loads the page during the session check only for a $visitor visitor', async (visitor) => {
  const { signedIn, opened } = visitor
  vi.resetModules()
  document.body.innerHTML = '<div id="app"></div>'
  if (signedIn) signIn()
  const requests: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn((input: RequestInfo | URL) => {
      requests.push(requestUrl(input))
      return requestUrl(input) === '/config.json'
        ? Promise.resolve(new Response('{"apiBaseUrl":"/api/v1"}'))
        : new Promise<Response>(() => undefined)
    }),
  )
  const { router } = await import('./router')
  const loadPage = vi.fn(() => Promise.resolve({ render: () => null }))
  for (const record of router.getRoutes()) {
    if (record.path === '/') record.components = { default: loadPage }
  }

  await import('./main')
  await vi.waitFor(() => {
    expect(requests).toEqual(['/config.json', ...(signedIn ? ['/api/v1/auth/me/'] : [])])
    expect(router.currentRoute.value.path).toBe(opened)
  })
  await flushPromises()
  expect(loadPage.mock.calls.length > 0).toBe(signedIn)
})

it('fences realtime traffic of workspaces the workspace store reports as transitioning', async () => {
  vi.resetModules()
  // Config never loads: the fence is wired before anything else starts.
  vi.stubGlobal(
    'fetch',
    vi.fn(() => new Promise<Response>(() => undefined)),
  )
  await import('./main')
  const { fenceWorkspaceTransitions } = await import('@/services/socket')
  const { useWorkspaceStore } = await import('@/stores/workspaces')
  const [registration] = vi.mocked(fenceWorkspaceTransitions).mock.calls
  if (!registration) throw new Error('main.ts registered no workspace transition fence')
  const [fence] = registration
  expect(fence('ws-1')).toBe(false)
  vi.spyOn(useWorkspaceStore(), 'isWorkspaceTransitioning').mockImplementation(
    (workspaceId) => workspaceId === 'ws-1',
  )
  expect(fence('ws-1')).toBe(true)
  expect(fence('ws-2')).toBe(false)
})
