import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import type { User } from '@opencuria/client/types/account'
import AccountPanel from './AccountPanel.vue'
import { updateProfile } from '@/services/auth.api'
import { useAuthStore } from '@/stores/auth'

vi.mock('@/services/auth.api', async () => {
  const actual = await vi.importActual<typeof import('@/services/auth.api')>('@/services/auth.api')
  return { ...actual, updateProfile: vi.fn() }
})
vi.mock('vue-sonner', () => ({ toast: { error: vi.fn() } }))
enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())

const user: User = {
  id: 7,
  email: 'ada@example.test',
  first_name: 'Ada',
  last_name: 'Lovelace',
  is_instance_admin: false,
  has_password: true,
}
const updateProfileMock = vi.mocked(updateProfile)
const stubs = {
  AccountPasswordSection: { name: 'AccountPasswordSection', template: '<div />' },
  AccountSessionsSection: { name: 'AccountSessionsSection', template: '<div />' },
}

function mountPanel() {
  return mount(AccountPanel, { global: { stubs } })
}

async function autosave() {
  await vi.advanceTimersByTimeAsync(500)
  await flushPromises()
}

describe('AccountPanel', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.useFakeTimers()
    vi.clearAllMocks()
    useAuthStore().user = { ...user }
    updateProfileMock.mockImplementation((input) =>
      Promise.resolve({
        ...user,
        first_name: input.first_name?.trim() ?? user.first_name,
        last_name: input.last_name?.trim() ?? user.last_name,
        organizations: [],
      }),
    )
  })

  it('shows the name, the fixed email, the password form and the devices', () => {
    const wrapper = mountPanel()
    expect(wrapper.get<HTMLInputElement>('#account-first-name').element.value).toBe('Ada')
    expect(wrapper.get<HTMLInputElement>('#account-last-name').element.value).toBe('Lovelace')
    expect(wrapper.get('[data-testid="account-email"]').text()).toBe('ada@example.test')
    expect(wrapper.find('[data-testid="account-email"] input').exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'AccountPasswordSection' }).exists()).toBe(true)
    expect(wrapper.findComponent({ name: 'AccountSessionsSection' }).exists()).toBe(true)
  })

  it('autosaves a new name and shows it at once', async () => {
    const wrapper = mountPanel()
    await wrapper.get('#account-first-name').setValue('Grace ')
    await wrapper.get('#account-last-name').setValue('Hopper')
    await autosave()
    expect(updateProfileMock).toHaveBeenCalledExactlyOnceWith({
      first_name: 'Grace ',
      last_name: 'Hopper',
    })
    expect(useAuthStore().user).toMatchObject({ first_name: 'Grace', last_name: 'Hopper' })
    // The trailing space the user may still be typing after stays in the field.
    expect(wrapper.get<HTMLInputElement>('#account-first-name').element.value).toBe('Grace ')
    expect(wrapper.get('[data-testid="account-profile-status"]').text()).toBe('All changes saved')
  })

  it('saves nothing for surrounding spaces or overlong names', async () => {
    const wrapper = mountPanel()
    await wrapper.get('#account-first-name').setValue(' Ada ')
    await autosave()
    expect(updateProfileMock).not.toHaveBeenCalled()
    await wrapper.get('#account-last-name').setValue('x'.repeat(151))
    await autosave()
    expect(updateProfileMock).not.toHaveBeenCalled()
    expect(wrapper.get('[role="alert"]').text()).toContain('at most 150 characters')
  })

  it('keeps the edit and reports a refused rename', async () => {
    updateProfileMock.mockRejectedValueOnce(new Error('Names are at most 150 characters long.'))
    const wrapper = mountPanel()
    await wrapper.get('#account-first-name').setValue('Grace')
    await autosave()
    expect(useAuthStore().user?.first_name).toBe('Ada')
    expect(wrapper.get<HTMLInputElement>('#account-first-name').element.value).toBe('Grace')
    expect(wrapper.get('[data-testid="account-profile-status"]').text()).toContain(
      'Names are at most 150 characters long.',
    )
  })

  it('takes over a name changed elsewhere while nothing is edited', async () => {
    const wrapper = mountPanel()
    useAuthStore().user = { ...user, first_name: 'Augusta' }
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('#account-first-name').element.value).toBe('Augusta')
    await autosave()
    expect(updateProfileMock).not.toHaveBeenCalled()
  })

  it('hides the password form for single sign-on accounts', () => {
    useAuthStore().user = { ...user, has_password: false }
    const wrapper = mountPanel()
    expect(wrapper.findComponent({ name: 'AccountPasswordSection' }).exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'AccountSessionsSection' }).exists()).toBe(true)
  })
})
