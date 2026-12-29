import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import { exchangeSsoCode } from '@/services/auth.api'
import { connect } from '@/services/socket'
import { useAuthStore } from '@/stores/auth'
import SsoCallbackView from './SsoCallbackView.vue'
import { signInRouter } from './viewRouter.fixtures'

vi.mock('@/services/auth.api', () => ({ exchangeSsoCode: vi.fn() }))
vi.mock('@/services/socket', () => ({ connect: vi.fn() }))

const TOKENS = { access_token: 'a', refresh_token: 'r' }

async function arrive(query: string, { orgs = true, signedIn = true } = {}) {
  const auth = useAuthStore()
  const login = vi.spyOn(auth, 'loginWithTokens').mockImplementation(() => {
    if (orgs)
      auth.organizations = [{ id: 'o', name: 'O', slug: 'o', role: 'member', created_at: '' }]
    return Promise.resolve(signedIn)
  })
  const router = await signInRouter(`/sso/callback${query}`)
  const wrapper = mount(SsoCallbackView, {
    global: { plugins: [router], stubs: { LoadingSpinner: true } },
  })
  await flushPromises()
  return { router, wrapper, login }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers()
  vi.mocked(exchangeSsoCode).mockReset()
  vi.mocked(exchangeSsoCode).mockResolvedValue(TOKENS)
  vi.mocked(connect).mockClear()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('SsoCallbackView', () => {
  it('exchanges the code of the sign-in it started and opens the app', async () => {
    writeStored(STORED.ssoState, 'state-1')
    const { router, login } = await arrive('?code=c1&state=state-1')
    expect(exchangeSsoCode).toHaveBeenCalledWith({
      code: 'c1',
      redirect_uri: `${window.location.origin}/sso/callback`,
    })
    expect(login).toHaveBeenCalledWith(TOKENS)
    expect(readStored(STORED.ssoState)).toBeNull()
    expect(connect).toHaveBeenCalledOnce()
    expect(router.currentRoute.value.path).toBe('/')
  })

  it('goes back to the consent page or preview that asked for the login', async () => {
    writeStored(STORED.ssoState, 'state-1')
    writeStored(STORED.ssoNext, '/oauth/authorize?request=r1')
    const { router } = await arrive('?code=c1&state=state-1', { orgs: false })
    expect(router.currentRoute.value.fullPath).toBe('/oauth/authorize?request=r1')
    expect(readStored(STORED.ssoNext)).toBeNull()
    writeStored(STORED.ssoState, 'state-2')
    writeStored(STORED.ssoNext, 'https://evil.example/')
    const evil = await arrive('?code=c2&state=state-2')
    expect(evil.router.currentRoute.value.path).toBe('/')
  })

  it('asks a user without an organization to create one', async () => {
    writeStored(STORED.ssoState, 'state-1')
    const { router } = await arrive('?code=c1&state=state-1', { orgs: false })
    expect(router.currentRoute.value.path).toBe('/create-organization')
  })

  it('rejects a callback whose state it did not issue', async () => {
    writeStored(STORED.ssoState, 'state-1')
    const { router, wrapper } = await arrive('?code=c1&state=forged')
    expect(wrapper.text()).toContain('Invalid SSO callback parameters.')
    expect(exchangeSsoCode).not.toHaveBeenCalled()
    expect(readStored(STORED.ssoState)).toBe('state-1')
    await vi.advanceTimersByTimeAsync(1500)
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('rejects a callback without a pending sign-in or code', async () => {
    const missingState = await arrive('?code=c1&state=state-1')
    expect(missingState.wrapper.text()).toContain('Invalid SSO callback parameters.')
    writeStored(STORED.ssoState, 'state-1')
    const missingCode = await arrive('?state=state-1')
    expect(missingCode.wrapper.text()).toContain('Invalid SSO callback parameters.')
    expect(exchangeSsoCode).not.toHaveBeenCalled()
  })

  it('reports a failed exchange or sign-in and returns to the login', async () => {
    writeStored(STORED.ssoState, 'state-1')
    vi.mocked(exchangeSsoCode).mockRejectedValueOnce(new Error('invalid_grant'))
    const failed = await arrive('?code=c1&state=state-1')
    expect(failed.wrapper.text()).toContain('SSO sign-in failed.')
    expect(connect).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1500)
    expect(failed.router.currentRoute.value.path).toBe('/login')

    writeStored(STORED.ssoState, 'state-2')
    const refused = await arrive('?code=c2&state=state-2', { signedIn: false })
    expect(refused.wrapper.text()).toContain('SSO sign-in failed.')
  })
})
