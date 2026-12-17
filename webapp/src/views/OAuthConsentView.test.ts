import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { OAuthConsent } from '@opencuria/client/types/account'

import { decideConsent, getConsent } from '@/services/connectedApps.api'
import { useAuthStore } from '@/stores/auth'
import OAuthConsentView from './OAuthConsentView.vue'
import { signInRouter } from './viewRouter.fixtures'

vi.mock('@/services/connectedApps.api', () => ({ getConsent: vi.fn(), decideConsent: vi.fn() }))

const REQUEST = '5b59fee6-ad52-40c1-a401-a86e4b61b1c0'
const assign = vi.fn()

function consent(overrides: Partial<OAuthConsent> = {}): OAuthConsent {
  return {
    request_id: REQUEST,
    client_name: 'Claude Code',
    client_host: 'claude.ai',
    redirect_host: 'localhost',
    loopback_only: true,
    scopes: ['mcp', 'offline_access'],
    expires_at: '2026-12-17T21:40:00Z',
    ...overrides,
  }
}

async function mountConsent(path = `/oauth/authorize?request=${REQUEST}`) {
  vi.stubGlobal('location', { assign })
  const router = await signInRouter(path)
  const wrapper = mount(OAuthConsentView, {
    global: { plugins: [router], stubs: { OpenCuriaLogo: true, LoadingSpinner: true } },
  })
  await flushPromises()
  return wrapper
}

const text = (wrapper: Awaited<ReturnType<typeof mountConsent>>, id: string) =>
  wrapper.get(`[data-testid="oauth-consent-${id}"]`).text()

beforeEach(() => {
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.user = {
    id: 1,
    email: 'me@example.com',
    first_name: '',
    last_name: '',
    has_password: true,
    is_instance_admin: false,
  }
  auth.organizations = [
    { id: 'a', name: 'Acme', slug: 'acme', role: 'admin', created_at: '' },
    { id: 'g', name: 'Globex', slug: 'globex', role: 'member', created_at: '' },
  ]
  vi.mocked(getConsent).mockResolvedValue(consent())
  vi.mocked(decideConsent).mockResolvedValue({
    redirect_url: 'http://localhost:4000/callback?code=c&state=s',
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('OAuthConsentView', () => {
  it('names the app, who vouches for it and where the browser returns', async () => {
    const wrapper = await mountConsent()
    expect(getConsent).toHaveBeenCalledWith(REQUEST)
    expect(text(wrapper, 'title')).toBe('Connect Claude Code?')
    expect(text(wrapper, 'vouched')).toBe('Identified by claude.ai')
    expect(text(wrapper, 'redirect')).toContain('localhost')
    expect(text(wrapper, 'loopback')).toContain('runs on your device')
    expect(wrapper.text()).toContain('me@example.com')
    expect(wrapper.text()).toContain('Acme, Globex')
  })

  it('warns that self-registered apps cannot be confirmed', async () => {
    vi.mocked(getConsent).mockResolvedValue(
      consent({ client_name: 'Claude', client_host: null, loopback_only: false }),
    )
    const wrapper = await mountConsent()
    expect(text(wrapper, 'vouched')).toContain('cannot confirm its name')
    expect(wrapper.find('[data-testid="oauth-consent-loopback"]').exists()).toBe(false)
  })

  it.each([
    ['allow', true],
    ['deny', false],
  ])('sends the decision (%s) and returns to the app', async (button, approve) => {
    const wrapper = await mountConsent()
    await wrapper.get(`[data-testid="oauth-consent-${button}"]`).trigger('click')
    await flushPromises()
    expect(decideConsent).toHaveBeenCalledWith(REQUEST, approve)
    expect(assign).toHaveBeenCalledWith('http://localhost:4000/callback?code=c&state=s')
    expect(wrapper.text()).toContain('Returning to the app')
  })

  it('sends one decision however often the buttons are pressed', async () => {
    let answer: (value: { redirect_url: string }) => void = () => undefined
    vi.mocked(decideConsent).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve
      }),
    )
    const wrapper = await mountConsent()
    const allow = wrapper.get('[data-testid="oauth-consent-allow"]')
    // A double click lands before the buttons are disabled.
    void allow.trigger('click')
    await allow.trigger('click')
    expect(allow.text()).toBe('Allowing…')
    answer({ redirect_url: 'http://localhost:4000/callback?code=c' })
    await flushPromises()
    expect(decideConsent).toHaveBeenCalledOnce()
    expect(assign).toHaveBeenCalledWith('http://localhost:4000/callback?code=c')
  })

  it('shows why a decision failed and stays', async () => {
    vi.mocked(decideConsent).mockRejectedValue(new Error('This sign-in request expired'))
    const wrapper = await mountConsent()
    await wrapper.get('[data-testid="oauth-consent-allow"]').trigger('click')
    await flushPromises()
    expect(text(wrapper, 'error')).toContain('This sign-in request expired')
    expect(assign).not.toHaveBeenCalled()
  })

  it.each([
    ['/oauth/authorize?error=This+app+is+unknown', 'This app is unknown'],
    ['/oauth/authorize', 'opens when an app asks'],
  ])('shows refused or missing requests: %s', async (path, message) => {
    const wrapper = await mountConsent(path)
    expect(text(wrapper, 'error')).toContain(message)
    expect(getConsent).not.toHaveBeenCalled()
  })

  it('shows a request that cannot be loaded', async () => {
    vi.mocked(getConsent).mockRejectedValue(new Error('expired'))
    const wrapper = await mountConsent()
    expect(text(wrapper, 'error')).toContain('expired')
  })
})
