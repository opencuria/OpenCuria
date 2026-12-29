import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { toast } from 'vue-sonner'
import { ApiRequestError } from '@opencuria/client/api'
import AccountPasswordSection from './AccountPasswordSection.vue'
import { changePassword } from '@/services/auth.api'
import { useAuthStore } from '@/stores/auth'

vi.mock('@/services/auth.api', async () => {
  const actual = await vi.importActual<typeof import('@/services/auth.api')>('@/services/auth.api')
  return { ...actual, changePassword: vi.fn() }
})
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
enableAutoUnmount(afterEach)

const changePasswordMock = vi.mocked(changePassword)

async function fill(
  wrapper: ReturnType<typeof mount>,
  current: string,
  next: string,
  confirmation = next,
) {
  await wrapper.get('#account-current-password').setValue(current)
  await wrapper.get('#account-new-password').setValue(next)
  await wrapper.get('#account-confirm-password').setValue(confirmation)
}

function submitButton(wrapper: ReturnType<typeof mount>) {
  return wrapper.get<HTMLButtonElement>('[data-testid="account-password-submit"]')
}

describe('AccountPasswordSection', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('changes the password, keeps this device signed in and says others were signed out', async () => {
    changePasswordMock.mockResolvedValueOnce({ access_token: 'access-2', refresh_token: 'r-2' })
    const wrapper = mount(AccountPasswordSection)
    expect(submitButton(wrapper).element.disabled).toBe(true)
    await fill(wrapper, 'old secret', 'new secret')
    expect(submitButton(wrapper).element.disabled).toBe(false)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(changePasswordMock).toHaveBeenCalledWith({
      current_password: 'old secret',
      new_password: 'new secret',
    })
    expect(useAuthStore().accessToken).toBe('access-2')
    expect(toast.success).toHaveBeenCalledWith('Password changed', {
      description: 'Your other devices were signed out.',
      duration: 5000,
    })
    for (const id of ['current', 'new', 'confirm'])
      expect(wrapper.get<HTMLInputElement>(`#account-${id}-password`).element.value).toBe('')
  })

  it('asks for a matching confirmation before sending anything', async () => {
    const wrapper = mount(AccountPasswordSection)
    await fill(wrapper, 'old secret', 'new secret', 'new secrte')
    expect(wrapper.get('[role="alert"]').text()).toBe('The passwords do not match.')
    expect(submitButton(wrapper).element.disabled).toBe(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(changePasswordMock).not.toHaveBeenCalled()
  })

  it.for([
    ['wrong_password', 400, 'The current password is wrong.'],
    ['invalid_request', 400, 'This password is too common.'],
    ['rate_limited', 429, 'Too many attempts. Try again later.'],
  ] as const)(
    'shows the server reason (%s) and keeps the input',
    async ([code, status, detail]) => {
      changePasswordMock.mockRejectedValueOnce(new ApiRequestError(status, detail, code))
      const wrapper = mount(AccountPasswordSection)
      await fill(wrapper, 'old secret', 'password')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.get('[role="alert"]').text()).toBe(detail)
      expect(wrapper.get<HTMLInputElement>('#account-new-password').element.value).toBe('password')
      expect(toast.success).not.toHaveBeenCalled()
      expect(submitButton(wrapper).text()).toBe('Change password')
    },
  )
})
