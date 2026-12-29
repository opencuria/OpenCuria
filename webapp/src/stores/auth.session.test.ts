import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from './auth'
import { getMe, refresh } from '@/services/auth.api'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import { ApiRequestError } from '@opencuria/client/api'
import type { AuthUser, Organization } from '@opencuria/client/types/account'

vi.mock('@/services/auth.api', async () => {
  const actual = await vi.importActual<typeof import('@/services/auth.api')>('@/services/auth.api')
  return { ...actual, getMe: vi.fn(), refresh: vi.fn() }
})

const user = {
  id: 7,
  email: 'user@example.com',
  first_name: 'Ada',
  last_name: 'L',
  is_instance_admin: false,
  has_password: true,
}
const org: Organization = { id: 'org-a', name: 'A', slug: 'a', role: 'member', created_at: '' }

/** A JWT whose payload is `payload` (signature not checked by the client). */
function jwt(payload: unknown): string {
  const encoded = btoa(JSON.stringify(payload)).replace(/\+/g, '-').replace(/\//g, '_')
  return `header.${encoded}.signature`
}

const nowSeconds = () => Math.floor(Date.now() / 1000)

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(getMe).mockResolvedValue({ ...user, organizations: [org] })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('stored profile', () => {
  it('restores the stored user and organizations', () => {
    writeStored(STORED.user, JSON.stringify(user))
    writeStored(STORED.organizations, JSON.stringify([org]))
    const auth = useAuthStore()
    expect(auth.user).toEqual(user)
    expect(auth.organizations).toEqual([org])
  })

  it('drops a stored profile of another shape like an unreadable one', () => {
    writeStored(STORED.user, JSON.stringify({ id: '7' }))
    writeStored(STORED.organizations, JSON.stringify([{ id: 'org-a' }]))
    const auth = useAuthStore()
    expect(auth.user).toBeNull()
    expect(auth.organizations).toEqual([])
    expect(readStored(STORED.user)).toBeNull()
    expect(readStored(STORED.organizations)).toBeNull()
  })

  it('loads an incomplete stored profile again', async () => {
    writeStored(STORED.user, JSON.stringify({ ...user, is_instance_admin: undefined }))
    writeStored(STORED.accessToken, jwt({ exp: nowSeconds() + 3600 }))
    const auth = useAuthStore()
    expect(auth.user).toBeNull()
    expect(auth.isInstanceAdmin).toBe(false)

    vi.mocked(getMe).mockResolvedValueOnce({ ...user, is_instance_admin: true, organizations: [] })
    await auth.initialize()
    expect(auth.isInstanceAdmin).toBe(true)
    expect(JSON.parse(readStored(STORED.user) ?? '{}')).toMatchObject({ is_instance_admin: true })
  })

  it('drops unparsable stored JSON', () => {
    writeStored(STORED.user, '{')
    expect(useAuthStore().user).toBeNull()
    expect(readStored(STORED.user)).toBeNull()
  })
})

describe('initialize', () => {
  it('loads the profile with a fresh token without refreshing it', async () => {
    writeStored(STORED.accessToken, jwt({ exp: nowSeconds() + 3600 }))
    const auth = useAuthStore()
    await auth.initialize()
    expect(refresh).not.toHaveBeenCalled()
    expect(getMe).toHaveBeenCalledOnce()
    expect(auth.user).toEqual(user)
    expect(auth.activeOrganizationId).toBe('org-a')
    expect(auth.initialized).toBe(true)
  })

  it.each([
    ['expires within 30 seconds', jwt({ exp: nowSeconds() + 10 })],
    ['has no readable payload', 'not-a-jwt'],
    ['has a null payload', jwt(null)],
  ])('refreshes a token that %s before loading the profile', async (_case, token) => {
    writeStored(STORED.accessToken, token)
    writeStored(STORED.refreshToken, 'refresh-1')
    vi.mocked(refresh).mockResolvedValueOnce({ access_token: 'fresh', refresh_token: 'refresh-2' })
    const auth = useAuthStore()
    await auth.initialize()
    expect(refresh).toHaveBeenCalledWith({ refresh_token: 'refresh-1' })
    expect(auth.accessToken).toBe('fresh')
    expect(getMe).toHaveBeenCalledOnce()
  })

  it('keeps a token without an expiry', async () => {
    writeStored(STORED.accessToken, jwt({ sub: 'user' }))
    await useAuthStore().initialize()
    expect(refresh).not.toHaveBeenCalled()
  })

  it('signs out when the expired token cannot be refreshed', async () => {
    writeStored(STORED.accessToken, jwt({ exp: nowSeconds() - 60 }))
    writeStored(STORED.refreshToken, 'refresh-1')
    writeStored(STORED.user, JSON.stringify(user))
    vi.mocked(refresh).mockRejectedValueOnce(new ApiRequestError(401, 'expired'))
    const auth = useAuthStore()
    await auth.initialize()
    expect(getMe).not.toHaveBeenCalled()
    expect(auth.accessToken).toBeNull()
    expect(auth.user).toBeNull()
    expect(readStored(STORED.accessToken)).toBeNull()
    expect(auth.initialized).toBe(true)
  })

  it('stays signed in when the server is away while the token expires', async () => {
    writeStored(STORED.accessToken, jwt({ exp: nowSeconds() - 60 }))
    writeStored(STORED.refreshToken, 'refresh-1')
    writeStored(STORED.user, JSON.stringify(user))
    const away = new ApiRequestError(502, 'Unknown error')
    vi.mocked(refresh).mockRejectedValueOnce(away)
    vi.mocked(getMe).mockRejectedValueOnce(away)
    const auth = useAuthStore()
    await auth.initialize()
    expect(auth.isAuthenticated).toBe(true)
    expect(auth.user).toEqual(user)
    expect(readStored(STORED.refreshToken)).toBe('refresh-1')
  })

  it('opens with the stored profile when the current one takes long', async () => {
    vi.useFakeTimers()
    writeStored(STORED.accessToken, jwt({ exp: nowSeconds() + 3600 }))
    writeStored(STORED.user, JSON.stringify(user))
    let answer!: (user: AuthUser) => void
    vi.mocked(getMe).mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const auth = useAuthStore()
    const initialized = auth.initialize()
    await vi.advanceTimersByTimeAsync(1000)
    expect(auth.initialized).toBe(false)
    await vi.advanceTimersByTimeAsync(500)
    await initialized
    expect(auth.user?.first_name).toBe('Ada')
    answer({ ...user, first_name: 'Grace', organizations: [org] })
    await vi.advanceTimersByTimeAsync(0)
    expect(auth.user?.first_name).toBe('Grace')
  })

  it('runs once for concurrent callers', async () => {
    writeStored(STORED.accessToken, jwt({ exp: nowSeconds() + 3600 }))
    const auth = useAuthStore()
    await Promise.all([auth.initialize(), auth.initialize()])
    await auth.initialize()
    expect(getMe).toHaveBeenCalledOnce()
  })
})
