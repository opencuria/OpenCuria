import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { InvitationPreview } from '@opencuria/client/types/account'
import { acceptInvitation, previewInvitation, registerInvitation } from '@/services/invitations.api'
import { connect } from '@/services/socket'
import { useAuthStore } from '@/stores/auth'
import InvitationView from './InvitationView.vue'
import { signInRouter } from './viewRouter.fixtures'

vi.mock('@/services/invitations.api', () => ({
  previewInvitation: vi.fn(),
  registerInvitation: vi.fn(),
  acceptInvitation: vi.fn(),
}))
vi.mock('@/services/socket', () => ({ connect: vi.fn() }))
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast }))

const OFFER: InvitationPreview = {
  organization_name: 'Acme',
  email: 'pat@example.com',
  role: 'member',
  invited_by: 'Ada',
  account_exists: false,
  expires_at: '2026-12-25T00:00:00Z',
}

function signedInAs(email: string) {
  const auth = useAuthStore()
  auth.accessToken = 'access'
  auth.user = {
    id: 9,
    email,
    first_name: '',
    last_name: '',
    is_instance_admin: false,
    has_password: true,
  }
  return auth
}

async function mountView(offer: InvitationPreview | Error = OFFER) {
  if (offer instanceof Error) vi.mocked(previewInvitation).mockRejectedValue(offer)
  else vi.mocked(previewInvitation).mockResolvedValue(offer)
  const router = await signInRouter('/invite/tok-1')
  const wrapper = mount(InvitationView, {
    global: { plugins: [router], stubs: { OpenCuriaLogo: true } },
  })
  await flushPromises()
  return { router, wrapper }
}

describe('InvitationView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('explains links that no longer work', async () => {
    const { wrapper } = await mountView(new Error('This link is invalid or has expired.'))

    expect(previewInvitation).toHaveBeenCalledWith('tok-1')
    expect(wrapper.get('[data-testid="invitation-invalid"]').text()).toContain(
      'Ask an admin of the organization for a new one.',
    )
  })

  it('creates the account of a new address, signs in and opens the app', async () => {
    const auth = useAuthStore()
    const loginWithTokens = vi.spyOn(auth, 'loginWithTokens').mockResolvedValue(true)
    vi.mocked(registerInvitation).mockResolvedValue({ access_token: 'a', refresh_token: 'r' })
    const { router, wrapper } = await mountView()

    expect(wrapper.text()).toContain('Join Acme')
    expect(wrapper.get('[data-testid="auth-card-description"]').text()).toBe(
      'Ada invited you to join as a member.',
    )
    expect((wrapper.get('#invitation-email').element as HTMLInputElement).value).toBe(
      'pat@example.com',
    )
    await wrapper.get('#invitation-first-name').setValue(' Pat ')
    await wrapper.get('#invitation-last-name').setValue('Doe')
    await wrapper.get('#invitation-password').setValue('a-strong-passphrase')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(registerInvitation).toHaveBeenCalledWith({
      token: 'tok-1',
      first_name: 'Pat',
      last_name: 'Doe',
      password: 'a-strong-passphrase',
    })
    expect(loginWithTokens).toHaveBeenCalledWith({ access_token: 'a', refresh_token: 'r' })
    expect(connect).toHaveBeenCalledOnce()
    expect(toast.success).toHaveBeenCalledWith('Welcome', expect.anything())
    expect(router.currentRoute.value.path).toBe('/')
  })

  it('stays when the new account cannot sign in or is refused', async () => {
    vi.spyOn(useAuthStore(), 'loginWithTokens').mockResolvedValue(false)
    vi.mocked(registerInvitation).mockResolvedValueOnce({ access_token: 'a', refresh_token: 'r' })
    const { router, wrapper } = await mountView()
    await wrapper.get('#invitation-password').setValue('a-strong-passphrase')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/invite/tok-1')
    expect(connect).not.toHaveBeenCalled()

    vi.mocked(registerInvitation).mockRejectedValueOnce(new Error('This password is too short.'))
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('This password is too short.')
  })

  it('sends existing accounts to sign in with the invited address', async () => {
    const { router, wrapper } = await mountView({
      ...OFFER,
      role: 'admin',
      invited_by: '',
      account_exists: true,
    })

    expect(wrapper.get('[data-testid="auth-card-description"]').text()).toBe(
      'You are invited to join as an admin.',
    )
    await wrapper.get('[data-testid="invitation-sign-in"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe(
      '/login?next=/invite/tok-1&email=pat@example.com',
    )
  })

  it('lets the invited account join and opens the organization', async () => {
    const auth = signedInAs('Pat@Example.com')
    const fetchMe = vi.spyOn(auth, 'fetchMe').mockResolvedValue()
    const setActive = vi.spyOn(auth, 'setActiveOrganization').mockReturnValue()
    vi.mocked(acceptInvitation).mockResolvedValue({
      organization: { id: 'org-1', name: 'Acme', slug: 'acme', role: 'member', created_at: '' },
    })
    const { router, wrapper } = await mountView({ ...OFFER, account_exists: true })

    await wrapper.get('[data-testid="invitation-join"]').trigger('click')
    await flushPromises()

    expect(acceptInvitation).toHaveBeenCalledWith('tok-1')
    expect(fetchMe).toHaveBeenCalledOnce()
    expect(setActive).toHaveBeenCalledWith('org-1')
    expect(router.currentRoute.value.path).toBe('/')
  })

  it('shows why joining failed', async () => {
    signedInAs('pat@example.com')
    vi.mocked(acceptInvitation).mockRejectedValue(new Error('This link is invalid or has expired.'))
    const { wrapper } = await mountView({ ...OFFER, account_exists: true })

    await wrapper.get('[data-testid="invitation-join"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[role="alert"]').text()).toBe('This link is invalid or has expired.')
  })

  it('signs other accounts out before the invited one signs in', async () => {
    const auth = signedInAs('eve@example.com')
    const logout = vi.spyOn(auth, 'logout').mockResolvedValue()
    const { wrapper } = await mountView({ ...OFFER, account_exists: true })
    const assign = vi.fn()
    vi.stubGlobal('location', { assign })

    expect(wrapper.get('[data-testid="invitation-other-account"]').text()).toContain(
      'signed in as eve@example.com',
    )
    await wrapper.get('[data-testid="invitation-switch-account"]').trigger('click')
    await flushPromises()

    expect(logout).toHaveBeenCalledOnce()
    // A page load: nothing of the other account stays in memory.
    expect(assign).toHaveBeenCalledExactlyOnceWith(
      '/login?next=/invite/tok-1&email=pat@example.com',
    )
  })
})
