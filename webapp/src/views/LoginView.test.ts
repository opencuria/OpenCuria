import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { AuthProviders } from '@opencuria/client/types/account'

import { STORED, readStored } from '@/lib/browserStorage'
import { getAuthProviders } from '@/services/auth.api'
import { connect } from '@/services/socket'
import { useAuthStore } from '@/stores/auth'
import LoginView from './LoginView.vue'
import { signInRouter } from './viewRouter.fixtures'

vi.mock('@/services/auth.api', () => ({ getAuthProviders: vi.fn() }))
vi.mock('@/services/socket', () => ({ connect: vi.fn() }))

const NO_SSO: AuthProviders = {
  password_enabled: true,
  email_enabled: false,
  sso: {
    enabled: false,
    provider: null,
    authorization_endpoint: null,
    client_id: null,
    scope: null,
  },
}
const KEYCLOAK: AuthProviders = {
  password_enabled: true,
  email_enabled: false,
  sso: {
    enabled: true,
    provider: 'keycloak',
    authorization_endpoint: 'https://id.example.com/auth',
    client_id: 'opencuria',
    scope: null,
  },
}

async function mountLogin(providers: AuthProviders = NO_SSO, path = '/login') {
  vi.mocked(getAuthProviders).mockResolvedValue(providers)
  const router = await signInRouter(path)
  const wrapper = mount(LoginView, {
    global: { plugins: [router], stubs: { OpenCuriaLogo: true } },
  })
  await flushPromises()
  return { router, wrapper }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(connect).mockClear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('LoginView', () => {
  it('signs in and opens the app or the organization setup', async () => {
    const auth = useAuthStore()
    const login = vi.spyOn(auth, 'login').mockResolvedValue(null)
    const { router, wrapper } = await mountLogin()
    await wrapper.get('#email').setValue('me@example.com')
    await wrapper.get('#password').setValue('secret')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(login).toHaveBeenCalledWith('me@example.com', 'secret')
    expect(connect).toHaveBeenCalledOnce()
    expect(router.currentRoute.value.path).toBe('/create-organization')

    auth.organizations = [{ id: 'o', name: 'O', slug: 'o', role: 'member', created_at: '' }]
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/')
  })

  it('goes on to a preview that asked for the login, and nowhere else', async () => {
    const auth = useAuthStore()
    vi.spyOn(auth, 'login').mockResolvedValue(null)
    auth.organizations = [{ id: 'o', name: 'O', slug: 'o', role: 'member', created_at: '' }]
    for (const [next, landed] of [
      ['/preview/k3x7?path=%2Ftodos', '/preview/k3x7?path=%2Ftodos'],
      ['/preview/k3x7-8000?path=%2Fadmin%2F', '/preview/k3x7-8000?path=%2Fadmin%2F'],
      ['/preview/k3x7-x?path=%2F', '/'],
      ['/oauth/authorize?request=r1', '/oauth/authorize?request=r1'],
      ['/invite/AbC_d-9', '/invite/AbC_d-9'],
      ['/invite/a/b', '/'],
      ['https://evil.example/preview/k3x7', '/'],
      ['//evil.example', '/'],
      ['/workspaces', '/'],
    ] as const) {
      const { router, wrapper } = await mountLogin()
      await router.push({ path: '/login', query: { next } })
      await wrapper.get('#email').setValue('me@example.com')
      await wrapper.get('#password').setValue('secret')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(router.currentRoute.value.fullPath).toBe(landed)
    }
  })

  it('offers a reset link only on instances that send email', async () => {
    const quiet = await mountLogin()
    expect(quiet.wrapper.find('[data-testid="login-forgot-password"]').exists()).toBe(false)

    const { router, wrapper } = await mountLogin({ ...NO_SSO, email_enabled: true })
    await wrapper.get('#email').setValue('me@example.com')
    await wrapper.get('[data-testid="login-forgot-password"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/forgot-password?email=me@example.com')
  })

  it('fills in the address it was sent with and confirms a password reset', async () => {
    const { wrapper } = await mountLogin(NO_SSO, '/login?email=pat%40example.com&reset=1')

    expect((wrapper.get('#email').element as HTMLInputElement).value).toBe('pat@example.com')
    expect(wrapper.get('[data-testid="login-password-reset"]').text()).toContain(
      'Your password was changed',
    )
    const plain = await mountLogin()
    expect(plain.wrapper.find('[data-testid="login-password-reset"]').exists()).toBe(false)
  })

  it('asks for both fields and shows a refused sign-in', async () => {
    const login = vi.spyOn(useAuthStore(), 'login').mockResolvedValue('Invalid credentials')
    const { wrapper } = await mountLogin()
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('Please enter your email and password.')
    expect(login).not.toHaveBeenCalled()
    await wrapper.get('#email').setValue('me@example.com')
    await wrapper.get('#password').setValue('wrong')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('Invalid credentials')
    expect(connect).not.toHaveBeenCalled()
  })

  it('starts the SSO sign-in with a fresh state it remembers', async () => {
    const location = { origin: 'https://app.example.com', href: '' }
    vi.stubGlobal('location', location)
    const { wrapper } = await mountLogin(KEYCLOAK)
    const sso = wrapper
      .findAll('button')
      .find((button) => button.text() === 'Sign in with Keycloak')
    await sso?.trigger('click')
    const url = new URL(location.href)
    const state = readStored(STORED.ssoState)
    expect(state).toMatch(/^[A-Za-z0-9]{32}$/)
    expect(`${url.origin}${url.pathname}`).toBe('https://id.example.com/auth')
    expect(Object.fromEntries(url.searchParams)).toEqual({
      client_id: 'opencuria',
      response_type: 'code',
      scope: 'openid email profile',
      redirect_uri: 'https://app.example.com/sso/callback',
      state,
    })
    expect(readStored(STORED.ssoNext)).toBe('/')
  })

  it('keeps the page that asked for the login across the SSO round trip', async () => {
    vi.stubGlobal('location', { origin: 'https://app.example.com', href: '' })
    const { router, wrapper } = await mountLogin(KEYCLOAK)
    await router.push({ path: '/login', query: { next: '/oauth/authorize?request=r1' } })
    const sso = wrapper
      .findAll('button')
      .find((button) => button.text() === 'Sign in with Keycloak')
    await sso?.trigger('click')
    expect(readStored(STORED.ssoNext)).toBe('/oauth/authorize?request=r1')
  })

  it('hides SSO when it is off or the providers cannot be read', async () => {
    const off = await mountLogin()
    expect(off.wrapper.text()).not.toContain('Sign in with')
    vi.mocked(getAuthProviders).mockRejectedValueOnce(new Error('offline'))
    const router = await signInRouter('/login')
    const failed = mount(LoginView, {
      global: { plugins: [router], stubs: { OpenCuriaLogo: true } },
    })
    await flushPromises()
    expect(failed.text()).not.toContain('Sign in with')
  })

  it('refuses an SSO provider without an endpoint', async () => {
    const { wrapper } = await mountLogin({
      ...KEYCLOAK,
      sso: { ...KEYCLOAK.sso, provider: 'oidc', authorization_endpoint: null },
    })
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Sign in with SSO')
      ?.trigger('click')
    expect(wrapper.text()).toContain('SSO is currently unavailable.')
    expect(readStored(STORED.ssoState)).toBeNull()
  })
})
