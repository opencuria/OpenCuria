import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from './auth'
import { useNotificationStore } from './notifications'
import { getMe, login } from '@/services/auth.api'

vi.mock('@/services/auth.api', async () => {
  const actual = await vi.importActual<typeof import('@/services/auth.api')>('@/services/auth.api')
  return { ...actual, login: vi.fn(), getMe: vi.fn() }
})

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('password login', () => {
  it('returns the real reason of a refused login without a toast', async () => {
    vi.mocked(login).mockRejectedValueOnce(new Error('Too many attempts. Try again later.'))
    const notifications = useNotificationStore()
    const error = vi.spyOn(notifications, 'error')

    await expect(useAuthStore().login('a@example.com', 'secret')).resolves.toBe(
      'Too many attempts. Try again later.',
    )
    expect(error).not.toHaveBeenCalled()
  })

  it('resolves null once the profile loaded', async () => {
    vi.mocked(login).mockResolvedValueOnce({ access_token: 'a', refresh_token: 'r' })
    vi.mocked(getMe).mockResolvedValueOnce({
      id: 1,
      email: 'a@example.com',
      first_name: '',
      last_name: '',
      is_instance_admin: false,
      has_password: true,
      organizations: [],
    })

    await expect(useAuthStore().login('a@example.com', 'secret')).resolves.toBeNull()
  })
})
