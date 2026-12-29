import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { LoginSession } from '@opencuria/client/types/account'
import AccountSessionsSection from './AccountSessionsSection.vue'
import { endSession, listSessions } from '@/services/auth.api'
import { documentElement } from '@/components/queries.fixtures'

const signOut = vi.hoisted(() => ({ signOutEverywhere: vi.fn() }))
vi.mock('@/composables/useSignOut', () => ({ useSignOut: () => signOut }))
vi.mock('@/services/auth.api', () => ({ listSessions: vi.fn(), endSession: vi.fn() }))
const toast = vi.hoisted(() => ({ error: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast }))
enableAutoUnmount(afterEach)

const HOUR = 3_600_000
/** This device and a phone last used three hours ago, relative to now. */
function sessions(): LoginSession[] {
  return [
    {
      id: 'here',
      device: 'Firefox on Linux',
      created_at: new Date(Date.now() - 48 * HOUR).toISOString(),
      last_used_at: new Date().toISOString(),
      current: true,
    },
    {
      id: 'phone',
      device: 'OpenCuria app on iOS',
      created_at: new Date(Date.now() - 72 * HOUR).toISOString(),
      last_used_at: new Date(Date.now() - 3 * HOUR).toISOString(),
      current: false,
    },
  ]
}

async function mountSection() {
  const wrapper = mount(AccountSessionsSection, { attachTo: document.body })
  await flushPromises()
  return wrapper
}

function row(wrapper: Awaited<ReturnType<typeof mountSection>>, id: string) {
  return wrapper.get(`[data-testid="account-session-${id}"]`)
}

describe('AccountSessionsSection', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(listSessions).mockResolvedValue(sessions())
    vi.mocked(endSession).mockResolvedValue()
    signOut.signOutEverywhere.mockResolvedValue(undefined)
  })

  it('lists the devices, this one marked and without a sign-out', async () => {
    const wrapper = await mountSection()
    expect(row(wrapper, 'here').text()).toContain('Firefox on Linux')
    expect(row(wrapper, 'here').text()).toContain('This device')
    expect(row(wrapper, 'here').find('button').exists()).toBe(false)
    expect(row(wrapper, 'phone').text()).toContain('OpenCuria app on iOS')
    expect(row(wrapper, 'phone').text()).toContain('Last active 3h ago')
  })

  it('signs out another device', async () => {
    const wrapper = await mountSection()
    await wrapper.get('[data-testid="account-session-sign-out-phone"]').trigger('click')
    await flushPromises()
    expect(endSession).toHaveBeenCalledWith('phone')
    expect(wrapper.find('[data-testid="account-session-phone"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="account-session-here"]').exists()).toBe(true)
  })

  it('keeps a device the server did not sign out', async () => {
    vi.mocked(endSession).mockRejectedValueOnce(new Error('Not found.'))
    const wrapper = await mountSection()
    await wrapper.get('[data-testid="account-session-sign-out-phone"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="account-session-phone"]').exists()).toBe(true)
    expect(toast.error).toHaveBeenCalledWith('Failed to sign out device', {
      description: 'Not found.',
      duration: 8000,
    })
  })

  it('shows why the devices could not be loaded', async () => {
    vi.mocked(listSessions).mockRejectedValueOnce(new Error('offline'))
    const wrapper = await mountSection()
    expect(wrapper.text()).toContain('offline')
    expect(wrapper.find('[data-testid="account-sessions"]').exists()).toBe(false)
  })

  it('signs out everywhere only once confirmed', async () => {
    const wrapper = await mountSection()
    await wrapper.get('[data-testid="account-sign-out-everywhere"]').trigger('click')
    await flushPromises()
    expect(
      documentElement('[data-testid="account-sign-out-everywhere-dialog"]').textContent,
    ).toContain('Every device, this one included, has to sign in again.')
    expect(signOut.signOutEverywhere).not.toHaveBeenCalled()
    documentElement('[data-testid="account-sign-out-everywhere-confirm"]').click()
    await flushPromises()
    expect(signOut.signOutEverywhere).toHaveBeenCalledOnce()
  })

  it('reports when signing out everywhere fails', async () => {
    signOut.signOutEverywhere.mockRejectedValueOnce(new Error('offline'))
    const wrapper = await mountSection()
    await wrapper.get('[data-testid="account-sign-out-everywhere"]').trigger('click')
    await flushPromises()
    documentElement('[data-testid="account-sign-out-everywhere-confirm"]').click()
    await flushPromises()
    expect(toast.error).toHaveBeenCalledWith('Failed to sign out everywhere', {
      description: 'offline',
      duration: 8000,
    })
  })
})
