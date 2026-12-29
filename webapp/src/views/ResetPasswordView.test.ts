import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ApiRequestError } from '@opencuria/client/api'
import { checkPasswordReset, resetPassword } from '@/services/auth.api'
import ResetPasswordView from './ResetPasswordView.vue'
import { signInRouter } from './viewRouter.fixtures'

vi.mock('@/services/auth.api', () => ({ checkPasswordReset: vi.fn(), resetPassword: vi.fn() }))

const INVALID = new ApiRequestError(400, 'This link is invalid or has expired.', 'link_invalid')

async function mountView() {
  const router = await signInRouter('/reset-password/tok-1')
  const wrapper = mount(ResetPasswordView, {
    global: { plugins: [router], stubs: { OpenCuriaLogo: true } },
  })
  await flushPromises()
  return { router, wrapper }
}

describe('ResetPasswordView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(checkPasswordReset).mockResolvedValue({ email: 'pat@example.com' })
  })

  it('sets a matching new password and sends the user to sign in', async () => {
    vi.mocked(resetPassword).mockResolvedValue({ email: 'pat@example.com' })
    const { router, wrapper } = await mountView()

    expect(checkPasswordReset).toHaveBeenCalledWith('tok-1')
    expect(wrapper.get('[data-testid="auth-card-description"]').text()).toContain(
      'For pat@example.com.',
    )
    const submit = wrapper.get('[data-testid="reset-submit"]')
    await wrapper.get('#reset-password').setValue('new-passphrase-1')
    await wrapper.get('#reset-confirmation').setValue('new-passphrase-2')
    expect(wrapper.text()).toContain('The passwords do not match.')
    expect(submit.attributes('disabled')).toBeDefined()
    await wrapper.get('form').trigger('submit')
    expect(resetPassword).not.toHaveBeenCalled()

    await wrapper.get('#reset-confirmation').setValue('new-passphrase-1')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(resetPassword).toHaveBeenCalledWith({ token: 'tok-1', new_password: 'new-passphrase-1' })
    expect(router.currentRoute.value.fullPath).toBe('/login?email=pat@example.com&reset=1')
  })

  it('explains an invalid link before and after typing a password', async () => {
    vi.mocked(checkPasswordReset).mockRejectedValueOnce(INVALID)
    const first = await mountView()
    expect(first.wrapper.get('[data-testid="reset-invalid"]').text()).toContain(
      'This link is invalid or has expired.',
    )

    vi.mocked(resetPassword).mockRejectedValueOnce(INVALID)
    const { wrapper } = await mountView()
    await wrapper.get('#reset-password').setValue('new-passphrase-1')
    await wrapper.get('#reset-confirmation').setValue('new-passphrase-1')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="reset-invalid"]').exists()).toBe(true)
  })

  it('shows the password rules the server refused', async () => {
    vi.mocked(resetPassword).mockRejectedValueOnce(
      new ApiRequestError(400, 'This password is too short.', 'invalid_request'),
    )
    const { wrapper } = await mountView()
    await wrapper.get('#reset-password').setValue('short')
    await wrapper.get('#reset-confirmation').setValue('short')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(wrapper.get('[role="alert"]').text()).toBe('This password is too short.')
    expect(wrapper.find('form').exists()).toBe(true)
  })
})
