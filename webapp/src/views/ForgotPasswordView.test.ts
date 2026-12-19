import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { forgotPassword } from '@/services/auth.api'
import ForgotPasswordView from './ForgotPasswordView.vue'
import { signInRouter } from './viewRouter.fixtures'

vi.mock('@/services/auth.api', () => ({ forgotPassword: vi.fn() }))

async function mountView(path = '/forgot-password') {
  const router = await signInRouter(path)
  const wrapper = mount(ForgotPasswordView, {
    global: { plugins: [router], stubs: { OpenCuriaLogo: true } },
  })
  await flushPromises()
  return wrapper
}

describe('ForgotPasswordView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('sends a link to the address it was opened with', async () => {
    vi.mocked(forgotPassword).mockResolvedValue()
    const wrapper = await mountView('/forgot-password?email=pat%40example.com')

    expect((wrapper.get('#forgot-email').element as HTMLInputElement).value).toBe('pat@example.com')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(forgotPassword).toHaveBeenCalledWith('pat@example.com')
    expect(wrapper.get('[data-testid="forgot-password-sent"]').text()).toContain(
      'If an account with a password exists for pat@example.com',
    )
  })

  it('needs an address and shows why sending failed', async () => {
    vi.mocked(forgotPassword).mockRejectedValue(new Error('This instance does not send email.'))
    const wrapper = await mountView()

    await wrapper.get('form').trigger('submit')
    expect(forgotPassword).not.toHaveBeenCalled()
    await wrapper.get('#forgot-email').setValue(' me@example.com ')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(forgotPassword).toHaveBeenCalledWith('me@example.com')
    expect(wrapper.get('[role="alert"]').text()).toBe('This instance does not send email.')
    expect(wrapper.find('[data-testid="forgot-password-sent"]').exists()).toBe(false)
  })
})
