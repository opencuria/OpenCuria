import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { ApiRequestError } from '@opencuria/client/api'
import type { User } from '@opencuria/client/types/account'
import { useAuthStore } from './auth'
import { changePassword, endAllSessions, getMe, logout, updateProfile } from '@/services/auth.api'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'

vi.mock('@/services/auth.api', async () => {
  const actual = await vi.importActual<typeof import('@/services/auth.api')>('@/services/auth.api')
  return {
    ...actual,
    getMe: vi.fn(),
    logout: vi.fn(),
    endAllSessions: vi.fn(),
    changePassword: vi.fn(),
    updateProfile: vi.fn(),
  }
})

const user: User = {
  id: 7,
  email: 'ada@example.test',
  first_name: 'Ada',
  last_name: '',
  is_instance_admin: false,
  has_password: true,
}

/** A JWT expiring `inSeconds` from now (the client does not check signatures). */
function jwt(inSeconds: number): string {
  const payload = btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + inSeconds }))
  return `header.${payload.replace(/\+/g, '-').replace(/\//g, '_')}.signature`
}

function signedIn(accessToken = jwt(3600)) {
  writeStored(STORED.accessToken, accessToken)
  writeStored(STORED.refreshToken, 'refresh-1')
  writeStored(STORED.user, JSON.stringify(user))
  return useAuthStore()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('logout', () => {
  it('ends the session on the server, then forgets it here', async () => {
    const token = jwt(3600)
    const auth = signedIn(token)
    vi.mocked(logout).mockImplementationOnce(() => {
      // The request still carries this device's token.
      expect(readStored(STORED.accessToken)).toBe(token)
      return Promise.resolve()
    })
    await auth.logout()
    expect(logout).toHaveBeenCalledOnce()
    expect(auth.isAuthenticated).toBe(false)
    expect(auth.user).toBeNull()
    expect(readStored(STORED.accessToken)).toBeNull()
  })

  it('signs out here when the server refuses or cannot be reached', async () => {
    const auth = signedIn()
    vi.mocked(logout).mockRejectedValueOnce(new ApiRequestError(401, 'Session ended'))
    await auth.logout()
    expect(auth.isAuthenticated).toBe(false)
    expect(readStored(STORED.refreshToken)).toBeNull()
  })

  it('stops waiting for a server that does not answer', async () => {
    vi.useFakeTimers()
    const auth = signedIn()
    let signal: AbortSignal | undefined
    vi.mocked(logout).mockImplementationOnce((abort) => {
      signal = abort
      return new Promise((_resolve, reject) => {
        abort?.addEventListener('abort', reject)
      })
    })
    const done = auth.logout()
    await vi.advanceTimersByTimeAsync(3000)
    await done
    expect(signal?.aborted).toBe(true)
    expect(auth.isAuthenticated).toBe(false)
  })

  it('has nothing to end on the server without a token', async () => {
    const auth = useAuthStore()
    auth.user = user
    await auth.logout()
    expect(logout).not.toHaveBeenCalled()
    expect(auth.user).toBeNull()
  })
})

describe('logoutEverywhere', () => {
  it('ends every session, then signs out here', async () => {
    const auth = signedIn()
    vi.mocked(endAllSessions).mockResolvedValueOnce()
    await auth.logoutEverywhere()
    expect(endAllSessions).toHaveBeenCalledOnce()
    expect(logout).not.toHaveBeenCalled()
    expect(auth.isAuthenticated).toBe(false)
  })

  it('stays signed in when the server refuses', async () => {
    const auth = signedIn()
    vi.mocked(endAllSessions).mockRejectedValueOnce(new Error('offline'))
    await expect(auth.logoutEverywhere()).rejects.toThrow('offline')
    expect(auth.isAuthenticated).toBe(true)
    expect(auth.user).toEqual(user)
  })
})

describe('changePassword', () => {
  it('continues with the tokens of the new session', async () => {
    const auth = signedIn()
    vi.mocked(changePassword).mockResolvedValueOnce({
      access_token: 'access-2',
      refresh_token: 'refresh-2',
    })
    await auth.changePassword({ current_password: 'old', new_password: 'new' })
    expect(changePassword).toHaveBeenCalledWith({ current_password: 'old', new_password: 'new' })
    expect(auth.accessToken).toBe('access-2')
    expect(readStored(STORED.refreshToken)).toBe('refresh-2')
    expect(auth.user).toEqual(user)
  })

  it('keeps the session when the current password is wrong', async () => {
    const token = jwt(3600)
    const auth = signedIn(token)
    vi.mocked(changePassword).mockRejectedValueOnce(
      new ApiRequestError(400, 'The current password is wrong.', 'wrong_password'),
    )
    await expect(
      auth.changePassword({ current_password: 'nope', new_password: 'new' }),
    ).rejects.toMatchObject({ code: 'wrong_password' })
    expect(auth.accessToken).toBe(token)
  })
})

describe('profile', () => {
  it('shows a new name at once and remembers it', async () => {
    const auth = signedIn()
    vi.mocked(updateProfile).mockResolvedValueOnce({
      ...user,
      first_name: 'Grace',
      last_name: 'Hopper',
      organizations: [],
    })
    await auth.updateProfile({ first_name: 'Grace', last_name: 'Hopper' })
    expect(auth.user).toMatchObject({ first_name: 'Grace', last_name: 'Hopper' })
    expect(JSON.parse(readStored(STORED.user) ?? '{}')).toMatchObject({ first_name: 'Grace' })
  })

  it('ignores a rename answered after another user signed in', async () => {
    const auth = signedIn()
    vi.mocked(updateProfile).mockResolvedValueOnce({ ...user, id: 8, organizations: [] })
    await auth.updateProfile({ first_name: 'Grace' })
    expect(auth.user).toEqual(user)
  })

  it('keeps whether the account has a password', async () => {
    const auth = signedIn()
    vi.mocked(getMe).mockResolvedValueOnce({ ...user, has_password: false, organizations: [] })
    await auth.fetchMe()
    expect(auth.user?.has_password).toBe(false)
  })
})
